"""Constantes compartidas del servidor.

Centralizar estos valores evita "números mágicos" repartidos por el código.
Si mañana cambia el puerto, el tamaño de frame o la versión del protocolo,
se modifica acá y el resto del servidor usa el mismo valor.
"""

import struct

# ---------------------------------------------------------------------------
# Protocolo
# ---------------------------------------------------------------------------

# MAGIC son 2 bytes fijos al inicio de cada paquete UDP.
# Sirven para descartar rápido basura que llegue al puerto (otro programa,
# paquete corrupto, escaneo, etc.). b"MF" = "MakakinhoFalante".
MAGIC = b"MF"

# VERSION identifica la versión del formato de cabecera.
# v2 agrega soporte opcional de token y flags (mute/silence/discovery compat).
VERSION = 2

# HEADER_FMT es el formato de struct para la cabecera:
#   <  = little-endian
#   2s = 2 bytes: magic
#   B  = 1 byte: version
#   B  = 1 byte: flags
#   I  = 4 bytes: seq uint32
#   Q  = 8 bytes: timestamp_ms uint64
# Total: 16 bytes.
HEADER_FMT = "<2sBBIQ"
HEADER_SIZE = struct.calcsize(HEADER_FMT)

# Flags de protocolo
FLAG_MUTE = 0x01      # payload debe tratarse como silencio
FLAG_SILENCE = 0x02   # VAD detectó silencio; payload puede ser vacío o silencio
FLAG_TOKEN = 0x04     # paquete incluye token uint32 antes del payload de audio
FLAG_OPUS = 0x08      # payload es un frame Opus (tamaño variable, no PCM16)

TOKEN_BYTES = 4       # uint32 shared token cuando FLAG_TOKEN está activo

# Tamaño máximo razonable de un frame Opus mono (un frame de 60 ms cabe holgado).
MAX_OPUS_PAYLOAD = 1276

# ---------------------------------------------------------------------------
# Audio
# ---------------------------------------------------------------------------

# Frecuencia de muestreo: 48000 muestras por segundo.
# VB-Cable y la mayoría de dispositivos modernos trabajan bien a 48 kHz.
SAMPLE_RATE = 48000

# Canales en el transporte/captura. Mono basta para voz y ahorra ancho de banda.
CHANNELS = 1

# Canales de salida al dispositivo de audio. VB-Cable es estéreo; duplicamos
# el mono a L/R al reproducir para que se escuche en ambos canales.
OUTPUT_CHANNELS = 2

# ---------------------------------------------------------------------------
# Dispositivo de salida (Fase 2)
# ---------------------------------------------------------------------------

# Nombre buscado en la lista de dispositivos de sounddevice. No usamos índice
# porque cambia entre reinicios/host APIs. La comparación es case-insensitive
# y por subcadena, por eso "CABLE Input" matchea el nombre largo de VB-Cable.
OUTPUT_DEVICE_NAME = "CABLE Input"

# Orden de preferencia de host APIs. WASAPI suele dar menor latencia en Windows;
# MME queda como fallback porque está casi siempre disponible.
PREFERRED_HOST_APIS = ("Windows WASAPI", "MME")

# ---------------------------------------------------------------------------
# Jitter buffer / reproducción (Fase 2+5)
# ---------------------------------------------------------------------------

# Objetivo base de jitter buffer. En modo adaptativo se ajusta dinámicamente.
JITTER_BUFFER_MS = 120
JITTER_BUFFER_MIN_MS = 60
JITTER_BUFFER_MAX_MS = 400
ADAPTIVE_JITTER = True
JITTER_ADAPT_WINDOW = 100  # frames para estimar varianza
JITTER_ADAPT_STEP_MS = 20
# Umbrales (ms) para subir/bajar el prebuffer objetivo según el jitter EWMA.
JITTER_HIGH_MS = 15.0
JITTER_LOW_MS = 5.0

# Compensación de drift de reloj (drop/insert de frames):
# si el nivel del buffer permanece por encima/delante del watermark durante
# N pop()s consecutivos, se descarta/duplica un frame.
DRIFT_HIGH_TICKS = 20
DRIFT_LOW_TICKS = 5

# Si no llegan paquetes por este tiempo, se considera desconectado.
RECONNECT_TIMEOUT_MS = 1500

# En caso de huecos de secuencia: máximo de frames de silencio que rellenamos
# por pérdida. Huecos más grandes que RESYNC_GAP_FRAMES se tratan como
# resincronización (la fuente reinició la secuencia o hubo un corte largo).
MAX_LOSS_PAD_FRAMES = 10
RESYNC_GAP_FRAMES = 50

# Cantidad de frames por bloque de audio que pide el callback de sounddevice.
# 1 frame = 10 ms; coincide con el tamaño de paquete que recibimos por UDP.
BLOCK_FRAMES = 1

# Bytes por muestra. PCM 16-bit signed = 2 bytes por muestra.
BYTES_PER_SAMPLE = 2

# Duración de cada frame de audio en milisegundos.
# 10 ms es un compromiso común: baja latencia y payload chico (cabe en un UDP).
FRAME_MS = 10

# Cantidad de muestras por frame: 48000 * 10 / 1000 = 480 muestras.
# La división entera // garantiza un entero exacto.
SAMPLES_PER_FRAME = SAMPLE_RATE * FRAME_MS // 1000

# Tamaño del payload de audio en bytes: 480 muestras * 1 canal * 2 bytes = 960.
PAYLOAD_BYTES = SAMPLES_PER_FRAME * CHANNELS * BYTES_PER_SAMPLE

# ---------------------------------------------------------------------------
# Red
# ---------------------------------------------------------------------------

# IP de escucha. "0.0.0.0" significa "todas las interfaces" de la PC.
# Permite recibir paquetes por RNDIS, Wi-Fi o localhost sin cambiar código.
UDP_IP = "0.0.0.0"

# Puerto UDP de escucha. Debe coincidir con el que configura el cliente Android
# y con la regla de firewall de Windows.
UDP_PORT = 5005

# Nombre base de la regla de firewall creada por la app. Se le agrega el puerto.
FIREWALL_RULE_PREFIX = "MakakinhoFalante UDP"

# Descubrimiento automático: el servidor anuncia su presencia por UDP broadcast.
DISCOVERY_PORT = 5006
DISCOVERY_INTERVAL_MS = 1000
DISCOVERY_MAGIC = b"MFDS"

# Token compartido opcional (0 = deshabilitado). Si se configura, el cliente debe enviarlo.
SHARED_TOKEN = 0

# Códec de audio. "pcm" es el modo por defecto (sin dependencias).
# "opus" requiere opuslib + libopus y habilita además decodificar paquetes FLAG_OPUS.
DEFAULT_CODEC = "pcm"
CODEC_PCM = "pcm"
CODEC_OPUS = "opus"

# Tamaño máximo que aceptamos en recvfrom. Incluye cabecera + payload esperado
# + token opcional + margen.
MAX_PACKET_SIZE = HEADER_SIZE + TOKEN_BYTES + PAYLOAD_BYTES + 512
