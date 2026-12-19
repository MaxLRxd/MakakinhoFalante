package com.makakinho.falante.audio

import kotlin.math.log10
import kotlin.math.sqrt

/** Cálculos de nivel para VAD y VU meter (puros, testeables en JVM). */
object AudioMath {

    /** RMS de un buffer PCM16 little-endian. */
    fun rmsPcm16Le(data: ByteArray, length: Int = data.size): Double {
        val usable = minOf(length, data.size) and 1.inv() // longitud par
        val samples = usable / 2
        if (samples <= 0) return 0.0
        var sumSquares = 0.0
        for (i in 0 until samples) {
            val lo = data[2 * i].toInt() and 0xFF
            val hi = data[2 * i + 1].toInt() and 0xFF
            val sample = ((hi shl 8) or lo).toShort().toInt()
            val value = sample.toDouble()
            sumSquares += value * value
        }
        return sqrt(sumSquares / samples)
    }

    /** RMS a nivel 0..1 mapeando -60 dBFS..0 dBFS (para el VU meter). */
    fun normalizedLevel(rms: Double): Double {
        if (rms <= 0.0) return 0.0
        val db = 20.0 * log10(rms / 32768.0)
        return ((db + 60.0) / 60.0).coerceIn(0.0, 1.0)
    }

    fun isSilence(rms: Double, threshold: Double = AudioConfig.VAD_RMS_THRESHOLD): Boolean {
        return rms < threshold
    }
}
