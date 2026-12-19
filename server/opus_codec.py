"""Soporte Opus opcional para MakakinhoFalante (Fase 6).

El servidor funciona sin este módulo en modo PCM. Para decodificar paquetes
con FLAG_OPUS hace falta instalar `opuslib` y la librería nativa `libopus`
(ver README). El import es diferido para que el proyecto y los tests no
dependan de Opus cuando no se usa.

Cada paquete Opus transporta un frame de 10 ms mono a 48 kHz, que se decodifica
a exactamente 480 muestras PCM16 (960 bytes) para alimentar al JitterBuffer.
"""

from __future__ import annotations

from .config import CHANNELS, SAMPLE_RATE, SAMPLES_PER_FRAME


class OpusUnavailableError(RuntimeError):
    """No está instalado opuslib/libopus en este equipo."""


class OpusDecoder:
    """Decoder Opus de 48 kHz mono que entrega frames PCM16 de 10 ms."""

    def __init__(self, sample_rate: int = SAMPLE_RATE, channels: int = CHANNELS) -> None:
        try:
            import opuslib  # type: ignore[import-not-found]
        except Exception as exc:  # ImportError o fallo al cargar libopus
            raise OpusUnavailableError(
                "Opus no está disponible. Instalá opuslib y libopus "
                "(ver requirements-opus.txt y README.md)."
            ) from exc
        self._sample_rate = sample_rate
        self._channels = channels
        self._decoder = opuslib.Decoder(sample_rate, channels)

    def decode(self, payload: bytes) -> bytes:
        """Decodifica un frame Opus de 10 ms a 960 bytes PCM16 little-endian."""
        pcm = self._decoder.decode(payload, SAMPLES_PER_FRAME)
        expected = SAMPLES_PER_FRAME * self._channels * 2
        if len(pcm) != expected:
            raise ValueError(f"frame Opus decodificado con tamaño inesperado: {len(pcm)} != {expected}")
        return pcm


def create_decoder_if_available() -> OpusDecoder | None:
    """Devuelve un decoder si Opus está instalado, o None silenciosamente."""
    try:
        return OpusDecoder()
    except OpusUnavailableError:
        return None
