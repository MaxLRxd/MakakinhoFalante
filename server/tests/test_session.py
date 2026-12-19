"""Tests de Fase 5: sesión, reconexión, token y carga con tráfico imperfecto."""

import random

import pytest

from server.config import PAYLOAD_BYTES
from server.jitter_buffer import JitterBuffer
from server.protocol import Packet, ProtocolError, decode, encode
from server.session import SessionTracker

ADDR_A = ("192.168.42.2", 40000)
ADDR_B = ("192.168.42.3", 40001)
NOW = 100.0


def make_packet(
    seq: int,
    timestamp_ms: int | None = None,
    token: int | None = None,
    flags: int = 0,
    payload: bytes | None = None,
) -> Packet:
    if timestamp_ms is None:
        timestamp_ms = seq * 10
    if payload is None:
        payload = bytes(PAYLOAD_BYTES)
    raw = encode(
        seq=seq,
        timestamp_ms=timestamp_ms,
        payload=payload,
        flags=flags,
        token=token,
    )
    return decode(raw)


def test_first_packet_connects_and_resets_buffer():
    s = SessionTracker()
    out = s.on_packet(make_packet(0), ADDR_A, NOW)
    assert out.accepted
    assert out.just_connected
    assert out.reset_buffer
    assert s.connected
    assert s.expected_seq == 1


def test_in_order_sequence():
    s = SessionTracker()
    s.on_packet(make_packet(0), ADDR_A, NOW)
    for seq in range(1, 5):
        out = s.on_packet(make_packet(seq), ADDR_A, NOW + seq * 0.01)
        assert out.accepted and out.reason == "ok"
        assert out.pad_frames == 0 and out.lost == 0
    assert s.expected_seq == 5


def test_loss_pads_silence_frames():
    s = SessionTracker(max_pad_frames=10)
    s.on_packet(make_packet(0), ADDR_A, NOW)
    # Faltan seq 1 y 2; llega 3.
    out = s.on_packet(make_packet(3), ADDR_A, NOW + 0.03)
    assert out.accepted
    assert out.lost == 2
    assert out.pad_frames == 2
    assert s.expected_seq == 4


def test_large_gap_resyncs_without_padding_forever():
    s = SessionTracker(resync_gap_frames=50, max_pad_frames=10)
    s.on_packet(make_packet(0), ADDR_A, NOW)
    out = s.on_packet(make_packet(500), ADDR_A, NOW + 5.0)
    assert out.accepted
    assert out.reason == "resync"
    assert out.resync and out.reset_buffer
    assert out.pad_frames == 0
    assert s.expected_seq == 501


def test_duplicate_and_out_of_order_are_dropped():
    s = SessionTracker()
    s.on_packet(make_packet(0), ADDR_A, NOW)
    s.on_packet(make_packet(1), ADDR_A, NOW + 0.01)
    dup = s.on_packet(make_packet(1), ADDR_A, NOW + 0.02)
    assert not dup.accepted and dup.reason == "duplicate"
    assert s.expected_seq == 2

    # Llega 4 (se cuenta pérdida 2,3 y espera 5), luego llega 3 tarde.
    s.on_packet(make_packet(4), ADDR_A, NOW + 0.04)
    late = s.on_packet(make_packet(3), ADDR_A, NOW + 0.05)
    assert not late.accepted and late.reason == "out_of_order"
    stats = s.snapshot(reset=True)
    assert stats.dup == 1
    assert stats.ooo == 1
    assert stats.lost == 2


def test_timeout_disconnects_and_next_packet_reconnects():
    s = SessionTracker(timeout_ms=1500)
    s.on_packet(make_packet(0), ADDR_A, NOW)
    assert s.check_timeout(NOW + 1.0) is False
    assert s.check_timeout(NOW + 1.6) is True
    assert s.connected is False
    assert s.snapshot(reset=False).connected is False

    # La fuente vuelve con la secuencia reiniciada: se reconecta automáticamente.
    out = s.on_packet(make_packet(0), ADDR_A, NOW + 2.0)
    assert out.accepted and out.just_connected and out.reset_buffer
    assert s.connected
    assert s.expected_seq == 1


