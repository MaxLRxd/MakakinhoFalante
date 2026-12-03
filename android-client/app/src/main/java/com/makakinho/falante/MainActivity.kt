package com.makakinho.falante

import android.Manifest
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import com.makakinho.falante.audio.AudioConfig
import com.makakinho.falante.service.AudioCaptureService

/**
 * UI mínima para iniciar/detener la captura.
 *
 * La captura real corre en AudioCaptureService (foreground service) para que
 * Android no la mate al salir de la app o apagar pantalla.
 */
class MainActivity : AppCompatActivity() {

    private lateinit var hostInput: EditText
    private lateinit var portInput: EditText
    private lateinit var startStopButton: Button
    private lateinit var statusText: TextView

    // Estado local de UI. La fuente final es el broadcast del service, pero esto
    // evita dobles taps mientras llega el estado.
    private var running = false

    // Launcher moderno para pedir permisos. El callback recibe un mapa permiso->concedido.
    private val permissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { grants ->
        val micGranted = grants[Manifest.permission.RECORD_AUDIO] == true
        if (!micGranted) {
            statusText.text = getString(R.string.status_missing_permission)
            return@registerForActivityResult
        }
        // POST_NOTIFICATIONS puede ser denegado en Android 13+; la captura puede
        // funcionar igual, pero la notificación puede no mostrarse. Avisamos.
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            val notifGranted = grants[Manifest.permission.POST_NOTIFICATIONS] == true
            if (!notifGranted) {
                statusText.text = getString(R.string.status_missing_notification_permission)
            }
        }
        startServiceWithInputs()
    }

    // Recibe actualizaciones de estado desde AudioCaptureService.
    private val stateReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            if (intent?.action != AudioCaptureService.ACTION_STATE) return
            running = intent.getBooleanExtra(AudioCaptureService.EXTRA_RUNNING, false)
            val message = intent.getStringExtra(AudioCaptureService.EXTRA_MESSAGE)
                ?: if (running) getString(R.string.start) else getString(R.string.status_idle)
            statusText.text = message
            startStopButton.text = getString(if (running) R.string.stop else R.string.start)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContentView(R.layout.activity_main)
        ViewCompat.setOnApplyWindowInsetsListener(findViewById(R.id.main)) { v, insets ->
            val systemBars = insets.getInsets(WindowInsetsCompat.Type.systemBars())
            v.setPadding(systemBars.left, systemBars.top, systemBars.right, systemBars.bottom)
            insets
        }

        hostInput = findViewById(R.id.hostInput)
        portInput = findViewById(R.id.portInput)
        startStopButton = findViewById(R.id.startStopButton)
        statusText = findViewById(R.id.statusText)

        // Valores por defecto: ayudan en el entorno RNDIS actual, pero son editables.
        if (hostInput.text.isNullOrBlank()) hostInput.setText(AudioConfig.DEFAULT_HOST)
        if (portInput.text.isNullOrBlank()) portInput.setText(AudioConfig.DEFAULT_PORT.toString())

        startStopButton.setOnClickListener {
            if (running) stopCapture() else requestPermissionsAndStart()
        }
    }

    override fun onStart() {
        super.onStart()
        // Registramos el receiver mientras la Activity está visible.
        val filter = IntentFilter(AudioCaptureService.ACTION_STATE)
        ContextCompat.registerReceiver(this, stateReceiver, filter, ContextCompat.RECEIVER_NOT_EXPORTED)
    }

    override fun onStop() {
        super.onStop()
        // Evita leaks de receiver cuando la Activity deja de estar visible.
        unregisterReceiver(stateReceiver)
    }

    private fun requestPermissionsAndStart() {
        val needed = mutableListOf<String>()
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO)
            != PackageManager.PERMISSION_GRANTED
        ) {
            needed += Manifest.permission.RECORD_AUDIO
        }
        // En Android 13+ las notificaciones del foreground service requieren permiso runtime.
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS)
            != PackageManager.PERMISSION_GRANTED
        ) {
            needed += Manifest.permission.POST_NOTIFICATIONS
        }

        if (needed.isEmpty()) {
            startServiceWithInputs()
        } else {
            permissionLauncher.launch(needed.toTypedArray())
        }
    }

    private fun startServiceWithInputs() {
        val host = hostInput.text?.toString()?.trim().orEmpty().ifEmpty { AudioConfig.DEFAULT_HOST }
        val port = portInput.text?.toString()?.trim()?.toIntOrNull() ?: AudioConfig.DEFAULT_PORT

        statusText.text = getString(R.string.status_starting)
        val intent = Intent(this, AudioCaptureService::class.java).apply {
            action = AudioCaptureService.ACTION_START
            putExtra(AudioCaptureService.EXTRA_HOST, host)
            putExtra(AudioCaptureService.EXTRA_PORT, port)
        }
        // startForegroundService es obligatorio desde Android 8+ para servicios foreground.
        ContextCompat.startForegroundService(this, intent)
    }

    private fun stopCapture() {
        val intent = Intent(this, AudioCaptureService::class.java).apply {
            action = AudioCaptureService.ACTION_STOP
        }
        startService(intent)
    }
}
