"""Servidor UDP de MakakinhoFalante.

Flujo:
    UDP recvfrom -> decode -> SessionTracker -> jitter_buffer.push(payload)
    sounddevice callback -> jitter_buffer.pop() -> outdata (estéreo)

Fase 1: recepción, validación y estadísticas de paquetes UDP.
Fase 2: reproducción con jitter buffer y OutputStream de sounddevice.
Fase 5: jitter adaptativo, drift, reconexión, lotes perdidos/tardíos y token.
Fase 6: Opus opcional, anuncio broadcast para autodescubrimiento y flags de
mute/silencio (VAD) enviados por el cliente Android.
"""

import argparse
import socket
import threading
import time

from .config import (
    ADAPTIVE_JITTER,
    BLOCK_FRAMES,
    CODEC_OPUS,
    CODEC_PCM,
    DEFAULT_CODEC,
    DISCOVERY_INTERVAL_MS,
    DISCOVERY_PORT,
    DRIFT_HIGH_TICKS,
    DRIFT_LOW_TICKS,
    FLAG_MUTE,
    FLAG_OPUS,
    FLAG_SILENCE,
    JITTER_ADAPT_STEP_MS,
    JITTER_BUFFER_MAX_MS,
    JITTER_BUFFER_MIN_MS,
    JITTER_BUFFER_MS,
    MAX_LOSS_PAD_FRAMES,
    MAX_PACKET_SIZE,
    OUTPUT_CHANNELS,
    OUTPUT_DEVICE_NAME,
    PAYLOAD_BYTES,
    PREFERRED_HOST_APIS,
    RECONNECT_TIMEOUT_MS,
    RESYNC_GAP_FRAMES,
    SAMPLE_RATE,
    SAMPLES_PER_FRAME,
    SHARED_TOKEN,
    UDP_IP,
    UDP_PORT,
)
from .devices import format_device, list_output_devices, resolve_output_device
from .discovery import build_announcement
from .firewall import ensure_firewall_rule
from .jitter_buffer import JitterBuffer
from .opus_codec import OpusDecoder, OpusUnavailableError, create_decoder_if_available
from .player import AudioPlayer
from .protocol import ProtocolError, decode
from .session import SessionTracker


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
    parser.add_argument(
        "--codec",
        choices=(CODEC_PCM, CODEC_OPUS),
        default=DEFAULT_CODEC,
        help="Códec esperado/anunciado. opus requiere opuslib+libopus; en pcm se acepta PCM crudo.",
    )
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

    # --- Códec Opus opcional ---
    opus_decoder: OpusDecoder | None = None
    if args.codec == CODEC_OPUS:
        try:
            opus_decoder = OpusDecoder()
        except OpusUnavailableError as exc:
            print(f"Error: {exc}")
            raise SystemExit(1)
    else:
        # En modo PCM aceptamos también paquetes Opus si el equipo tiene Opus.
        opus_decoder = create_decoder_if_available()

    # --- Configuración del buffer ---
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
        drift_high_ticks=DRIFT_HIGH_TICKS,
        drift_low_ticks=DRIFT_LOW_TICKS,
    )
    silence = bytes(PAYLOAD_BYTES)

    # --- Descubrimiento UDP ---
    stop_discovery = threading.Event()

    def discovery_loop() -> None:
        sock_d = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock_d.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        msg = build_announcement(
            name=socket.gethostname(),
            port=args.port,
            sample_rate=args.sample_rate,
            codec=args.codec,
            requires_token=bool(args.token),
        )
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
            f"prebuffer={prebuffer_frames} frames, max={max_frames} frames, "
            f"codec={args.codec}"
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

    # --- Estado de sesión / estadísticas ---
    session = SessionTracker(
        timeout_ms=RECONNECT_TIMEOUT_MS,
        token=args.token,
        max_pad_frames=MAX_LOSS_PAD_FRAMES,
        resync_gap_frames=RESYNC_GAP_FRAMES,
    )
    adaptive_jitter = ADAPTIVE_JITTER and not args.no_adaptive_jitter
    last_report = time.monotonic()
    last_underruns = 0
    opus_warned = False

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
                time.sleep(0.05)

            now = time.monotonic()

            if data is not None and addr is not None:
                try:
                    pkt = decode(data)
                except ProtocolError as e:
                    session.mark_bad()
                    print(f"paquete inválido desde {addr}: {e}")
                else:
                    outcome = session.on_packet(pkt, addr, now)
                    if outcome.accepted:
                        if outcome.just_connected:
                            print(f"Fuente conectada: {addr}")
                        if player is not None:
                            if outcome.reset_buffer:
                                buffer.reset()
                                last_underruns = 0
                            for _ in range(outcome.pad_frames):
                                buffer.push(silence)

                            decoded: bytes | None
                            if pkt.flags & FLAG_OPUS:
                                if opus_decoder is None:
                                    session.mark_bad()
                                    if not opus_warned:
                                        print("Paquete Opus recibido pero Opus no está disponible; se descarta")
                                        opus_warned = True
                                    decoded = None
                                else:
                                    try:
                                        decoded = opus_decoder.decode(pkt.payload)
                                    except Exception as exc:
                                        session.mark_bad()
                                        print(f"frame Opus inválido: {exc}")
                                        decoded = None
                            elif pkt.flags & (FLAG_MUTE | FLAG_SILENCE):
                                decoded = silence
                            else:
                                decoded = pkt.payload

                            if decoded is not None:
                                buffer.push(decoded)

            # Detección de desconexión / reconexión
            if session.check_timeout(now):
                buffer.reset()
                last_underruns = 0
                print(
                    f"Fuente desconectada: sin paquetes por {RECONNECT_TIMEOUT_MS} ms; "
                    "esperando reconexión"
                )

            # Reporte periódico.
            if now - last_report >= 1.0:
                stats = session.snapshot(reset=True)
                buf = buffer.stats()
                underruns_recent = max(0, buf.underruns - last_underruns)
                last_underruns = buf.underruns
                if adaptive_jitter:
                    buffer.adapt(stats.jitter_ms, underruns_recent)
                buf = buffer.stats()
                total = stats.rx + stats.lost
                loss_pct = (stats.lost / total * 100.0) if total else 0.0
                print(
                    f"rx={stats.rx} loss={stats.lost}({loss_pct:.2f}%) dup={stats.dup} "
                    f"ooo={stats.ooo} bad={stats.bad} unauth={stats.unauth} resync={stats.resync} "
                    f"jitter~{stats.jitter_ms:.2f}ms buf={buf.queued_frames} "
                    f"tgt={buffer.target_prebuffer_frames} pre={int(buf.prebuffering)} "
                    f"und={buf.underruns} ovr={buf.overruns} "
                    f"drift_drop={buf.drift_dropped} drift_ins={buf.drift_inserted} "
                    f"{'up' if stats.connected else 'wait'}"
                )
                last_report = now

    except KeyboardInterrupt:
        print("\nServidor detenido por el usuario")
    finally:
        stop_discovery.set()
        # Cerramos primero el socket (deja de recibir) y luego el audio.
        sock.close()
        if player is not None:
            player.stop()


if __name__ == "__main__":
    main()
