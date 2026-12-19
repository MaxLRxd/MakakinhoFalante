package com.makakinho.falante.audio

/**
 * Constantes de audio/transporte compartidas por la app.
 *
 * Deben coincidir con server/config.py para que el frame encaje en el protocolo
 * y el jitter buffer del servidor tenga el tamaño esperado.
 */
object AudioConfig {
    // Frecuencia de muestreo en Hz. 48 kHz es compatible con VB-Cable.
    const val SAMPLE_RATE = 48000

    // Mono: suficiente para voz y menor ancho de banda.
    const val CHANNELS = 1

    // PCM 16-bit signed: 2 bytes por muestra.
    const val BYTES_PER_SAMPLE = 2

    // Duración de cada frame en milisegundos.
    const val FRAME_MS = 10

    // 48000 * 10 / 1000 = 480 muestras por frame.
    const val SAMPLES_PER_FRAME = SAMPLE_RATE * FRAME_MS / 1000

    // 480 muestras * 1 canal * 2 bytes = 960 bytes de payload por paquete.
    const val PAYLOAD_BYTES = SAMPLES_PER_FRAME * CHANNELS * BYTES_PER_SAMPLE

    // Puerto UDP por defecto del servidor en la PC.
    const val DEFAULT_PORT = 5005

    // Placeholder visible en la UI; el usuario debe poner la IP RNDIS real.
    const val DEFAULT_HOST = "10.77.240.218"

    // VAD simple por RMS: por debajo de este RMS (PCM16, 0..32768) se considera silencio.
    const val VAD_RMS_THRESHOLD = 350.0

    // Hangover: frames consecutivos de silencio antes de dejar de enviar audio.
    const val VAD_HANGOVER_FRAMES = 15

    // Bitrate Opus sugerido para voz (bps).
    const val OPUS_BITRATE = 24000
}
