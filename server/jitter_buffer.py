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
        min_prebuffer_frames: int | None = None,
        adapt_step_frames: int = 2,
    ) -> None:
        if frame_bytes <= 0:
            raise ValueError("frame_bytes debe ser > 0")
        if prebuffer_frames < 0:
            raise ValueError("prebuffer_frames no puede ser negativo")
        if max_frames <= 0:
            raise ValueError("max_frames debe ser > 0")
        min_pf = prebuffer_frames if min_prebuffer_frames is None else min_prebuffer_frames
        if min_pf < 0 or min_pf > max_frames:
            raise ValueError("min_prebuffer_frames inválido")
        if prebuffer_frames > max_frames:
            raise ValueError("prebuffer_frames no puede ser mayor que max_frames")

        self._frame_bytes = frame_bytes
        self._prebuffer_frames = prebuffer_frames
        self._min_prebuffer_frames = min_pf
        self._max_prebuffer_frames = max_frames
        self._adapt_step_frames = max(1, adapt_step_frames)
        self._max_frames = max_frames
        self._queue: deque[bytes] = deque()
        self._lock = threading.Lock()
        self._prebuffering = prebuffer_frames > 0
        self._underruns = 0
        self._overruns = 0
        self._silence = bytes(frame_bytes)

    @property
    def frame_bytes(self) -> int:
        return self._frame_bytes

    @property
    def target_prebuffer_frames(self) -> int:
        with self._lock:
            return self._prebuffer_frames

    def push(self, frame: bytes) -> None:
        """Inserta un frame recibido por red."""
        if len(frame) != self._frame_bytes:
            return

        with self._lock:
            if len(self._queue) >= self._max_frames:
                self._queue.popleft()
                self._overruns += 1

            self._queue.append(frame)
            if self._prebuffering and len(self._queue) >= self._prebuffer_frames:
                self._prebuffering = False

    def pop(self) -> bytes:
        """Entrega el próximo frame para el callback de audio."""
        with self._lock:
            if self._prebuffering:
                return self._silence

            if self._queue:
                return self._queue.popleft()

            self._underruns += 1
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

    def adapt(self, jitter_ms: float) -> int:
        """Ajusta prebuffer objetivo según jitter observado. Retorna nuevo objetivo en frames."""
        with self._lock:
            old = self._prebuffer_frames
            if jitter_ms > 15.0 and self._prebuffer_frames < self._max_prebuffer_frames:
                self._prebuffer_frames = min(self._max_prebuffer_frames, self._prebuffer_frames + self._adapt_step_frames)
            elif jitter_ms < 5.0 and self._prebuffer_frames > self._min_prebuffer_frames:
                self._prebuffer_frames = max(self._min_prebuffer_frames, self._prebuffer_frames - self._adapt_step_frames)
            if self._prebuffer_frames != old and len(self._queue) < self._prebuffer_frames:
                self._prebuffering = True
            return self._prebuffer_frames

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
