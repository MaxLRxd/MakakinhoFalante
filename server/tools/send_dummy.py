"""Emisor UDP de frames falsos para probar el servidor sin Android.

Genera paquetes con la misma cabecera y tamaño de payload que usará el cliente
real (960 bytes = 10 ms de PCM16 mono a 48 kHz). El payload es silencio
(bytes en cero), suficiente para validar transporte, secuencia y jitter.

Uso típico desde la raíz del repo, con el venv activo:
    python -m server.tools.send_dummy --host 127.0.0.1 --port 5005
"""

import argparse
import socket
import time

from server.config import PAYLOAD_BYTES, UDP_PORT
from server.protocol import encode


def main() -> None:
    """Envía paquetes UDP a una tasa fija."""
    # Argumentos CLI para no editar código al cambiar destino o duración.
    parser = argparse.ArgumentParser(description="Envia frames UDP dummy al servidor MakakinhoFalante")
    parser.add_argument("--host", default="127.0.0.1", help="IP del servidor destino")
    parser.add_argument("--port", type=int, default=UDP_PORT, help="Puerto UDP del servidor")
    parser.add_argument("--rate", type=float, default=100.0, help="Paquetes por segundo")
    parser.add_argument("--seconds", type=float, default=0.0, help="Duración; 0 = infinito")
    parser.add_argument("--token", type=int, default=0, help="Token compartido opcional (0=sin token)")
    args = parser.parse_args()

    # Validación básica para evitar división por cero o sleep negativo.
    if args.rate <= 0:
        raise SystemExit("--rate debe ser mayor que 0")
    if args.seconds < 0:
        raise SystemExit("--seconds no puede ser negativo")

    # Socket UDP IPv4. No hacemos bind: el OS elige un puerto origen efímero.
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    # Payload de silencio: 960 bytes en cero. En PCM16 little-endian, cero
    # representa silencio. bytes(N) crea N bytes con valor 0x00.
    payload = bytes(PAYLOAD_BYTES)

    # Intervalo entre paquetes. 100 pkt/s => 0.01 s = 10 ms.
    interval = 1.0 / args.rate

    # seq arranca en 0 y se incrementa por paquete. Lo enmascaramos a uint32
    # para simular el wraparound real del protocolo.
    seq = 0

    # perf_counter es un reloj monotónico de alta resolución, ideal para medir
    # intervalos. monotonic() también serviría; perf_counter suele tener mejor
    # precisión para scheduling corto.
    start = time.perf_counter()
    next_send = start
    sent = 0

    try:
        while True:
            now = time.perf_counter()

            # Si se pidió duración finita, salimos al cumplirla.
            if args.seconds and (now - start) >= args.seconds:
                break

            # Espera activa-suave: si falta tiempo, dormimos lo que queda.
            # sleep no es perfecto en Windows (resolución típica ~15 ms por defecto,
            # aunque perf_counter es preciso), pero para una prueba de transporte
            # en Fase 1 alcanza. En envío de audio real se usan timers más precisos.
            if now < next_send:
                time.sleep(next_send - now)

            # Timestamp del emisor en ms. Lo enmascaramos a uint64 como define
            # el protocolo. En Fase 1 sirve para debug/jitter, no para latencia
            # absoluta porque reloj emisor y receptor no están sincronizados.
            ts_ms = int(time.monotonic() * 1000) & 0xFFFFFFFFFFFFFFFF

            # encode() arma cabecera+payload; sendto() manda el datagrama UDP.
            packet = encode(
                seq=seq,
                timestamp_ms=ts_ms,
                payload=payload,
                token=args.token if args.token else None,
            )
            sock.sendto(packet, (args.host, args.port))

            # Avanzamos secuencia con wraparound uint32.
            seq = (seq + 1) & 0xFFFFFFFF
            sent += 1

            # Programamos el próximo envío sumando intervalos fijos desde next_send,
            # no desde "now". Esto evita drift acumulado por el tiempo que tarda
            # el código en ejecutarse.
            next_send += interval

            # Si nos atrasamos mucho (por ejemplo la PC se suspendió), reseteamos
            # la agenda para no mandar una ráfaga gigante de catch-up.
            if now - next_send > 1.0:
                next_send = now + interval

    except KeyboardInterrupt:
        # Permite cortar con Ctrl+C sin traceback feo.
        print("\nInterrumpido por el usuario")
    finally:
        # Cierra el socket aunque haya error o Ctrl+C.
        sock.close()
        elapsed = time.perf_counter() - start
        rate = (sent / elapsed) if elapsed > 0 else 0.0
        print(f"sent={sent} elapsed={elapsed:.2f}s rate={rate:.1f}pkt/s")


if __name__ == "__main__":
    main()
