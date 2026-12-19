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
- Adaptativo (Fase 5): `adapt(jitter_ms, underruns_recent)` ajusta el objetivo
  de prebuffer según el jitter estimado y underruns recientes, con histéresis
  para no oscilar.
- Drift de reloj (Fase 5): si el nivel del buffer se mantiene por encima del
  watermark alto se descartan frames (reloj emisor más rápido); si se mantiene
  por debajo del watermark bajo se duplica el último frame (reloj emisor más
  lento). Los contadores quedan expuestos en `BufferStats`.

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

from .config import JITTER_HIGH_MS, JITTER_LOW_MS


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
    drift_dropped: int = 0
    drift_inserted: int = 0


class JitterBuffer:
    """Buffer FIFO de frames PCM16 para audio en tiempo real."""

    def __init__(
        self,
        frame_bytes: int,
        prebuffer_frames: int,
        max_frames: int,
        min_prebuffer_frames: int | None = None,
        adapt_step_frames: int = 2,
        drift_high_ticks: int = 20,
        drift_low_ticks: int = 5,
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

        # Compensación de drift. Los watermarks se derivan del objetivo actual
        # para que sigan siendo válidos cuando el jitter adaptativo lo cambia.
        self._drift_high_ticks = max(1, drift_high_ticks)
        self._drift_low_ticks = max(1, drift_low_ticks)
        self._high_ticks = 0
        self._low_ticks = 0
        self._last_output: bytes | None = None
        self._drift_dropped = 0
        self._drift_inserted = 0

    @property
    def frame_bytes(self) -> int:
        return self._frame_bytes

    @property
    def target_prebuffer_frames(self) -> int:
        with self._lock:
            return self._prebuffer_frames

    def _high_watermark(self) -> int:
        # target + 25% (mínimo 2 frames): margen para picos de jitter normales.
        margin = max(2, self._prebuffer_frames // 4)
        return min(self._max_frames, self._prebuffer_frames + margin)

    def _low_watermark(self) -> int:
        margin = max(2, self._prebuffer_frames // 4)
        return max(0, self._prebuffer_frames - margin)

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

            if not self._queue:
                self._underruns += 1
                self._high_ticks = 0
                self._low_ticks = 0
                if self._prebuffer_frames > 0:
                    self._prebuffering = True
                return self._silence

            # Drift lento: el buffer se queda sin colchón. Duplicamos el último
            # frame emitido (micro-repetición de 10 ms) de forma esporádica.
            if (
                self._last_output is not None
                and len(self._queue) <= self._low_watermark()
            ):
                self._low_ticks += 1
                if self._low_ticks >= self._drift_low_ticks:
                    self._low_ticks = 0
                    self._drift_inserted += 1
                    return self._last_output
            else:
                self._low_ticks = 0

            frame = self._queue.popleft()
            self._last_output = frame

            # Drift rápido: la cola permanece por encima del watermark alto.
            # Descartamos un frame viejo para acotar la latencia.
            if len(self._queue) > self._high_watermark():
                self._high_ticks += 1
                if self._high_ticks >= self._drift_high_ticks and self._queue:
                    self._queue.popleft()
                    self._drift_dropped += 1
                    self._high_ticks = 0
            else:
                self._high_ticks = 0

            return frame

    def stats(self) -> BufferStats:
        """Devuelve un snapshot consistente de métricas bajo lock."""
        with self._lock:
            return BufferStats(
                queued_frames=len(self._queue),
                underruns=self._underruns,
                overruns=self._overruns,
                prebuffering=self._prebuffering,
                drift_dropped=self._drift_dropped,
                drift_inserted=self._drift_inserted,
            )

    def adapt(self, jitter_ms: float, underruns_recent: int = 0) -> int:
        """Ajusta prebuffer objetivo según jitter observado y underruns.

        Sube el objetivo si el jitter supera el umbral alto o hubo underruns;
        lo baja si el jitter es bajo. Al bajar nunca se reactiva el prebuffer
        mientras haya frames en cola (evita silencios/glitches innecesarios).
        Retorna el nuevo objetivo en frames.
        """
        with self._lock:
            old = self._prebuffer_frames
            if underruns_recent > 0 or jitter_ms > JITTER_HIGH_MS:
                self._prebuffer_frames = min(
                    self._max_prebuffer_frames,
                    self._prebuffer_frames + self._adapt_step_frames,
                )
            elif jitter_ms < JITTER_LOW_MS:
                self._prebuffer_frames = max(
                    self._min_prebuffer_frames,
                    self._prebuffer_frames - self._adapt_step_frames,
                )

            if self._prebuffer_frames != old:
                if self._prebuffer_frames > old and len(self._queue) < self._prebuffer_frames:
                    # Subir el colchón: pausamos brevemente hasta acumularlo.
                    self._prebuffering = True
                elif self._prebuffering and len(self._queue) >= self._prebuffer_frames:
                    # El objetivo bajó y ya hay frames suficientes: salir de prebuffer.
                    self._prebuffering = False

            return self._prebuffer_frames

    def reset(self) -> None:
        """Limpia el buffer y contadores.

        Se llama cuando la fuente se desconecta o cambia. Deja el buffer listo
        para una sesión nueva (en prebuffering si hay objetivo > 0).
        """
        with self._lock:
            self._queue.clear()
            self._underruns = 0
            self._overruns = 0
            self._drift_dropped = 0
            self._drift_inserted = 0
            self._high_ticks = 0
            self._low_ticks = 0
            self._last_output = None
            self._prebuffering = self._prebuffer_frames > 0
