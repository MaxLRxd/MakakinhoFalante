"""Jitter buffer para desacoplar recepción UDP de reproducción de audio.

Problema que resuelve:
- El hilo de red recibe paquetes UDP con tiempos irregulares (jitter).
- El callback de audio de sounddevice necesita exactamente N muestras, en tiempo
  real, cada vez que la tarjeta de sonido lo pide.

Si leyéramos directo del socket en el reproductor, cualquier retraso de red
causaría underrun (corte/click). Este buffer absorbe variaciones: la red empuja
frames al entrar, el callback los saca a ritmo constante.

Diseño:
- Cola FIFO de frames (bytes PCM16 mono, tamaño fijo por frame).
- Prebuffering: no entregamos audio real hasta acumular `prebuffer_frames`.
  Esto evita arrancar con el buffer vacío y caer en underruns inmediatos.
- Underrun: si el callback pide audio y no hay frames, entrega silencio.
- Overrun: si la red empuja demasiado y el buffer supera el máximo, descarta
  frames viejos para que la latencia no crezca indefinidamente.

Thread-safety:
- `push` lo llama el hilo de red.
- `pop` lo llama el hilo/callback de audio.
- Usamos threading.Lock para proteger la cola y los contadores. La sección
  crítica es muy chica (copiar bytes y actualizar enteros), aceptable para 10 ms.
"""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass


@dataclass(slots=True)
class BufferStats:
    """Snapshot de métricas del buffer para logging/diagnóstico.

    Es un objeto simple para devolver varios valores sin acoplar el formato
    de log al buffer.
    """

    queued_frames: int
    underruns: int
    overruns: int
    prebuffering: bool


class JitterBuffer:
    """Buffer FIFO de frames PCM16 para audio en tiempo real."""

    def __init__(
        self,
        frame_bytes: int,
        prebuffer_frames: int,
        max_frames: int,
    ) -> None:
        # Validaciones tempranas: fallar en la construcción es mejor que tener
        # un buffer con comportamiento indefinido durante la reproducción.
        if frame_bytes <= 0:
            raise ValueError("frame_bytes debe ser > 0")
        if prebuffer_frames < 0:
            raise ValueError("prebuffer_frames no puede ser negativo")
        if max_frames <= 0:
            raise ValueError("max_frames debe ser > 0")
        if prebuffer_frames > max_frames:
            raise ValueError("prebuffer_frames no puede ser mayor que max_frames")

        # Tamaño fijo de cada frame en bytes. Lo usamos para validar push y para
        # generar silencio del tamaño correcto en pop.
        self._frame_bytes = frame_bytes

        # Cuántos frames acumular antes de empezar a entregar audio real.
        self._prebuffer_frames = prebuffer_frames

        # Límite máximo de frames en cola. Protege contra latencia creciente.
        self._max_frames = max_frames

        # deque es una cola doblemente enlazada eficiente para append/popleft O(1).
        # La usamos como FIFO: la red hace append a la derecha, el audio saca por la izquierda.
        self._queue: deque[bytes] = deque()

        # Lock para sincronizar acceso entre hilo de red y callback de audio.
        self._lock = threading.Lock()

        # Estado de prebuffering. Empieza en True si pedimos prebuffer; si
        # prebuffer_frames es 0, arrancamos entregando audio inmediatamente.
        self._prebuffering = prebuffer_frames > 0

        # Contadores acumulados desde la creación/reset. Útiles para el reporte.
        self._underruns = 0  # veces que faltó audio y entregamos silencio
        self._overruns = 0   # frames descartados por exceso de buffer

        # Silencio PCM16: bytes en cero. Se crea una vez y se reutiliza.
        self._silence = bytes(frame_bytes)

    @property
    def frame_bytes(self) -> int:
        return self._frame_bytes

    def push(self, frame: bytes) -> None:
        """Inserta un frame recibido por red.

        Si el frame no tiene el tamaño esperado, se ignora. Esto evita mezclar
        frames inválidos que romperían el ritmo del callback.

        Si la cola está llena, descartamos el frame más viejo (popleft) antes de
        agregar el nuevo. Descartar viejo mantiene la latencia acotada; descartar
        el nuevo haría que el audio se "congele" en el pasado.
        """
        if len(frame) != self._frame_bytes:
            return

        with self._lock:
            if len(self._queue) >= self._max_frames:
                # Overrun: el productor (red) llenó el buffer. Tiramos el más viejo.
                self._queue.popleft()
                self._overruns += 1

            self._queue.append(frame)

            # Si estábamos en prebuffering y ya juntamos suficiente, habilitamos salida.
            if self._prebuffering and len(self._queue) >= self._prebuffer_frames:
                self._prebuffering = False

    def pop(self) -> bytes:
        """Entrega el próximo frame para el callback de audio.

        Debe ser rápido y no bloquearse esperando red. Si no hay datos, devuelve
        silencio y cuenta underrun.

        Returns:
            bytes: frame PCM16 de exactamente `frame_bytes`.
        """
        with self._lock:
            # Durante el prebuffering no entregamos audio real aunque haya algo;
            # esperamos acumular margen para absorber jitter.
            if self._prebuffering:
                return self._silence

            if self._queue:
                return self._queue.popleft()

            # No hay frames disponibles: underrun. Entregamos silencio para que el
            # callback siempre tenga datos a tiempo y no haga glitch por falta de write.
            self._underruns += 1
            # Volvemos a prebuffering para acumular nuevamente antes de reanudar.
            # Esto evita el "chattering" de reproducir 1 frame, underrun, 1 frame...
            if self._prebuffer_frames > 0:
                self._prebuffering = True
            return self._silence

    def stats(self) -> BufferStats:
        """Devuelve un snapshot consistente de métricas bajo lock."""
        with self._lock:
            return BufferStats(
                queued_frames=len(self._queue),
                underruns=self._underruns,
                overruns=self._overruns,
                prebuffering=self._prebuffering,
            )

    def reset(self) -> None:
        """Limpia el buffer y contadores.

        Útil si se reinicia la sesión o cambia la fuente. No se usa en Fase 2,
        pero es una operación segura y pequeña.
        """
        with self._lock:
            self._queue.clear()
            self._underruns = 0
            self._overruns = 0
            self._prebuffering = self._prebuffer_frames > 0
