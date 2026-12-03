package com.makakinho.falante.audio

import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * Protocolo UDP binario, espejo de server/protocol.py.
 *
 * Cabecera little-endian:
 *   magic        2 bytes  "MF"
 *   version      1 byte
 *   flags        1 byte
 *   seq          4 bytes  uint32
 *   timestamp_ms 8 bytes  uint64
 *   payload      N bytes  PCM16 mono
 */
object Protocol {
    // Bytes fijos de identificación. Si no coinciden, el server descarta el paquete.
    val MAGIC: ByteArray = byteArrayOf('M'.code.toByte(), 'F'.code.toByte())

    // Versión del formato. Debe coincidir con server/config.py.
    const val VERSION: Int = 1

    // Tamaño fijo de cabecera: 2 + 1 + 1 + 4 + 8 = 16 bytes.
    const val HEADER_SIZE: Int = 16

    // Payload esperado para un frame de 10 ms, 48 kHz, mono, PCM16.
    const val PAYLOAD_BYTES: Int = AudioConfig.PAYLOAD_BYTES

    /**
     * Serializa un frame a bytes listos para DatagramPacket.
     *
     * @param seq número de secuencia. Se envía como uint32 (wraparound natural al serializar con Int).
     * @param timestampMs marca de tiempo del emisor en ms.
     * @param payload PCM16 little-endian, longitud esperada 960 bytes.
     * @param flags reservado para uso futuro.
     */
    fun encode(seq: Int, timestampMs: Long, payload: ByteArray, flags: Int = 0): ByteArray {
        require(payload.size == PAYLOAD_BYTES) {
            "payload debe tener $PAYLOAD_BYTES bytes, recibido ${payload.size}"
        }
        require(payload.size % 2 == 0) { "payload PCM16 debe tener longitud par" }

        // ByteBuffer con orden little-endian para que coincida con struct "<2sBBIQ" en Python.
        val buffer = ByteBuffer.allocate(HEADER_SIZE + payload.size).order(ByteOrder.LITTLE_ENDIAN)
        buffer.put(MAGIC)                     // 2 bytes
        buffer.put(VERSION.toByte())          // 1 byte
        buffer.put(flags.toByte())            // 1 byte
        buffer.putInt(seq)                    // 4 bytes: Int de Kotlin es signed 32-bit, el patrón de bits es el uint32 esperado
        buffer.putLong(timestampMs)           // 8 bytes
        buffer.put(payload)                   // N bytes
        return buffer.array()
    }
}
