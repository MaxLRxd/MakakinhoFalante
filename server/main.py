"""Servidor UDP de Fase 1: recepción, validación y estadísticas.

Este módulo NO reproduce audio todavía. Su único trabajo es:
1. Escuchar paquetes UDP en un puerto.
2. Validarlos con el protocolo.
3. Medir continuidad de secuencia (pérdida, duplicados, fuera de orden).
4. Mostrar estadísticas periódicas por consola.

La reproducción con jitter buffer y sounddevice llega en Fase 2. Separar esto
permite verificar el transporte antes de meter la complejidad del audio.
"""

import argparse
import socket
import time

from .config import MAX_PACKET_SIZE, UDP_IP, UDP_PORT
from .protocol import ProtocolError, decode, seq_diff


def main() -> None:
    """Punto de entrada del servidor.

    Se ejecuta con: python -m server.main [--host 0.0.0.0] [--port 5005]
    """
    # argparse permite pasar host/port por línea de comandos sin tocar config.py.
    # Útil para pruebas o si el puerto 5005 está ocupado.
    parser = argparse.ArgumentParser(description="Servidor UDP MakakinhoFalante (Fase 1)")
    parser.add_argument("--host", default=UDP_IP, help="IP de escucha; 0.0.0.0 = todas las interfaces")
    parser.add_argument("--port", type=int, default=UDP_PORT, help="Puerto UDP de escucha")
    args = parser.parse_args()

    # AF_INET = IPv4. SOCK_DGRAM = UDP (datagramas, sin conexión).
    # TCP (SOCK_STREAM) sería otra opción, pero para audio en tiempo real
    # preferimos UDP por menor latencia y porque perder un frame viejo es mejor
    # que bloquearse esperando retransmisión.
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    # bind asocia el socket a una IP:puerto local. Desde acá, el OS entrega
    # a este socket los datagramas UDP que lleguen a ese puerto.
    sock.bind((args.host, args.port))

    # Timeout de 1 segundo en recvfrom. Sin timeout, recvfrom bloquearía para
    # siempre si no llegan paquetes y no podríamos imprimir stats periódicas ni
    # salir limpiamente con Ctrl+C en algunos escenarios. Con timeout, el loop
    # "despierta" cada segundo aunque no haya datos.
    sock.settimeout(1.0)

    print(f"Escuchando UDP en {args.host}:{args.port}")

    # --- Estado de secuencia ---
    # expected_seq es el próximo seq que esperamos. None hasta recibir el primer
    # paquete válido; así no contamos como "pérdida" lo que pasó antes de arrancar.
    expected_seq = None

    # --- Contadores del intervalo de reporte ---
    # Se resetean cada vez que imprimimos stats para ver el comportamiento reciente.
    rx = 0       # paquetes válidos recibidos
    bad = 0      # paquetes inválidos (no decodifican o fallan validación)
    lost = 0     # paquetes que esperábamos pero no llegaron, estimado por saltos de seq
    dup = 0      # duplicados exactos del paquete anterior esperado-1
    ooo = 0      # fuera de orden / viejo (llegó tarde, pero no es el duplicado inmediato)

    # --- Tiempos para reportes y jitter ---
    last_report = time.monotonic()  # monotonic: reloj que solo avanza, no lo afectan cambios de hora
    last_arrival = None             # momento de llegada del paquete válido anterior
    jitters = []                    # diferencias absolutas de inter-arrival vs periodo esperado

    # Periodo esperado entre paquetes, en ms. 10 ms = 100 paquetes/segundo.
    # Se usa solo para una métrica simple de jitter en Fase 1.
    expected_period_ms = 10.0

    try:
        # Loop infinito: el servidor corre hasta que el usuario lo detenga.
        while True:
            # recvfrom espera un datagrama UDP. Devuelve (bytes, (ip, puerto)).
            # MAX_PACKET_SIZE limita cuánto leemos; si llega algo más grande, el
            # resto se descarta a nivel socket (UDP es datagrama, no stream).
            try:
                data, addr = sock.recvfrom(MAX_PACKET_SIZE)
            except socket.timeout:
                # No llegó nada en este segundo. No es error; dejamos data=None
                # para saltar el procesamiento y llegar al reporte periódico.
                data = None
                addr = None
            except OSError as e:
                # Errores de socket (por ejemplo cierre inesperado). Los reportamos
                # y seguimos; en Fase 1 preferimos robustez a terminar abruptamente.
                print(f"error de socket: {e}")
                data = None
                addr = None

            now = time.monotonic()

            if data is not None:
                # Intentamos decodificar. decode() valida magic, versión, tamaño, etc.
                # Si algo está mal, lanza ProtocolError y lo contamos como "bad".
                try:
                    pkt = decode(data)
                except ProtocolError as e:
                    bad += 1
                    # Mostramos el remitente para diagnosticar quién manda basura.
                    print(f"paquete inválido desde {addr}: {e}")
                else:
                    rx += 1

                    # Lógica de secuencia. seq es uint32 y puede dar wraparound.
                    if expected_seq is None:
                        # Primer paquete válido: inicializamos expectativa.
                        expected_seq = (pkt.seq + 1) & 0xFFFFFFFF
                    else:
                        # diff > 0: llegó un seq más adelante de lo esperado => faltaron paquetes.
                        # diff == 0: justo el esperado.
                        # diff < 0: llegó viejo o duplicado.
                        diff = seq_diff(pkt.seq, expected_seq)
                        if diff == 0:
                            expected_seq = (pkt.seq + 1) & 0xFFFFFFFF
                        elif diff > 0:
                            # Contamos los paquetes saltados como perdidos.
                            # Ej: esperaba 10, llegó 13 => perdidos 10,11,12 = 3 paquetes.
                            lost += diff
                            expected_seq = (pkt.seq + 1) & 0xFFFFFFFF
                        else:
                            # diff negativo: el paquete está "atrás" de lo esperado.
                            # -1 suele ser duplicado del último aceptado; otros negativos
                            # son reordenamientos tardíos. En Fase 1 solo los contamos.
                            if diff == -1:
                                dup += 1
                            else:
                                ooo += 1

                    # Jitter simple: variación del tiempo entre llegadas.
                    # Comparamos el inter-arrival real con el periodo esperado (10 ms).
                    # No es jitter RFC3550 completo, pero sirve como indicador rápido.
                    if last_arrival is not None:
                        inter_arrival_ms = (now - last_arrival) * 1000.0
                        jitters.append(abs(inter_arrival_ms - expected_period_ms))
                    last_arrival = now

            # Reporte cada ~1 segundo. Usamos monotonic para que no se vea afectado
            # por cambios del reloj del sistema.
            if now - last_report >= 1.0:
                jitter_ms = (sum(jitters) / len(jitters)) if jitters else 0.0
                total = rx + lost
                loss_pct = (lost / total * 100.0) if total else 0.0
                print(
                    f"rx={rx} loss={lost}({loss_pct:.2f}%) "
                    f"dup={dup} ooo={ooo} bad={bad} jitter~{jitter_ms:.2f}ms"
                )
                # Reseteamos contadores del intervalo para que el próximo reporte
                # muestre el estado reciente, no acumulado desde el inicio.
                rx = bad = lost = dup = ooo = 0
                jitters.clear()
                last_report = now

    except KeyboardInterrupt:
        # Ctrl+C genera KeyboardInterrupt. Lo atrapamos para salir prolijo.
        print("\nServidor detenido por el usuario")
    finally:
        # finally se ejecuta siempre: cierre normal, Ctrl+C o excepción.
        # Cerrar el socket libera el puerto inmediatamente.
        sock.close()


# Este guard hace que main() solo corra cuando ejecutás este archivo como módulo:
#   python -m server.main
# Si alguien lo importa (from server.main import main), no se ejecuta solo.
if __name__ == "__main__":
    main()
