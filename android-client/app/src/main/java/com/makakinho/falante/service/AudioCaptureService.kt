package com.makakinho.falante.service

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.Build
import android.os.IBinder
import android.os.SystemClock
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import com.makakinho.falante.R
import com.makakinho.falante.audio.AudioConfig
import com.makakinho.falante.audio.AudioMath
import com.makakinho.falante.audio.OpusEncoder
import com.makakinho.falante.audio.Protocol
import com.makakinho.falante.net.UdpSender
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.concurrent.thread

/**
 * Foreground service que captura audio del micrófono y lo envía por UDP.
 *
 * Debe ser foreground porque Android restringe captura de micrófono en background.
 * El tipo microphone (API 30+) declara explícitamente el uso.
 *
 * Fase 5/6:
 * - VAD por RMS con hangover: cuando hay silencio envía solo cabecera con
 *   FLAG_SILENCE (sin 960 bytes de payoff).
 * - Mute remoto desde la Activity: FLAG_MUTE y payload vacío.
 * - Token compartido opcional en la cabecera.
 * - Opus opcional vía MediaCodec (fallback transparente a PCM).
 * - VU meter: broadcasting de nivel 0..1 a la UI cada 100 ms.
 */
class AudioCaptureService : Service() {

    companion object {
        const val ACTION_START = "com.makakinho.falante.action.START"
        const val ACTION_STOP = "com.makakinho.falante.action.STOP"
        const val ACTION_SET_MUTE = "com.makakinho.falante.action.SET_MUTE"
        const val EXTRA_HOST = "extra_host"
        const val EXTRA_PORT = "extra_port"
        const val EXTRA_TOKEN = "extra_token"
        const val EXTRA_VAD = "extra_vad"
        const val EXTRA_OPUS = "extra_opus"
        const val EXTRA_MUTE = "extra_mute"

        const val ACTION_STATE = "com.makakinho.falante.action.STATE"
        const val EXTRA_RUNNING = "extra_running"
        const val EXTRA_MESSAGE = "extra_message"
        const val EXTRA_LEVEL = "extra_level"
        const val EXTRA_MUTED = "extra_muted"
        const val EXTRA_SENT = "extra_sent"

        private const val CHANNEL_ID = "makakinho_capture"
        private const val NOTIFICATION_ID = 1001
    }

    // Flags thread-safe para detener/mutear el loop de captura.
    private val running = AtomicBoolean(false)
    private val muted = AtomicBoolean(false)

