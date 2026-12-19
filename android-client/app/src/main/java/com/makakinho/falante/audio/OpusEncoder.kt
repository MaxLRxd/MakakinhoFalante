package com.makakinho.falante.audio

import android.media.MediaCodec
import android.media.MediaFormat
import android.os.Build
import java.io.Closeable

/**
 * Encoder Opus opcional usando MediaCodec (Android 10+/API 29+).
 *
 * La app sigue usando PCM por defecto; el usuario puede habilitar Opus desde
 * la UI. Si el dispositivo no expone un encoder Opus, el service hace fallback
 * automático a PCM. Cada frame de 10 ms se alimenta como 480 muestras mono a
 * 48 kHz y se empaqueta con FLAG_OPUS en el protocolo.
 */
class OpusEncoder(
    private val sampleRate: Int = AudioConfig.SAMPLE_RATE,
    bitrate: Int = AudioConfig.OPUS_BITRATE,
) : Closeable {

    private val codec: MediaCodec = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_AUDIO_OPUS)
    private val bufferInfo = MediaCodec.BufferInfo()
    private var ptsUs = 0L
    private var closed = false

    init {
        val format = MediaFormat.createAudioFormat(MediaFormat.MIMETYPE_AUDIO_OPUS, sampleRate, 1)
        format.setInteger(MediaFormat.KEY_BIT_RATE, bitrate)
        format.setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 4096)
        codec.configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
        codec.start()
    }

    /** Encola un frame PCM16 y devuelve los frames Opus disponibles (0 o más). */
    fun encode(pcm: ByteArray): List<ByteArray> {
        if (closed) return emptyList()
        val output = ArrayList<ByteArray>(1)

        val inputIndex = codec.dequeueInputBuffer(10_000)
        if (inputIndex >= 0) {
            val inputBuffer = codec.getInputBuffer(inputIndex)
            if (inputBuffer != null) {
                inputBuffer.clear()
                inputBuffer.put(pcm)
                codec.queueInputBuffer(inputIndex, 0, pcm.size, ptsUs, 0)
                ptsUs += (pcm.size / 2) * 1_000_000L / sampleRate
            } else {
                codec.queueInputBuffer(inputIndex, 0, 0, ptsUs, 0)
            }
        }
        drain(output)
        return output
    }

    private fun drain(output: MutableList<ByteArray>) {
        while (true) {
            val index = codec.dequeueOutputBuffer(bufferInfo, 0)
            when {
                index >= 0 -> {
                    val outBuffer = codec.getOutputBuffer(index)
                    if (
                        outBuffer != null &&
                        bufferInfo.size > 0 &&
                        (bufferInfo.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG) == 0
                    ) {
                        outBuffer.position(bufferInfo.offset)
                        outBuffer.limit(bufferInfo.offset + bufferInfo.size)
                        val bytes = ByteArray(bufferInfo.size)
                        outBuffer.get(bytes)
                        output.add(bytes)
                    }
                    codec.releaseOutputBuffer(index, false)
                }
                index == MediaCodec.INFO_TRY_AGAIN_LATER -> return
                // INFO_OUTPUT_FORMAT_CHANGED: seguimos drenando.
                else -> continue
            }
        }
    }

    override fun close() {
        if (closed) return
        closed = true
        try {
            codec.stop()
        } catch (_: Exception) {
        }
        try {
            codec.release()
        } catch (_: Exception) {
        }
    }

    companion object {
        fun isSupported(): Boolean {
            return Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q
        }
    }
}
