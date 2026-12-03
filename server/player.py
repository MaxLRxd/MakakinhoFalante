"""Reproducción de audio en PC usando sounddevice/PortAudio.

Este módulo encapsula el OutputStream. La responsabilidad es:
- Abrir el dispositivo de salida correcto.
- Entregar frames al callback de audio a ritmo constante.
- Convertir PCM16 mono (transporte) a estéreo (VB-Cable / salida típica).

El callback de audio corre en un hilo de alta prioridad manejado por PortAudio.
Reglas del callback:
- No bloquear (no locks largos, no I/O, no allocaciones grandes innecesarias).
- No lanzar excepciones.
- Llenar siempre el buffer `outdata` completo.

Por eso el callback solo lee del JitterBuffer, que ya tiene silencio preparado
para underruns.
"""

from __future__ import annotations

import threading
from typing import Any

import numpy as np
import sounddevice as sd

from .config import OUTPUT_CHANNELS, SAMPLE_RATE
from .jitter_buffer import JitterBuffer


class AudioPlayer:
    """Maneja un OutputStream de sounddevice alimentado por un JitterBuffer."""

    def __init__(
        self,
        buffer: JitterBuffer,
        device: int | None,
        sample_rate: int = SAMPLE_RATE,
        channels: int = OUTPUT_CHANNELS,
        block_frames: int = 480,
    ) -> None:
        # Guardamos referencias y parámetros. No abrimos el stream todavía;
        # eso ocurre en start(), para que construir el objeto sea barato y
        # el llamador controle cuándo se reclama el dispositivo de audio.
        self._buffer = buffer
        self._device = device
        self._sample_rate = sample_rate
        self._channels = channels
        self._block_frames = block_frames

        # El stream se crea en start(). Lo tipamos como Any para evitar acople
        # fuerte al tipo interno de sounddevice.
        self._stream: Any = None

        # Lock para proteger start/stop ante llamadas concurrentes accidentales.
        self._state_lock = threading.Lock()

        # Prealocamos el frame de silencio como array numpy int16 con forma
        # (block_frames, channels). Lo reutiliza el callback cuando hay underrun.
        # shape (frames, channels) es el formato que espera sounddevice.
        self._silence = np.zeros((block_frames, channels), dtype=np.int16)

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    @property
    def channels(self) -> int:
        return self._channels

    @property
    def block_frames(self) -> int:
        return self._block_frames

    def _callback(self, outdata: np.ndarray, frames: int, time_info: Any, status: sd.CallbackFlags) -> None:
        """Callback invocado por PortAudio cuando necesita más audio.

        Args:
            outdata: buffer numpy que debemos llenar con muestras a reproducir.
                Tiene forma (frames, channels) y dtype int16.
            frames: cantidad de frames solicitados. Normalmente coincide con
                block_frames configurado.
            time_info: información de tiempos de PortAudio; no la usamos en Fase 2.
            status: flags de estado (underrun de PortAudio, overflow, etc.).
        """
        # Si PortAudio reporta problema, lo imprimimos. print en callback no es
        # ideal en producción, pero en Fase 2 es útil y poco frecuente.
        if status:
            print(f"audio callback status: {status}")

        try:
            # Pedimos un frame PCM16 mono al jitter buffer. Siempre devuelve
            # frame_bytes (silencio si no hay datos).
            raw = self._buffer.pop()

            # Convertimos bytes a muestras int16. frombuffer crea una vista sobre
            # los bytes sin copiar; dtype '<i2' fuerza little-endian int16.
            mono = np.frombuffer(raw, dtype="<i2")

            # Si por cualquier motivo el tamaño no coincide, entregamos silencio.
            # No debería pasar si el buffer valida tamaños, pero el callback no
            # puede darse el lujo de escribir fuera de rango.
            if mono.shape[0] != frames:
                outdata[:] = self._silence[:frames]
                return

            if self._channels == 1:
                # Caso simple: salida mono, copiamos tal cual.
                outdata[:, 0] = mono
            else:
                # Duplicamos el mono en todos los canales de salida (L y R).
                # np.repeat crea una copia con forma (frames*channels); reshape
                # la acomoda a (frames, channels). Para 480x2 es muy barato.
                outdata[:] = np.repeat(mono, self._channels).reshape(frames, self._channels)

        except Exception:
            # El callback no debe propagar excepciones a PortAudio. En caso de
            # cualquier error inesperado, entregamos silencio para mantener el
            # stream vivo.
            outdata[:] = self._silence[:frames]

    def start(self) -> None:
        """Abre e inicia el stream de audio."""
        with self._state_lock:
            if self._stream is not None:
                return

            # OutputStream crea el stream de salida.
            # samplerate: debe coincidir con la tasa de los frames recibidos.
            # blocksize: cantidad de frames por callback; usamos 480 (=10ms a 48k).
            # dtype int16: coincide con el PCM16 del protocolo.
            # channels: 2 para VB-Cable/estéreo.
            # callback: función que PortAudio llama cuando necesita datos.
            stream = sd.OutputStream(
                samplerate=self._sample_rate,
                blocksize=self._block_frames,
                device=self._device,
                channels=self._channels,
                dtype="int16",
                callback=self._callback,
            )
            stream.start()
            self._stream = stream

    def stop(self) -> None:
        """Detiene y cierra el stream de audio."""
        with self._state_lock:
            if self._stream is None:
                return
            # stop() detiene el callback; close() libera el dispositivo.
            # Hacemos ambas cosas y toleramos errores para no dejar estado sucio.
            try:
                self._stream.stop()
            finally:
                try:
                    self._stream.close()
                finally:
                    self._stream = None
