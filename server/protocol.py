"""Codificación y decodificación del protocolo UDP.

Formato v2 (little-endian):
    magic        2 bytes  b"MF"
    version      1 byte
    flags        1 byte   FLAG_MUTE|FLAG_SILENCE|FLAG_TOKEN|FLAG_OPUS
    seq          4 bytes  uint32
    timestamp_ms 8 bytes  uint64
    [token]      4 bytes  uint32 opcional si FLAG_TOKEN
    payload      N bytes
        - PCM16 mono de 960 bytes (10 ms a 48 kHz) por defecto.
        - vacío si FLAG_MUTE o FLAG_SILENCE (VAD/mute sin gastar ancho de banda).
        - tamaño variable (máx. MAX_OPUS_PAYLOAD) si FLAG_OPUS.

Total cabecera sin token: 16 bytes. Payload PCM de audio: 960 bytes.
"""

import struct
from dataclasses import dataclass

from .config import (
    FLAG_MUTE,
    FLAG_OPUS,
    FLAG_SILENCE,
    FLAG_TOKEN,
    HEADER_FMT,
    HEADER_SIZE,
    MAGIC,
    MAX_OPUS_PAYLOAD,
    PAYLOAD_BYTES,
    TOKEN_BYTES,
    VERSION,
)


class ProtocolError(ValueError):
    """Error de validación de protocolo.

    Hereda de ValueError porque el problema es un valor/bytes inválido.
    Usar una excepción propia permite capturarla específicamente sin atrapar
    otros ValueError no relacionados.
    """


@dataclass(slots=True)
class Packet:
    """Paquete decodificado y validado."""

    version: int
    flags: int
    seq: int
    timestamp_ms: int
    token: int | None
    payload: bytes


def encode(
    seq: int,
    timestamp_ms: int,
    payload: bytes,
    flags: int = 0,
    version: int = VERSION,
    token: int | None = None,
) -> bytes:
    """Serializa un paquete a bytes para enviarlo por UDP."""
    # Opus es un flujo comprimido: su longitud no tiene por qué ser par.
    # El resto (PCM16, silencio vacío) sí debe mantener paridad.
    if not (flags & FLAG_OPUS) and len(payload) % 2 != 0:
        raise ProtocolError(f"payload PCM16 debe tener longitud par, recibido {len(payload)}")

    flags = flags & 0xFF
    if token is not None:
        flags |= FLAG_TOKEN
    else:
        flags &= ~FLAG_TOKEN & 0xFF

    header = struct.pack(
        HEADER_FMT,
        MAGIC,
        version & 0xFF,
        flags,
        seq & 0xFFFFFFFF,
        timestamp_ms & 0xFFFFFFFFFFFFFFFF,
    )
    body = bytearray(header)
    if token is not None:
        body += struct.pack("<I", token & 0xFFFFFFFF)
    body += payload
    return bytes(body)


def decode(data: bytes) -> Packet:
    """Valida y deserializa bytes recibidos por UDP."""
    if len(data) < HEADER_SIZE:
        raise ProtocolError(f"paquete demasiado corto: {len(data)} bytes < {HEADER_SIZE}")

    magic, version, flags, seq, timestamp_ms = struct.unpack(HEADER_FMT, data[:HEADER_SIZE])

    if magic != MAGIC:
        raise ProtocolError(f"magic inválido: {magic!r}")
    if version not in (1, VERSION):
        raise ProtocolError(f"versión no soportada: {version}")

    rest = data[HEADER_SIZE:]
    token = None
    if flags & FLAG_TOKEN:
        if len(rest) < TOKEN_BYTES:
            raise ProtocolError("paquete con FLAG_TOKEN pero sin token")
        (token,) = struct.unpack("<I", rest[:TOKEN_BYTES])
        rest = rest[TOKEN_BYTES:]

    payload = rest
    if flags & FLAG_OPUS:
        if len(payload) == 0:
            raise ProtocolError("paquete Opus sin payload")
        if len(payload) > MAX_OPUS_PAYLOAD:
            raise ProtocolError(
                f"payload Opus demasiado grande: {len(payload)} bytes > {MAX_OPUS_PAYLOAD}"
            )
    else:
        # Silencio/mute pueden viajar sin payload para ahorrar ancho de banda.
        if len(payload) == 0 and (flags & (FLAG_SILENCE | FLAG_MUTE)):
            pass
        else:
            if len(payload) % 2 != 0:
                raise ProtocolError(f"payload PCM16 impar: {len(payload)} bytes")
            if len(payload) != PAYLOAD_BYTES:
                raise ProtocolError(
                    f"tamaño de payload inesperado: {len(payload)} bytes, esperado {PAYLOAD_BYTES}"
                )

    return Packet(
        version=version,
        flags=flags,
        seq=seq,
        timestamp_ms=timestamp_ms,
        token=token,
        payload=payload,
    )


def seq_diff(a: int, b: int) -> int:
    """Calcula la diferencia signed entre dos secuencias uint32.

    Se usa para saber cuántos paquetes avanzó la secuencia, considerando
    wraparound. Por ejemplo, si a=0 y b=0xFFFFFFFF, la diferencia real es +1
    (la secuencia dio la vuelta), no -4294967295.

    El resultado está en el rango [-2^31, 2^31-1], que es suficiente para
    detectar saltos razonables. Saltos enormes son ambiguos por definición en
    un contador circular; para este caso de uso (audio en LAN) no ocurren.

    Args:
        a: secuencia más reciente.
        b: secuencia de referencia/esperada.

    Returns:
        int: a - b interpretado como signed 32-bit.
    """
    # Restamos en espacio uint32.
    diff = (a - b) & 0xFFFFFFFF
    # Si el bit de signo de 32 bits está prendido, interpretamos como negativo.
    if diff >= 0x80000000:
        return diff - 0x100000000
    return diff
