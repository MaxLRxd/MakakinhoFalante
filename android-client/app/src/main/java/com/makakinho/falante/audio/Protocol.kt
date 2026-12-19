package com.makakinho.falante.audio

import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * Protocolo UDP binario, espejo de server/protocol.py (versión 2).
 *
 * Cabecera little-endian:
 *   magic        2 bytes  "MF"
 *   version      1 byte
 *   flags        1 byte   MUTE|SILENCE|TOKEN|OPUS
 *   seq          4 bytes  uint32
 *   timestamp_ms 8 bytes  uint64
 *   [token]      4 bytes  uint32 opcional si FLAG_TOKEN
 *   payload      N bytes  PCM16 mono de 960 bytes, vacío en mute/silencio,
 *                         o frame Opus de tamaño variable si FLAG_OPUS.
 */
object Protocol {
    // Bytes fijos de identificación. Si no coinciden, el server descarta el paquete.
    val MAGIC: ByteArray = byteArrayOf('M'.code.toByte(), 'F'.code.toByte())

    // Versión del formato. Debe coincidir con server/config.py.
    const val VERSION: Int = 2

    // Tamaño fijo de cabecera sin token: 2 + 1 + 1 + 4 + 8 = 16 bytes.
    const val HEADER_SIZE: Int = 16
    const val TOKEN_BYTES: Int = 4

    const val FLAG_MUTE: Int = 0x01
    const val FLAG_SILENCE: Int = 0x02
    const val FLAG_TOKEN: Int = 0x04
    const val FLAG_OPUS: Int = 0x08

    // Payload esperado para un frame de 10 ms, 48 kHz, mono, PCM16.
    const val PAYLOAD_BYTES: Int = AudioConfig.PAYLOAD_BYTES

    /**
     * Serializa un frame a bytes listos para DatagramPacket.
     *
     * @param seq número de secuencia. Se envía como uint32 (wraparound natural al serializar con Int).
     * @param timestampMs marca de tiempo del emisor en ms.
     * @param payload PCM16 little-endian (960 bytes), vacío si FLAG_MUTE/FLAG_SILENCE, o frame Opus.
     * @param flags flags de protocolo (FLAG_MUTE, FLAG_SILENCE, FLAG_OPUS).
     * @param token token compartido opcional; si se pasa se agrega y activa FLAG_TOKEN.
     */
    fun encode(
        seq: Int,
        timestampMs: Long,
        payload: ByteArray,
        flags: Int = 0,
        token: Int? = null,
    ): ByteArray {
        var finalFlags = flags and 0xFF
        if (token != null) {
            finalFlags = finalFlags or FLAG_TOKEN
        } else {
            finalFlags = finalFlags and FLAG_TOKEN.inv()
        }

        val isOpus = (finalFlags and FLAG_OPUS) != 0
        val allowsEmpty = (finalFlags and (FLAG_MUTE or FLAG_SILENCE)) != 0

        if (!isOpus && payload.size % 2 != 0) {
            throw IllegalArgumentException("payload PCM16 debe tener longitud par")
        }
        if (isOpus) {
            require(payload.isNotEmpty()) { "payload Opus no puede estar vacío" }
        } else if (payload.isEmpty()) {
            require(allowsEmpty) { "payload vacío solo permitido con FLAG_MUTE o FLAG_SILENCE" }
        } else {
            require(payload.size == PAYLOAD_BYTES) {
                "payload debe tener $PAYLOAD_BYTES bytes, recibido ${payload.size}"
            }
        }

        val totalSize = HEADER_SIZE + (if (token != null) TOKEN_BYTES else 0) + payload.size
        // ByteBuffer con orden little-endian para que coincida con struct "<2sBBIQ" en Python.
        val buffer = ByteBuffer.allocate(totalSize).order(ByteOrder.LITTLE_ENDIAN)
        buffer.put(MAGIC)                     // 2 bytes
        buffer.put(VERSION.toByte())          // 1 byte
        buffer.put(finalFlags.toByte())       // 1 byte
        buffer.putInt(seq)                    // 4 bytes uint32
        buffer.putLong(timestampMs)           // 8 bytes uint64
        if (token != null) {
            buffer.putInt(token)              // 4 bytes uint32 (patrón de bits)
        }
        buffer.put(payload)                   // N bytes
        return buffer.array()
    }
}
