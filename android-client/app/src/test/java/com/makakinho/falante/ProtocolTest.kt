package com.makakinho.falante

import com.makakinho.falante.audio.AudioConfig
import com.makakinho.falante.audio.AudioMath
import com.makakinho.falante.audio.Protocol
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.nio.ByteBuffer
import java.nio.ByteOrder

class ProtocolTest {

    @Test
    fun pcmHeaderMatchesServerLayout() {
        val payload = ByteArray(AudioConfig.PAYLOAD_BYTES)
        val raw = Protocol.encode(seq = 42, timestampMs = 123456789L, payload = payload)
        assertEquals(Protocol.HEADER_SIZE + AudioConfig.PAYLOAD_BYTES, raw.size)

        val buf = ByteBuffer.wrap(raw).order(ByteOrder.LITTLE_ENDIAN)
        assertEquals('M'.code.toByte(), buf.get())
        assertEquals('F'.code.toByte(), buf.get())
        assertEquals(2, buf.get().toInt())
        assertEquals(0, buf.get().toInt())
        assertEquals(42, buf.int)
        assertEquals(123456789L, buf.long)
    }

    @Test
    fun tokenAndFlagsAreEncoded() {
        val raw = Protocol.encode(
            seq = 1,
            timestampMs = 2L,
            payload = ByteArray(AudioConfig.PAYLOAD_BYTES),
            flags = Protocol.FLAG_MUTE,
            token = 0x1A2B3C4D,
        )
        assertEquals(Protocol.HEADER_SIZE + Protocol.TOKEN_BYTES + AudioConfig.PAYLOAD_BYTES, raw.size)
        val buf = ByteBuffer.wrap(raw).order(ByteOrder.LITTLE_ENDIAN)
        buf.position(3)
        val flags = buf.get().toInt() and 0xFF
        assertTrue(flags and Protocol.FLAG_TOKEN != 0)
        assertTrue(flags and Protocol.FLAG_MUTE != 0)
        buf.position(16)
        assertEquals(0x1A2B3C4D, buf.int)
    }

    @Test
    fun emptySilencePayloadIsAllowedOnlyWithFlag() {
        val silence = Protocol.encode(
            seq = 3,
            timestampMs = 4L,
            payload = ByteArray(0),
            flags = Protocol.FLAG_SILENCE,
        )
        assertEquals(Protocol.HEADER_SIZE, silence.size)

        var rejected = false
        try {
            Protocol.encode(seq = 3, timestampMs = 4L, payload = ByteArray(0), flags = 0)
        } catch (_: IllegalArgumentException) {
            rejected = true
        }
        assertTrue(rejected)
    }

    @Test
    fun opusPayloadAllowsVariableLength() {
        val frame = byteArrayOf(1, 2, 3, 4, 5)
        val raw = Protocol.encode(
            seq = 9,
            timestampMs = 10L,
            payload = frame,
            flags = Protocol.FLAG_OPUS,
        )
        assertEquals(Protocol.HEADER_SIZE + frame.size, raw.size)
    }

    @Test
    fun silenceVadDetectsSilenceAndLoudSignal() {
        val silence = ByteArray(AudioConfig.PAYLOAD_BYTES)
        assertEquals(0.0, AudioMath.rmsPcm16Le(silence), 0.0)
        assertTrue(AudioMath.isSilence(AudioMath.rmsPcm16Le(silence)))

        val loud = ByteArray(AudioConfig.PAYLOAD_BYTES) { i ->
            if (i % 2 == 1) 0x40 else 0x00 // 16384 en PCM16 LE
        }
        assertFalse(AudioMath.isSilence(AudioMath.rmsPcm16Le(loud)))
        assertEquals(1.0, AudioMath.normalizedLevel(32768.0), 1e-9)
        assertEquals(0.0, AudioMath.normalizedLevel(0.0), 0.0)
    }
}
