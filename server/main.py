"""Servidor UDP de MakakinhoFalante.

Fase 1: recepción, validación y estadísticas de paquetes UDP.
Fase 2: además reproduce el audio recibido usando un jitter buffer y un
OutputStream de sounddevice.

Flujo en Fase 2:
    UDP recvfrom -> decode -> jitter_buffer.push(payload)
    sounddevice callback -> jitter_buffer.pop() -> outdata (estéreo)

La red produce; el audio consume. El buffer los desacopla para absorber jitter.
"""

import argparse
import json
import socket
import threading
import time

from .config import (
    ADAPTIVE_JITTER,
    BLOCK_FRAMES,
    DISCOVERY_INTERVAL_MS,
    DISCOVERY_MAGIC,
    DISCOVERY_PORT,
    FLAG_MUTE,
    FLAG_SILENCE,
    JITTER_ADAPT_STEP_MS,
    JITTER_BUFFER_MAX_MS,
    JITTER_BUFFER_MIN_MS,
    JITTER_BUFFER_MS,
    MAX_PACKET_SIZE,
    OUTPUT_CHANNELS,
    OUTPUT_DEVICE_NAME,
    PAYLOAD_BYTES,
    PREFERRED_HOST_APIS,
    RECONNECT_TIMEOUT_MS,
    SAMPLE_RATE,
    SAMPLES_PER_FRAME,
    SHARED_TOKEN,
    UDP_IP,
    UDP_PORT,
)
from .firewall import ensure_firewall_rule
from .devices import format_device, list_output_devices, resolve_output_device
from .jitter_buffer import JitterBuffer
from .player import AudioPlayer
from .protocol import ProtocolError, decode, seq_diff


def build_parser() -> argparse.ArgumentParser:
    """Crea el parser de argumentos CLI.

    Separamos esto en una función para mantener main() legible y para poder
    testear el parseo si hiciera falta.
    """
    parser = argparse.ArgumentParser(description="Servidor UDP MakakinhoFalante")
    parser.add_argument("--host", default=UDP_IP, help="IP de escucha; 0.0.0.0 = todas las interfaces")
    parser.add_argument("--port", type=int, default=UDP_PORT, help="Puerto UDP de escucha")
    parser.add_argument(
        "--device",
        default=None,
        help=(
            "Dispositivo de salida: índice, nombre, o 'default'. "
            "Si se omite, busca CABLE Input por nombre (WASAPI->MME)."
        ),
    )
    parser.add_argument("--list-devices", action="store_true", help="Lista dispositivos de salida y sale")
    parser.add_argument("--no-audio", action="store_true", help="Solo recibe/valida UDP, sin reproducir")
    parser.add_argument("--sample-rate", type=int, default=SAMPLE_RATE, help="Sample rate de salida")
    parser.add_argument("--no-firewall-check", action="store_true", help="No verificar/crear regla de firewall")
    parser.add_argument("--firewall-check-only", action="store_true", help="Solo verificar firewall y salir")
    parser.add_argument("--token", type=int, default=SHARED_TOKEN, help="Token compartido opcional (0=deshabilitado)")
    parser.add_argument("--no-discovery", action="store_true", help="No anunciar servidor por UDP broadcast")
    parser.add_argument("--no-adaptive-jitter", action="store_true", help="Deshabilita jitter buffer adaptativo")
    return parser