    @Volatile private var captureThread: Thread? = null
    @Volatile private var audioRecord: AudioRecord? = null
    @Volatile private var sender: UdpSender? = null
    @Volatile private var currentLevel: Double = 0.0
    @Volatile private var lastSentCount: Long = 0L

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> {
                stopCapture("Detenido")
                stopSelf()
            }
            ACTION_SET_MUTE -> {
                val mute = intent.getBooleanExtra(EXTRA_MUTE, !muted.get())
                muted.set(mute)
                val message = if (mute) "Micrófono silenciado" else "Micrófono activo"
                broadcastState(running.get(), message, currentLevel, mute, lastSentCount)
            }
            ACTION_START, null -> {
                val host = intent?.getStringExtra(EXTRA_HOST)?.trim().orEmpty()
                    .ifEmpty { AudioConfig.DEFAULT_HOST }
                val port = intent?.getIntExtra(EXTRA_PORT, AudioConfig.DEFAULT_PORT)
                    ?: AudioConfig.DEFAULT_PORT
                val token = intent?.getIntExtra(EXTRA_TOKEN, 0) ?: 0
                val vad = intent?.getBooleanExtra(EXTRA_VAD, true) ?: true
                val opus = intent?.getBooleanExtra(EXTRA_OPUS, false) ?: false
                startCapture(host, port, token, vad, opus)
            }
        }
        // START_NOT_STICKY: si el sistema mata el service, no lo recrea solo.
        return START_NOT_STICKY
    }

    private fun startCapture(host: String, port: Int, token: Int, vad: Boolean, opus: Boolean) {
        if (running.get()) {
            broadcastState(true, "Ya está transmitiendo", currentLevel, muted.get(), lastSentCount)
            return
        }

        // Desde Android 6+ RECORD_AUDIO es permiso peligroso; sin él no se puede grabar.
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO)
            != PackageManager.PERMISSION_GRANTED
        ) {
            broadcastState(false, "Falta permiso RECORD_AUDIO", 0.0, false, 0)
            stopSelf()
            return
        }

        muted.set(false)
        currentLevel = 0.0
        lastSentCount = 0L
        startForegroundWithNotification("Conectando a $host:$port")

        running.set(true)
        val t = thread(name = "audio-capture", start = true) {
            captureLoop(host, port, token, vad, opus)
        }
        captureThread = t
    }

    private fun captureLoop(host: String, port: Int, token: Int, vadEnabled: Boolean, opusRequested: Boolean) {
        var localRecord: AudioRecord? = null
        var localSender: UdpSender? = null
        var opusEncoder: OpusEncoder? = null
        try {
            val minBuffer = AudioRecord.getMinBufferSize(
                AudioConfig.SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT
            )
            if (minBuffer == AudioRecord.ERROR || minBuffer == AudioRecord.ERROR_BAD_VALUE) {
                broadcastState(false, "AudioRecord buffer inválido: $minBuffer", 0.0, false, 0)
                return
            }

            // Buffer interno de AudioRecord: al menos 2 frames o el mínimo del sistema.
            val recordBufferSize = maxOf(minBuffer, AudioConfig.PAYLOAD_BYTES * 2)

            localRecord = AudioRecord(
                MediaRecorder.AudioSource.VOICE_COMMUNICATION,
                AudioConfig.SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
                recordBufferSize
            )
            if (localRecord.state != AudioRecord.STATE_INITIALIZED) {
                broadcastState(false, "No se pudo inicializar AudioRecord", 0.0, false, 0)
                return
            }

            var codecFallbackMessage: String? = null
            if (opusRequested) {
                if (!OpusEncoder.isSupported()) {
                    codecFallbackMessage = "Opus requiere Android 10+; usando PCM"
                } else {
                    try {
                        opusEncoder = OpusEncoder()
                    } catch (e: Exception) {
                        codecFallbackMessage = "Opus no disponible (${e.message}); usando PCM"
                    }
                }
            }

            localSender = UdpSender(host, port)
            audioRecord = localRecord
            sender = localSender

            localRecord.startRecording()
            val codecLabel = if (opusEncoder != null) "opus" else "pcm"
            broadcastState(
                true,
                "Transmitiendo a $host:$port desde ${localSender.localAddress} ($codecLabel)",
                0.0,
                false,
                0,
            )
            if (codecFallbackMessage != null) {
                broadcastState(true, codecFallbackMessage, 0.0, false, 0)
            }

            // Buffer de lectura: exactamente 1 frame (960 bytes = 480 samples * 2 bytes).
            val pcmBuffer = ByteArray(AudioConfig.PAYLOAD_BYTES)
            val emptyPayload = ByteArray(0)
            val tokenValue: Int? = token.takeIf { it != 0 }
            var seq = 0
            var sent = 0L
            var silentFrames = 0
            var lastUiBroadcast = SystemClock.elapsedRealtime()

            while (running.get()) {
                val read = localRecord.read(pcmBuffer, 0, pcmBuffer.size)
                if (read <= 0) {
                    Thread.sleep(5)
                    continue
                }

                var offset = read
                while (offset < pcmBuffer.size && running.get()) {
                    val more = localRecord.read(pcmBuffer, offset, pcmBuffer.size - offset)
                    if (more > 0) offset += more else Thread.sleep(1)
                }
                if (!running.get()) break

                val tsMs = SystemClock.elapsedRealtime()
                val isMuted = muted.get()
                val rms = AudioMath.rmsPcm16Le(pcmBuffer)
                val level = if (isMuted) 0.0 else AudioMath.normalizedLevel(rms)

                if (vadEnabled && !isMuted && AudioMath.isSilence(rms)) {
                    silentFrames += 1
                } else {
                    silentFrames = 0
                }
                val vadSilence = vadEnabled && !isMuted &&
                    silentFrames > AudioConfig.VAD_HANGOVER_FRAMES

                var sentThisTick = false
                if (isMuted) {
                    localSender.send(
                        Protocol.encode(seq, tsMs, emptyPayload, Protocol.FLAG_MUTE, tokenValue)
                    )
                    seq += 1
                    sent += 1
                    sentThisTick = true
                } else if (vadSilence) {
                    localSender.send(
                        Protocol.encode(seq, tsMs, emptyPayload, Protocol.FLAG_SILENCE, tokenValue)
                    )
                    seq += 1
                    sent += 1
                    sentThisTick = true
                } else if (opusEncoder != null) {
                    try {
                        val opusFrames = opusEncoder.encode(pcmBuffer)
                        for (frame in opusFrames) {
                            localSender.send(
                                Protocol.encode(seq, tsMs, frame, Protocol.FLAG_OPUS, tokenValue)
                            )
                            seq += 1
                            sent += 1
                            sentThisTick = true
                        }
                    } catch (e: Exception) {
                        // Fallback transparente a PCM si el encoder falla en runtime.
                        opusEncoder.close()
                        opusEncoder = null
                        broadcastState(true, "Opus falló (${e.message}); usando PCM", level, false, sent)
                    }
                }

                if (!sentThisTick && opusEncoder == null) {
                    localSender.send(Protocol.encode(seq, tsMs, pcmBuffer, 0, tokenValue))
                    seq += 1
                    sent += 1
                }

                currentLevel = level
                lastSentCount = sent

                val now = SystemClock.elapsedRealtime()
                if (now - lastUiBroadcast >= 100) {
                    val codec = if (opusEncoder != null) "opus" else "pcm"
                    val flagsLabel = when {
                        isMuted -> " muted"
                        vadSilence -> " vad-silence"
                        else -> ""
                    }
                    broadcastState(
                        true,
                        "TX $host:$port $codec$flagsLabel sent=$sent",
                        level,
                        isMuted,
                        sent,
                    )
                    lastUiBroadcast = now
                }
            }
        } catch (e: SecurityException) {
            broadcastState(false, "Permiso de audio denegado: ${e.message}", 0.0, false, 0)
        } catch (e: Exception) {
            broadcastState(false, "Error: ${e.message}", 0.0, false, 0)
        } finally {
            running.set(false)
            try {
                opusEncoder?.close()
            } catch (_: Exception) {
            }
            try {
                localRecord?.stop()
            } catch (_: Exception) {
            }
            try {
                localRecord?.release()
            } catch (_: Exception) {
            }
            try {
                localSender?.close()
            } catch (_: Exception) {
            }
            audioRecord = null
            sender = null
            captureThread = null
            currentLevel = 0.0
            broadcastState(false, "Servicio detenido", 0.0, muted.get(), lastSentCount)
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
        }
    }

    private fun stopCapture(message: String) {
        running.set(false)
        currentLevel = 0.0
        try {
            audioRecord?.stop()
        } catch (_: Exception) {
        }
        captureThread?.interrupt()
        broadcastState(false, message, 0.0, muted.get(), lastSentCount)
    }

    private fun buildNotification(text: String): Notification {
        val manager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                CHANNEL_ID,
                "Captura de micrófono",
                NotificationManager.IMPORTANCE_LOW
            )
            manager.createNotificationChannel(channel)
        }
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle(getString(R.string.app_name))
            .setContentText(text)
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setOngoing(true)
            .build()
    }

    private fun startForegroundWithNotification(text: String) {
        val notification = buildNotification(text)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(
                NOTIFICATION_ID,
                notification,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
            )
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }
    }

    private fun broadcastState(
        isRunning: Boolean,
        message: String,
        level: Double = 0.0,
        isMuted: Boolean = false,
        sent: Long = 0L,
    ) {
        val intent = Intent(ACTION_STATE).apply {
            setPackage(packageName)
            putExtra(EXTRA_RUNNING, isRunning)
            putExtra(EXTRA_MESSAGE, message)
            putExtra(EXTRA_LEVEL, level.toFloat())
            putExtra(EXTRA_MUTED, isMuted)
            putExtra(EXTRA_SENT, sent)
        }
        sendBroadcast(intent)
    }

    override fun onDestroy() {
        stopCapture("Servicio destruido")
        super.onDestroy()
    }
}
