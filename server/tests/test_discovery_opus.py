"""Tests de Fase 6: anuncio de descubrimiento y soporte Opus opcional."""

from server.discovery import build_announcement, parse_announcement
from server.opus_codec import OpusUnavailableError, create_decoder_if_available


def test_discovery_round_trip():
    raw = build_announcement(
        name="PC-TEST",
        port=5005,
        sample_rate=48000,
        codec="pcm",
        requires_token=True,
    )
    parsed = parse_announcement(raw)
    assert parsed is not None
    assert parsed["name"] == "PC-TEST"
    assert parsed["port"] == 5005
    assert parsed["sample_rate"] == 48000
    assert parsed["codec"] == "pcm"
    assert parsed["requires_token"] is True
    assert parsed["protocol"] == 2


def test_discovery_rejects_invalid_payloads():
    assert parse_announcement(b"NO_MAGIC{}") is None
    assert parse_announcement(b"MFDSnot-json") is None
    assert parse_announcement(b'MFDS{"magic":"MFDS"}') is None
    assert parse_announcement(b'MFDS{"magic":"MFDS","name":"x","port":0}') is None


def test_opus_decoder_unavailable_is_graceful_if_not_installed():
    try:
        decoder = create_decoder_if_available()
    except OpusUnavailableError:
        decoder = None
    assert decoder is None or hasattr(decoder, "decode")
