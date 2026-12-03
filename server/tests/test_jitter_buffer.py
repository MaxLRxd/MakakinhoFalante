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