def main() -> None:
    """Punto de entrada del servidor."""
    args = build_parser().parse_args()

    # --list-devices es un modo de ayuda/diagnóstico: imprime dispositivos y termina.
    # Es útil para confirmar que VB-Cable está visible y qué host API tiene.
    if args.list_devices:
        for dev in list_output_devices():
            print(format_device(dev))
        return

    # --- Firewall (UX) ---
    # Verificamos/solicitamos regla UDP entrante antes de abrir el socket, para que
    # el primer paquete del celular no se pierda por bloqueo de Windows Firewall.
    if not args.no_firewall_check:
        fw = ensure_firewall_rule(args.port, auto_request=not args.firewall_check_only)
        print(fw.message)
        if not fw.ok:
            print(f"Comando manual (PowerShell como Administrador):\n  {fw.manual_command}")
        if args.firewall_check_only:
            return

    # --- Configuraci?n del buffer ---
    frame_ms = SAMPLES_PER_FRAME * 1000 / args.sample_rate
    prebuffer_frames = max(1, int(JITTER_BUFFER_MS / frame_ms))
    min_prebuffer_frames = max(1, int(JITTER_BUFFER_MIN_MS / frame_ms))
    max_frames = max(prebuffer_frames, int(JITTER_BUFFER_MAX_MS / frame_ms))
    adapt_step = max(1, int(JITTER_ADAPT_STEP_MS / frame_ms))
    buffer = JitterBuffer(
        frame_bytes=PAYLOAD_BYTES,
        prebuffer_frames=prebuffer_frames,
        max_frames=max_frames,
        min_prebuffer_frames=min_prebuffer_frames,
        adapt_step_frames=adapt_step,
    )
    silence = bytes(PAYLOAD_BYTES)

    # --- Descubrimiento UDP ---
    stop_discovery = threading.Event()

    def discovery_loop() -> None:
        sock_d = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock_d.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        payload = json.dumps({
            "magic": "MFDS",
            "name": socket.gethostname(),
            "port": args.port,
            "sample_rate": args.sample_rate,
            "protocol": 2,
        }).encode("utf-8")
        msg = DISCOVERY_MAGIC + payload
        while not stop_discovery.is_set():
            try:
                sock_d.sendto(msg, ("<broadcast>", DISCOVERY_PORT))
            except Exception:
                pass
            stop_discovery.wait(DISCOVERY_INTERVAL_MS / 1000.0)
        sock_d.close()

    if not args.no_discovery:
        threading.Thread(target=discovery_loop, name="discovery", daemon=True).start()
    # --- Selección y apertura de audio ---
    player = None
    if not args.no_audio:
        # Resolvemos el dispositivo según lo pedido por CLI. Si no se pidió nada,
        # buscamos CABLE Input por nombre con preferencia WASAPI->MME.
        device = resolve_output_device(
            requested=args.device,
            name=OUTPUT_DEVICE_NAME,
            preferred_hostapis=PREFERRED_HOST_APIS,
        )
        # Si el usuario no pidió default explícito y no encontramos CABLE Input,
        # caemos al default del sistema pero avisamos: es mejor que el silencio total.
        if device is None and args.device is None:
            print("Aviso: no se encontró CABLE Input; usando salida default del sistema")
        print(f"Salida de audio: {format_device(device)}")

        # El dispositivo pasado a sounddevice puede ser el índice o None para default.
        sd_device = device.index if device is not None else None
        player = AudioPlayer(
            buffer=buffer,
            device=sd_device,
            sample_rate=args.sample_rate,
            channels=OUTPUT_CHANNELS,
            block_frames=SAMPLES_PER_FRAME * BLOCK_FRAMES,
        )
        player.start()
        print(
            f"Audio iniciado: {args.sample_rate} Hz, {OUTPUT_CHANNELS}ch, "
            f"block={SAMPLES_PER_FRAME * BLOCK_FRAMES} frames, "
            f"prebuffer={prebuffer_frames} frames, max={max_frames} frames"
        )

    # --- Socket UDP ---
    # AF_INET = IPv4. SOCK_DGRAM = UDP (datagramas, sin conexión).
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    # bind asocia el socket a IP:puerto local para recibir datagramas.
    sock.bind((args.host, args.port))
    # Timeout para que el loop despierte periódicamente y pueda reportar stats
    # aunque no lleguen paquetes.
    sock.settimeout(1.0)

    print(f"Escuchando UDP en {args.host}:{args.port}")

    # --- Estado de secuencia / estad?sticas ---
    expected_seq = None
    rx = bad = lost = dup = ooo = unauth = 0
    last_report = time.monotonic()
    last_arrival = None
    last_packet_at = None
    connected = False
    jitters: list[float] = []
    drift_samples = 0
    expected_period_ms = 1000.0 * SAMPLES_PER_FRAME / args.sample_rate
    adaptive_jitter = ADAPTIVE_JITTER and not args.no_adaptive_jitter

    try:
        while True:
            try:
                data, addr = sock.recvfrom(MAX_PACKET_SIZE)
            except socket.timeout:
                data = None
                addr = None
            except OSError as e:
                print(f"error de socket: {e}")
                data = None
                addr = None

            now = time.monotonic()

            if data is not None:
                try:
                    pkt = decode(data)
                except ProtocolError as e:
                    bad += 1
                    print(f"paquete inválido desde {addr}: {e}")
                else:
                    if args.token and pkt.token != (args.token & 0xFFFFFFFF):
                        unauth += 1
                        continue

                    if not connected:
                        connected = True
                        print(f"Fuente conectada: {addr}")
                    last_packet_at = now
                    rx += 1

                    if expected_seq is None:
                        expected_seq = (pkt.seq + 1) & 0xFFFFFFFF
                    else:
                        diff = seq_diff(pkt.seq, expected_seq)
                        if diff == 0:
                            expected_seq = (pkt.seq + 1) & 0xFFFFFFFF
                        elif diff > 0:
                            lost += diff
                            if player is not None:
                                missing = min(diff, 10)
                                drift_samples += missing
                                for _ in range(missing):
                                    buffer.push(silence)
                            expected_seq = (pkt.seq + 1) & 0xFFFFFFFF
                        else:
                            if diff == -1:
                                dup += 1
                            else:
                                ooo += 1

                    if last_arrival is not None:
                        inter_arrival_ms = (now - last_arrival) * 1000.0
                        jitters.append(abs(inter_arrival_ms - expected_period_ms))
                    last_arrival = now

                    if player is not None:
                        payload = silence if (pkt.flags & (FLAG_MUTE | FLAG_SILENCE)) else pkt.payload
                        buffer.push(payload)

            # Detecci?n de desconexi?n / reconexi?n
            if connected and last_packet_at is not None and (now - last_packet_at) * 1000 > RECONNECT_TIMEOUT_MS:
                connected = False
                expected_seq = None
                last_arrival = None
                buffer.reset()
                print(f"Fuente desconectada: sin paquetes por {RECONNECT_TIMEOUT_MS} ms; esperando reconexi?n")

            # Reporte peri?dico.
            if now - last_report >= 1.0:
                jitter_ms = (sum(jitters) / len(jitters)) if jitters else 0.0
                total = rx + lost
                loss_pct = (lost / total * 100.0) if total else 0.0
                if adaptive_jitter and jitters:
                    buffer.adapt(jitter_ms)
                buf = buffer.stats()
                print(
                    f"rx={rx} loss={lost}({loss_pct:.2f}%) dup={dup} ooo={ooo} bad={bad} unauth={unauth} "
                    f"jitter~{jitter_ms:.2f}ms buf={buf.queued_frames} tgt={buffer.target_prebuffer_frames} "
                    f"pre={int(buf.prebuffering)} und={buf.underruns} ovr={buf.overruns} drift={drift_samples} "
                    f"{'up' if connected else 'wait'}"
                )
                rx = bad = lost = dup = ooo = unauth = 0
                drift_samples = 0
                jitters.clear()
                last_report = now

    except KeyboardInterrupt:
        print("\nServidor detenido por el usuario")
    finally:
        # Cerramos primero el socket (deja de recibir) y luego el audio.
        # El orden importa poco en la práctica, pero es prolijo: no entran más
        # paquetes mientras apagamos la salida.
        sock.close()
        if player is not None:
            player.stop()


if __name__ == "__main__":
    main()
