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
import com.makakinho.falante.audio.Protocol
import com.makakinho.falante.net.UdpSender
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.concurrent.thread

/**
 * Foreground service que captura audio del micrófono y lo envía por UDP.
 *
 * Debe ser foreground porque Android restringe captura de micrófono en background.
 * El tipo microphone (API 30+) declara explícitamente el uso.
 */
class AudioCaptureService : Service() {

    companion object {
        const val ACTION_START = "com.makakinho.falante.action.START"
        const val ACTION_STOP = "com.makakinho.falante.action.STOP"
        const val EXTRA_HOST = "extra_host"
        const val EXTRA_PORT = "extra_port"

        const val ACTION_STATE = "com.makakinho.falante.action.STATE"
        const val EXTRA_RUNNING = "extra_running"
        const val EXTRA_MESSAGE = "extra_message"

        private const val CHANNEL_ID = "makakinho_capture"
        private const val NOTIFICATION_ID = 1001
    }

    // Flag thread-safe para detener el loop de captura desde onDestroy/STOP.
    private val running = AtomicBoolean(false)

    // Referencias para poder liberar recursos al detener.
    @Volatile private var captureThread: Thread? = null
    @Volatile private var audioRecord: AudioRecord? = null
    @Volatile private var sender: UdpSender? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> {
                stopCapture("Detenido")
                stopSelf()
            }
            ACTION_START, null -> {
                val host = intent?.getStringExtra(EXTRA_HOST)?.trim().orEmpty()
                    .ifEmpty { AudioConfig.DEFAULT_HOST }
                val port = intent?.getIntExtra(EXTRA_PORT, AudioConfig.DEFAULT_PORT)
                    ?: AudioConfig.DEFAULT_PORT
                startCapture(host, port)
            }
        }
        // START_NOT_STICKY: si el sistema mata el service, no lo recrea solo.
        return START_NOT_STICKY
    }

    private fun startCapture(host: String, port: Int) {
        if (running.get()) {
            broadcastState(true, "Ya está transmitiendo")
            return
        }

        // Desde Android 6+ RECORD_AUDIO es permiso peligroso; sin él no se puede grabar.
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO)
            != PackageManager.PERMISSION_GRANTED
        ) {
            broadcastState(false, "Falta permiso RECORD_AUDIO")
            stopSelf()
            return
        }

        startForegroundWithNotification("Conectando a $host:$port")

        running.set(true)
        val t = thread(name = "audio-capture", start = true) {
            captureLoop(host, port)
        }
        captureThread = t
    }

    private fun captureLoop(host: String, port: Int) {
        var localRecord: AudioRecord? = null
        var localSender: UdpSender? = null
        try {
            val minBuffer = AudioRecord.getMinBufferSize(
                AudioConfig.SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT
            )
            if (minBuffer == AudioRecord.ERROR || minBuffer == AudioRecord.ERROR_BAD_VALUE) {
                broadcastState(false, "AudioRecord buffer inválido: $minBuffer")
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
                broadcastState(false, "No se pudo inicializar AudioRecord")
                return
            }

            localSender = UdpSender(host, port)
            audioRecord = localRecord
            sender = localSender

            localRecord.startRecording()
            broadcastState(true, "Transmitiendo a $host:$port desde ${localSender.localAddress}")

            // Buffer de lectura: exactamente 1 frame (960 bytes = 480 samples * 2 bytes).
            val pcmBuffer = ByteArray(AudioConfig.PAYLOAD_BYTES)
            var seq = 0
            var sent = 0L
            var lastLog = SystemClock.elapsedRealtime()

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
                val packet = Protocol.encode(seq = seq, timestampMs = tsMs, payload = pcmBuffer)
                localSender.send(packet)
                seq += 1
                sent += 1

                val now = SystemClock.elapsedRealtime()
                if (now - lastLog >= 2000) {
                    broadcastState(true, "TX $host:$port local=${localSender.localAddress} sent=$sent")
                    lastLog = now
                }
            }
        } catch (e: SecurityException) {
            broadcastState(false, "Permiso de audio denegado: ${e.message}")
        } catch (e: Exception) {
            broadcastState(false, "Error: ${e.message}")
        } finally {
            running.set(false)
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
            broadcastState(false, "Servicio detenido")
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
        }
    }

    private fun stopCapture(message: String) {
        running.set(false)
        try {
            audioRecord?.stop()
        } catch (_: Exception) {
        }
        captureThread?.interrupt()
        broadcastState(false, message)
    }

    private fun startForegroundWithNotification(text: String) {
        val manager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                CHANNEL_ID,
                "Captura de micrófono",
                NotificationManager.IMPORTANCE_LOW
            )
            manager.createNotificationChannel(channel)
        }

        val notification: Notification = NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle(getString(R.string.app_name))
            .setContentText(text)
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setOngoing(true)
            .build()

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

    private fun broadcastState(running: Boolean, message: String) {
        val intent = Intent(ACTION_STATE).apply {
            setPackage(packageName)
            putExtra(EXTRA_RUNNING, running)
            putExtra(EXTRA_MESSAGE, message)
        }
        sendBroadcast(intent)
    }

    override fun onDestroy() {
        stopCapture("Servicio destruido")
        super.onDestroy()
    }
}