def test_shared_token_rejects_missing_and_wrong_tokens():
    token = 0xCAFEBABE
    s = SessionTracker(token=token)
    no_token = s.on_packet(make_packet(0), ADDR_A, NOW)
    assert not no_token.accepted and no_token.reason == "unauth"
    wrong = s.on_packet(make_packet(0, token=0x1234), ADDR_A, NOW)
    assert not wrong.accepted and wrong.reason == "unauth"
    ok = s.on_packet(make_packet(0, token=token), ADDR_A, NOW)
    assert ok.accepted and ok.just_connected
    assert s.snapshot().unauth == 2


def test_source_change_resets_stream():
    s = SessionTracker()
    s.on_packet(make_packet(0), ADDR_A, NOW)
    s.on_packet(make_packet(1), ADDR_A, NOW + 0.01)
    out = s.on_packet(make_packet(50), ADDR_B, NOW + 0.02)
    assert out.accepted and out.just_connected and out.reset_buffer
    assert s.source == ADDR_B
    assert s.expected_seq == 51


def test_jitter_ewma_reacts_to_variable_arrival():
    s = SessionTracker()
    # Llegadas perfectamente periódicas: jitter ~0.
    for seq in range(5):
        s.on_packet(make_packet(seq), ADDR_A, seq * 0.010)
    assert s.jitter_ms == pytest.approx(0.0, abs=1e-6)

    # Un paquete llega 30 ms tarde: el EWMA sube.
    s.on_packet(make_packet(5), ADDR_A, 5 * 0.010 + 0.030)
    assert s.jitter_ms > 0.0


def test_load_mixed_loss_duplicates_reorder_garbage():
    """Simulación de carga: 20 s de audio con tráfico imperfecto."""
    rng = random.Random(1337)
    total_ticks = 2000
    frame_bytes = PAYLOAD_BYTES
    silence = bytes(frame_bytes)

    tracker = SessionTracker(timeout_ms=1500)
    buffer = JitterBuffer(
        frame_bytes=frame_bytes,
        prebuffer_frames=12,
        max_frames=80,
        min_prebuffer_frames=6,
        adapt_step_frames=2,
        drift_high_ticks=20,
        drift_low_ticks=5,
    )

    delayed: bytes | None = None
    garbage_sent = 0

    for tick in range(total_ticks):
        now = tick * 0.010
        seq = tick
        arrivals: list[bytes] = []

        if rng.random() >= 0.01:  # 1% pérdida
            payload = bytes([seq & 0xFF]) * frame_bytes
            raw = encode(seq=seq, timestamp_ms=seq * 10, payload=payload)

            if rng.random() < 0.005:  # duplicado
                arrivals.append(raw)
                arrivals.append(raw)
            elif rng.random() < 0.005 and delayed is None:
                # Retenemos este paquete para que llegue fuera de orden.
                delayed = raw
            else:
                arrivals.append(raw)

        if delayed is not None and arrivals:
            # El paquete nuevo llegó primero; el retenido llega tarde.
            arrivals.append(delayed)
            delayed = None

        if rng.random() < 0.002:  # basura: cabecera inválida o truncada
            arrivals.insert(0, b"\x00\x01basura" + bytes([tick & 0xFF]) * 20)
            garbage_sent += 1

        for raw in arrivals:
            try:
                pkt = decode(raw)
            except ProtocolError:
                tracker.mark_bad()
                continue
            out = tracker.on_packet(pkt, ADDR_A, now)
            if out.accepted:
                if out.reset_buffer:
                    buffer.reset()
                for _ in range(out.pad_frames):
                    buffer.push(silence)
                if out.push_payload:
                    buffer.push(pkt.payload)

        # Callback de audio a 100 Hz (consume un frame cada 10 ms).
        buffer.pop()

    stats = tracker.snapshot(reset=False)
    buf_stats = buffer.stats()

    assert stats.rx > 1800
    assert stats.lost > 0
    assert stats.dup > 0
    assert stats.ooo > 0
    assert stats.bad == garbage_sent
    # El buffer nunca crece sin control y no se queda en underrun permanente.
    assert buf_stats.queued_frames <= 80
    assert buf_stats.underruns < 50
    assert tracker.connected
