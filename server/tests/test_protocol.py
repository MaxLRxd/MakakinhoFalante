"""Tests del protocolo UDP.

Estos tests validan la capa más crítica de Fase 1: que los bytes se serialicen
y deserialicen correctamente, y que datos inválidos se rechacen con claridad.

Se ejecutan desde la raíz del repo con:
    python -m pytest server/tests -q
"""

import struct

import pytest

from server.config import (
    FLAG_MUTE,
    FLAG_OPUS,
    FLAG_SILENCE,
    HEADER_FMT,
    HEADER_SIZE,
    MAGIC,
    MAX_OPUS_PAYLOAD,
    PAYLOAD_BYTES,
    VERSION,
)
from server.protocol import Packet, ProtocolError, decode, encode, seq_diff


def test_header_size_matches_format():
    """El tamaño calculado debe coincidir con el formato real.

    Este test protege contra cambios accidentales en HEADER_FMT/HEADER_SIZE.
    Si alguien agrega un campo al formato y olvida revisar el resto, este test
    falla temprano.
    """
    assert HEADER_SIZE == struct.calcsize(HEADER_FMT)
    assert HEADER_SIZE == 16


def test_round_trip():
    """Encode seguido de decode debe devolver el mismo paquete.

    Usamos un payload del tamaño real (960 bytes). bytes(PAYLOAD_BYTES) crea
    silencio PCM16: todos ceros.
    """
    payload = bytes(PAYLOAD_BYTES)
    raw = encode(seq=42, timestamp_ms=123456789, payload=payload, flags=7)

    # El resultado de encode debe ser cabecera + payload.
    assert len(raw) == HEADER_SIZE + PAYLOAD_BYTES

    pkt = decode(raw)

    assert pkt == Packet(
        version=VERSION,
        flags=3,
        seq=42,
        timestamp_ms=123456789,
        token=None,
        payload=payload,
    )


def test_round_trip_preserves_payload_bytes():
    """El payload no debe alterarse ni reordenarse.

    Usamos un patrón no-cero para detectar cualquier corrupción.
    """
    payload = bytes(range(256)) * 3 + bytes(range(192))  # 960 bytes
    assert len(payload) == PAYLOAD_BYTES
    pkt = decode(encode(seq=1, timestamp_ms=2, payload=payload))
    assert pkt.payload == payload


def test_short_packet_raises():
    """Un paquete más corto que la cabecera no se puede decodificar."""
    with pytest.raises(ProtocolError, match="demasiado corto"):
        decode(b"\x00" * (HEADER_SIZE - 1))


def test_bad_magic_raises():
    """Magic incorrecto indica que no es un paquete de nuestro protocolo."""
    raw = bytearray(encode(seq=1, timestamp_ms=1, payload=bytes(PAYLOAD_BYTES)))
    raw[0] = 0x00  # rompemos el primer byte del magic
    with pytest.raises(ProtocolError, match="magic inválido"):
        decode(bytes(raw))


def test_bad_version_raises():
    """Una versión desconocida debe rechazarse explícitamente."""
    raw = bytearray(encode(seq=1, timestamp_ms=1, payload=bytes(PAYLOAD_BYTES)))
    raw[2] = 99  # offset 2: campo version (2 bytes magic + 1 byte version)
    with pytest.raises(ProtocolError, match="versión no soportada"):
        decode(bytes(raw))


def test_token_round_trip():
    payload = bytes(PAYLOAD_BYTES)
    raw = encode(seq=1, timestamp_ms=2, payload=payload, token=0xAABBCCDD)
    pkt = decode(raw)
    assert pkt.token == 0xAABBCCDD
    assert pkt.flags & 0x04
    assert pkt.payload == payload


def test_odd_payload_raises():
    """PCM16 usa 2 bytes por muestra; un payload impar está corrupto/cortado."""
    # Construimos un paquete con payload válido y le agregamos 1 byte extra.
    raw = encode(seq=1, timestamp_ms=1, payload=bytes(PAYLOAD_BYTES))
    with pytest.raises(ProtocolError, match="payload PCM16 impar"):
        decode(raw + b"\x00")


def test_unexpected_payload_size_raises():
    """En Fase 1 el tamaño de frame es fijo; tamaños distintos indican desalineación."""
    raw = encode(seq=1, timestamp_ms=1, payload=bytes(2))  # payload válido pero de 2 bytes
    # encode acepta payload par de cualquier tamaño; decode en Fase 1 lo rechaza
    # si no coincide con PAYLOAD_BYTES.
    with pytest.raises(ProtocolError, match="tamaño de payload inesperado"):
        decode(raw)


def test_encode_rejects_odd_payload():
    """La validación también debe existir del lado emisor."""
    with pytest.raises(ProtocolError, match="longitud par"):
        encode(seq=1, timestamp_ms=1, payload=b"\x00")


def test_silence_empty_payload_round_trip():
    """VAD/mute pueden enviar solo cabecera (sin 960 bytes de ceros)."""
    raw = encode(seq=7, timestamp_ms=99, payload=b"", flags=FLAG_SILENCE)
    pkt = decode(raw)
    assert len(raw) == HEADER_SIZE
    assert pkt.payload == b""
    assert pkt.flags & FLAG_SILENCE


def test_mute_empty_payload_round_trip():
    raw = encode(seq=8, timestamp_ms=100, payload=b"", flags=FLAG_MUTE)
    pkt = decode(raw)
    assert pkt.payload == b""
    assert pkt.flags & FLAG_MUTE


def test_empty_payload_without_flag_still_rejected():
    raw = encode(seq=9, timestamp_ms=101, payload=b"")
    with pytest.raises(ProtocolError, match="tamaño de payload inesperado"):
        decode(raw)


def test_opus_variable_payload_round_trip():
    """Un frame Opus no es PCM16: longitud variable e impar permitida."""
    payload = b"\x01\x02\x03\x04\x05"
    raw = encode(seq=10, timestamp_ms=102, payload=payload, flags=FLAG_OPUS)
    pkt = decode(raw)
    assert pkt.flags & FLAG_OPUS
    assert pkt.payload == payload


def test_opus_empty_payload_rejected():
    raw = encode(seq=11, timestamp_ms=103, payload=b"", flags=FLAG_OPUS)
    with pytest.raises(ProtocolError, match="Opus sin payload"):
        decode(raw)


def test_opus_oversized_payload_rejected():
    raw = encode(
        seq=12,
        timestamp_ms=104,
        payload=b"\x00" * (MAX_OPUS_PAYLOAD + 1),
        flags=FLAG_OPUS,
    )
    with pytest.raises(ProtocolError, match="demasiado grande"):
        decode(raw)


def test_token_with_silence_empty_payload():
    raw = encode(seq=13, timestamp_ms=105, payload=b"", flags=FLAG_SILENCE, token=0x12345678)
    pkt = decode(raw)
    assert pkt.token == 0x12345678
    assert pkt.payload == b""


def test_seq_wraparound_diff():
    """La diferencia de secuencia debe manejar el wraparound uint32."""
    # De 0xFFFFFFFF a 0 hay +1 en un contador circular de 32 bits.
    assert seq_diff(0, 0xFFFFFFFF) == 1
    # Salto normal hacia adelante.
    assert seq_diff(10, 5) == 5
    # Paquete viejo/duplicado: llegó uno antes de lo esperado.
    assert seq_diff(5, 10) == -5
    # Wraparound grande pero válido en signed 32-bit.
    assert seq_diff(1, 0xFFFFFFFE) == 3
    # Caso inverso.
    assert seq_diff(0xFFFFFFFF, 0) == -1
