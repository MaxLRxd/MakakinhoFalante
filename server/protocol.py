"""Codificación y decodificación del protocolo UDP.

El protocolo define cómo se empaqueta el audio en datagramas UDP. UDP no
garantiza entrega, orden ni integridad más allá de un checksum opcional, así
que la cabecera propia agrega la información mínima para validar y diagnosticar.

Formato de paquete (little-endian):
    magic        2 bytes  b"MF"
    version      1 byte   versión del protocolo
    flags        1 byte   reservado para uso futuro
    seq          4 bytes  número de secuencia uint32, se incrementa por paquete
    timestamp_ms 8 bytes  marca de tiempo uint64 en milisegundos del emisor
    payload      N bytes  audio PCM 16-bit little-endian, mono

Total de cabecera: 16 bytes. Payload esperado en Fase 1: 960 bytes.
"""

import struct
from dataclasses import dataclass

from .config import HEADER_FMT, HEADER_SIZE, MAGIC, PAYLOAD_BYTES, VERSION


class ProtocolError(ValueError):
    """Error de validación de protocolo.

    Hereda de ValueError porque el problema es un valor/bytes inválido.
    Usar una excepción propia permite capturarla específicamente sin atrapar
    otros ValueError no relacionados.
    """


@dataclass(slots=True)
class Packet:
    """Representa un paquete ya decodificado y validado.

    slots=True evita el diccionario interno por instancia (__dict__), haciendo
    el objeto más liviano. Para paquetes de audio recibidos a 100 Hz es un
    detalle menor, pero no tiene costo y es buena práctica en dataclasses
    simples.

    Campos:
        version: versión de protocolo leída del paquete.
        flags: byte de flags reservado; hoy 0.
        seq: secuencia uint32 del emisor. Sirve para detectar pérdida/duplicados.
        timestamp_ms: tiempo del emisor en ms. Útil para jitter/debug; no sirve
            para latencia absoluta porque los relojes no están sincronizados.
        payload: bytes PCM 16-bit sin la cabecera.
    """

    version: int
    flags: int
    seq: int
    timestamp_ms: int
    payload: bytes


def encode(seq: int, timestamp_ms: int, payload: bytes, flags: int = 0, version: int = VERSION) -> bytes:
    """Serializa un paquete a bytes para enviarlo por UDP.

    Args:
        seq: número de secuencia. Se enmascara a uint32 (& 0xFFFFFFFF) para que
            valores fuera de rango no rompan struct.pack y para modelar el
            wraparound natural de un contador de 32 bits.
        timestamp_ms: marca de tiempo del emisor en ms. Se enmascara a uint64.
        payload: audio PCM 16-bit. Debe tener longitud par porque cada muestra
            son 2 bytes; una longitud impar indica datos cortados o mal formados.
        flags: byte reservado para señales futuras (mute, etc.). Se enmascara a
            uint8 (& 0xFF).
        version: versión del protocolo. Por defecto usa la versión actual.

    Returns:
        bytes: cabecera + payload, listos para socket.sendto().

    Raises:
        ProtocolError: si el payload tiene longitud impar.
    """
    # PCM 16-bit = 2 bytes por muestra. Si la cantidad de bytes es impar,
    # falta medio sample y np.frombuffer(dtype=int16) fallaría o daría basura.
    if len(payload) % 2 != 0:
        raise ProtocolError(f"payload PCM16 debe tener longitud par, recibido {len(payload)}")

    # struct.pack arma los bytes según HEADER_FMT. Las máscaras (& ...) evitan
    # OverflowError si el llamador pasa un entero fuera del rango del tipo.
    header = struct.pack(
        HEADER_FMT,
        MAGIC,
        version & 0xFF,
        flags & 0xFF,
        seq & 0xFFFFFFFF,
        timestamp_ms & 0xFFFFFFFFFFFFFFFF,
    )
    # Concatenación de bytes: crea un nuevo objeto bytes con header+payload.
    return header + payload


def decode(data: bytes) -> Packet:
    """Valida y deserializa bytes recibidos por UDP.

    La validación es defensiva: cualquier dato que llegue al puerto puede no ser
    un paquete nuestro. Es mejor rechazar y seguir corriendo que crashear.

    Args:
        data: bytes crudos recibidos por socket.recvfrom().

    Returns:
        Packet: paquete decodificado.

    Raises:
        ProtocolError: si el paquete es corto, tiene magic/version incorrectos
            o el payload no tiene forma válida.
    """
    # Rechazo temprano: si ni siquiera alcanza para la cabecera, no hay nada que leer.
    if len(data) < HEADER_SIZE:
        raise ProtocolError(f"paquete demasiado corto: {len(data)} bytes < {HEADER_SIZE}")

    # struct.unpack devuelve una tupla con los campos en el orden de HEADER_FMT.
    # Solo desempaquetamos la cabecera; el resto es payload.
    magic, version, flags, seq, timestamp_ms = struct.unpack(HEADER_FMT, data[:HEADER_SIZE])

    # Validar magic antes que nada: la forma más barata de descartar basura.
    if magic != MAGIC:
        raise ProtocolError(f"magic inválido: {magic!r}")

    # Versión explícita: si cambia el formato, preferimos fallar claro.
    if version != VERSION:
        raise ProtocolError(f"versión no soportada: {version}")

    # El payload es todo lo que viene después de la cabecera.
    payload = data[HEADER_SIZE:]

    # Validación de PCM16: cada muestra son 2 bytes.
    if len(payload) % 2 != 0:
        raise ProtocolError(f"payload PCM16 impar: {len(payload)} bytes")

    # En Fase 1 esperamos frames de 10 ms exactos. Hacemos la validación
    # explícita para detectar configuraciones desalineadas entre emisor y receptor.
    if len(payload) != PAYLOAD_BYTES:
        raise ProtocolError(
            f"tamaño de payload inesperado: {len(payload)} bytes, esperado {PAYLOAD_BYTES}"
        )

    return Packet(
        version=version,
        flags=flags,
        seq=seq,
        timestamp_ms=timestamp_ms,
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
