"""Tests del jitter buffer.

Estos tests no usan red ni sounddevice. Verifican la lógica FIFO, prebuffer,
underrun y overrun con frames sintéticos de bytes.
"""

from server.jitter_buffer import JitterBuffer


def make_frame(value: int, size: int = 4) -> bytes:
    """Crea un frame de prueba relleno con un byte repetido.

    Usamos frames chicos (4 bytes) para que los tests sean legibles. El tamaño
    no afecta la lógica del buffer; lo importante es que sea consistente.
    """
    return bytes([value & 0xFF]) * size


def test_prebuffer_delivers_silence_until_ready():
    buf = JitterBuffer(frame_bytes=4, prebuffer_frames=2, max_frames=4)
    silence = bytes(4)

    # Apenas creado, está en prebuffering: debe dar silencio aunque pusheemos menos
    # de lo necesario.
    assert buf.pop() == silence
    buf.push(make_frame(1))
    assert buf.pop() == silence

    # Al llegar al segundo frame alcanza el prebuffer.
    buf.push(make_frame(2))
    s = buf.stats()
    assert s.prebuffering is False
    assert s.queued_frames == 2


def test_fifo_order():
    buf = JitterBuffer(frame_bytes=4, prebuffer_frames=2, max_frames=4)
    buf.push(make_frame(1))
    buf.push(make_frame(2))
    buf.push(make_frame(3))

    # Debe salir en el mismo orden en que entró.
    assert buf.pop() == make_frame(1)
    assert buf.pop() == make_frame(2)
    assert buf.pop() == make_frame(3)


def test_underrun_returns_silence_and_rearms_prebuffer():
    buf = JitterBuffer(frame_bytes=4, prebuffer_frames=2, max_frames=4)
    silence = bytes(4)
    buf.push(make_frame(1))
    buf.push(make_frame(2))

    assert buf.pop() == make_frame(1)
    assert buf.pop() == make_frame(2)
    # Buffer vacío: underrun, entrega silencio y vuelve a prebuffering.
    assert buf.pop() == silence

    s = buf.stats()
    assert s.underruns == 1
    assert s.prebuffering is True


def test_overrun_drops_oldest():
    buf = JitterBuffer(frame_bytes=4, prebuffer_frames=1, max_frames=2)
    buf.push(make_frame(1))
    buf.push(make_frame(2))
    # El tercero no entra: al estar lleno, se descarta el más viejo (1).
    buf.push(make_frame(3))

    s = buf.stats()
    assert s.overruns == 1
    assert s.queued_frames == 2
    assert buf.pop() == make_frame(2)
    assert buf.pop() == make_frame(3)


def test_ignores_wrong_size_frame():
    buf = JitterBuffer(frame_bytes=4, prebuffer_frames=1, max_frames=2)
    buf.push(b"\x01\x02")  # tamaño incorrecto
    s = buf.stats()
    assert s.queued_frames == 0
    assert s.overruns == 0


# ---------------------------------------------------------------------------
# Fase 5: jitter adaptativo y drift
# ---------------------------------------------------------------------------


def test_adaptive_raises_target_on_high_jitter_and_enters_prebuffer():
    buf = JitterBuffer(
        frame_bytes=4,
        prebuffer_frames=2,
        max_frames=10,
        min_prebuffer_frames=1,
        adapt_step_frames=2,
    )
    buf.push(make_frame(1))
    buf.push(make_frame(2))
    assert buf.pop() == make_frame(1)  # queue [2], playing
    assert buf.adapt(20.0) == 4
    assert buf.stats().prebuffering is True
    assert buf.pop() == bytes(4)  # espera a acumular el nuevo objetivo


def test_adaptive_lowers_target_without_glitching_while_playing():
    buf = JitterBuffer(
        frame_bytes=4,
        prebuffer_frames=4,
        max_frames=10,
        min_prebuffer_frames=1,
        adapt_step_frames=1,
    )
    for i in range(1, 5):
        buf.push(make_frame(i))
    assert buf.pop() == make_frame(1)
    assert buf.pop() == make_frame(2)  # queue [3, 4], len 2
    assert buf.adapt(0.0) == 3  # target baja a 3, pero ya está reproduciendo
    assert buf.stats().prebuffering is False
    assert buf.pop() == make_frame(3)


def test_adaptive_bounds_and_underrun_pressure():
    buf = JitterBuffer(
        frame_bytes=4,
        prebuffer_frames=3,
        max_frames=5,
        min_prebuffer_frames=1,
        adapt_step_frames=1,
    )
    for _ in range(10):
        buf.adapt(0.0)
    assert buf.target_prebuffer_frames == 1
    # Un underrun reciente fuerza subir aunque el jitter medido sea bajo.
    assert buf.adapt(0.0, underruns_recent=1) == 2
    for _ in range(10):
        buf.adapt(50.0)
    assert buf.target_prebuffer_frames == 5


def test_drift_fast_clock_drops_frames_when_level_stays_high():
    buf = JitterBuffer(
        frame_bytes=4,
        prebuffer_frames=2,
        max_frames=20,
        drift_high_ticks=3,
        drift_low_ticks=100,
    )
    for i in range(1, 7):  # queue len 6 > high watermark 4
        buf.push(make_frame(i))
    for i in range(7, 30):
        buf.push(make_frame(i))  # mantiene la cola alta (reloj emisor más rápido)
        buf.pop()
    s = buf.stats()
    assert s.drift_dropped > 0
    assert s.queued_frames <= buf._high_watermark()


def test_drift_slow_clock_duplicates_last_frame_when_level_low():
    buf = JitterBuffer(
        frame_bytes=4,
        prebuffer_frames=4,
        max_frames=10,
        drift_high_ticks=100,
        drift_low_ticks=2,
    )
    for i in range(1, 5):
        buf.push(make_frame(i))
    assert buf.pop() == make_frame(1)
    assert buf.pop() == make_frame(2)
    assert buf.pop() == make_frame(3)  # low_ticks=1, queue [4]
    assert buf.pop() == make_frame(3)  # low_ticks=2 -> duplica el último
    assert buf.pop() == make_frame(4)
    s = buf.stats()
    assert s.drift_inserted == 1
    assert s.underruns == 0


def test_reset_clears_drift_state_and_restarts_prebuffer():
    buf = JitterBuffer(frame_bytes=4, prebuffer_frames=2, max_frames=4)
    buf.push(make_frame(1))
    buf.push(make_frame(2))
    assert buf.pop() == make_frame(1)
    buf.reset()
    s = buf.stats()
    assert s.queued_frames == 0
    assert s.prebuffering is True
    assert s.drift_inserted == 0 and s.drift_dropped == 0
