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
import android.widget.CheckBox
import android.widget.EditText
import android.widget.ProgressBar
import android.widget.RadioButton
import android.widget.RadioGroup
import android.widget.TextView
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import com.makakinho.falante.audio.AudioConfig
import com.makakinho.falante.audio.OpusEncoder
import com.makakinho.falante.net.DiscoveredServer
import com.makakinho.falante.net.DiscoveryClient
import com.makakinho.falante.service.AudioCaptureService

/**
 * UI para iniciar/detener la captura, mutear, ver el VU meter y descubrir
 * servidores en la red. La captura real corre en AudioCaptureService.
 */
class MainActivity : AppCompatActivity() {

    private lateinit var hostInput: EditText
    private lateinit var portInput: EditText
    private lateinit var tokenInput: EditText
    private lateinit var startStopButton: Button
    private lateinit var muteButton: Button
    private lateinit var vuMeter: ProgressBar
    private lateinit var vadCheckBox: CheckBox
    private lateinit var opusCheckBox: CheckBox
    private lateinit var statusText: TextView
    private lateinit var discoverButton: Button
    private lateinit var discoveryList: RadioGroup
    private lateinit var discoveryStatus: TextView

    private var running = false
    private var muted = false

    private val discoveredServers = mutableListOf<DiscoveredServer>()
    private var lastDiscoverySignature: String = ""
    private var discoveryClient: DiscoveryClient? = null

    private val prefs by lazy { getSharedPreferences("makakinho_prefs", Context.MODE_PRIVATE) }

    private val permissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { grants ->
        val micGranted = grants[Manifest.permission.RECORD_AUDIO] == true
        if (!micGranted) {
            statusText.text = getString(R.string.status_missing_permission)
            return@registerForActivityResult
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            val notifGranted = grants[Manifest.permission.POST_NOTIFICATIONS] == true
            if (!notifGranted) {
                statusText.text = getString(R.string.status_missing_notification_permission)
            }
        }
        startServiceWithInputs()
    }

    private val stateReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            if (intent?.action != AudioCaptureService.ACTION_STATE) return
            running = intent.getBooleanExtra(AudioCaptureService.EXTRA_RUNNING, false)
            muted = intent.getBooleanExtra(AudioCaptureService.EXTRA_MUTED, false)
            val level = intent.getFloatExtra(AudioCaptureService.EXTRA_LEVEL, 0f)
            val message = intent.getStringExtra(AudioCaptureService.EXTRA_MESSAGE)
            statusText.text = message
                ?: if (running) getString(R.string.start) else getString(R.string.status_idle)
            startStopButton.text = getString(if (running) R.string.stop else R.string.start)
            muteButton.isEnabled = running
            muteButton.text = getString(if (muted) R.string.unmute else R.string.mute)
            vuMeter.progress = if (running) {
                (level.coerceIn(0f, 1f) * vuMeter.max).toInt()
            } else {
                0
            }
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
        tokenInput = findViewById(R.id.tokenInput)
        startStopButton = findViewById(R.id.startStopButton)
        muteButton = findViewById(R.id.muteButton)
        vuMeter = findViewById(R.id.vuMeter)
        vadCheckBox = findViewById(R.id.vadCheckBox)
        opusCheckBox = findViewById(R.id.opusCheckBox)
        statusText = findViewById(R.id.statusText)
        discoverButton = findViewById(R.id.discoverButton)
        discoveryList = findViewById(R.id.discoveryList)
        discoveryStatus = findViewById(R.id.discoveryStatus)

        // Preferencias: último servidor conocido + opciones (override manual siempre disponible).
        hostInput.setText(prefs.getString(KEY_HOST, AudioConfig.DEFAULT_HOST))
        portInput.setText(prefs.getInt(KEY_PORT, AudioConfig.DEFAULT_PORT).toString())
        tokenInput.setText(prefs.getString(KEY_TOKEN, "0"))
        vadCheckBox.isChecked = prefs.getBoolean(KEY_VAD, true)
        val opusSupported = OpusEncoder.isSupported()
        opusCheckBox.isEnabled = opusSupported
        opusCheckBox.isChecked = opusSupported && prefs.getBoolean(KEY_OPUS, false)

        startStopButton.setOnClickListener {
            if (running) stopCapture() else requestPermissionsAndStart()
        }
        muteButton.setOnClickListener {
            if (!running) return@setOnClickListener
            val newMute = !muted
            muted = newMute
            muteButton.text = getString(if (newMute) R.string.unmute else R.string.mute)
            val intent = Intent(this, AudioCaptureService::class.java).apply {
                action = AudioCaptureService.ACTION_SET_MUTE
                putExtra(AudioCaptureService.EXTRA_MUTE, newMute)
            }
            startService(intent)
        }
        discoverButton.setOnClickListener {
            discoveredServers.clear()
            lastDiscoverySignature = ""
            discoveryList.removeAllViews()
            discoveryStatus.text = getString(R.string.discovery_searching)
            startDiscovery()
        }
    }

    override fun onStart() {
        super.onStart()
        val filter = IntentFilter(AudioCaptureService.ACTION_STATE)
        ContextCompat.registerReceiver(this, stateReceiver, filter, ContextCompat.RECEIVER_NOT_EXPORTED)
        startDiscovery()
    }

    override fun onStop() {
        super.onStop()
        unregisterReceiver(stateReceiver)
        discoveryClient?.stop()
        discoveryClient = null
    }

    private fun startDiscovery() {
        discoveryClient?.stop()
        discoveryStatus.text = getString(R.string.discovery_searching)
        val client = DiscoveryClient(this) { server ->
            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                addDiscoveredServer(server)
            }
        }
        discoveryClient = client
        client.start()
    }

    private fun addDiscoveredServer(server: DiscoveredServer) {
        val index = discoveredServers.indexOfFirst {
            it.address == server.address && it.port == server.port
        }
        if (index >= 0) {
            if (discoveredServers[index] == server) return
            discoveredServers[index] = server
        } else {
            discoveredServers.add(server)
        }
        val signature = discoveredServers.joinToString("|") {
            "${it.name},${it.address},${it.port},${it.codec},${it.requiresToken}"
        }
        if (signature == lastDiscoverySignature) return
        lastDiscoverySignature = signature
        rebuildDiscoveryList()
    }

    private fun rebuildDiscoveryList() {
        discoveryList.removeAllViews()
        if (discoveredServers.isEmpty()) {
            discoveryStatus.text = getString(R.string.discovery_searching)
            return
        }
        for (server in discoveredServers) {
            val label = "${server.name} (${server.address}:${server.port}) ${server.codec}"
            val radio = RadioButton(this).apply {
                id = android.view.View.generateViewId()
                text = label
                setOnClickListener { connectToDiscoveredServer(server) }
            }
            discoveryList.addView(radio)
        }
        discoveryStatus.text = getString(R.string.discovery_found, discoveredServers.size)
    }

    private fun connectToDiscoveredServer(server: DiscoveredServer) {
        hostInput.setText(server.address)
        portInput.setText(server.port.toString())
        savePrefs()
        discoveryStatus.text = getString(R.string.discovery_selected, server.name)
        if (server.requiresToken) {
            discoveryStatus.text = "${getString(R.string.discovery_token_required)}. " +
                getString(R.string.discovery_selected, server.name)
            tokenInput.requestFocus()
            return
        }
        if (running) {
            statusText.text = getString(R.string.discovery_running_hint)
            return
        }
        // Un toque sobre un servidor detectado inicia la conexión.
        requestPermissionsAndStart()
    }

    private fun requestPermissionsAndStart() {
        val needed = mutableListOf<String>()
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO)
            != PackageManager.PERMISSION_GRANTED
        ) {
            needed += Manifest.permission.RECORD_AUDIO
        }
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

    private fun savePrefs() {
        val port = portInput.text?.toString()?.trim()?.toIntOrNull() ?: AudioConfig.DEFAULT_PORT
        prefs.edit()
            .putString(KEY_HOST, hostInput.text?.toString()?.trim().orEmpty())
            .putInt(KEY_PORT, port)
            .putString(KEY_TOKEN, tokenInput.text?.toString()?.trim().orEmpty())
            .putBoolean(KEY_VAD, vadCheckBox.isChecked)
            .putBoolean(KEY_OPUS, opusCheckBox.isChecked)
            .apply()
    }

    private fun startServiceWithInputs() {
        val host = hostInput.text?.toString()?.trim().orEmpty().ifEmpty { AudioConfig.DEFAULT_HOST }
        val port = portInput.text?.toString()?.trim()?.toIntOrNull()
        if (port == null || port !in 1..65535) {
            statusText.text = getString(R.string.status_invalid_port)
            return
        }
        val token = parseToken(tokenInput.text?.toString().orEmpty())
        if (token == null) {
            statusText.text = getString(R.string.status_invalid_token)
            return
        }

        savePrefs()
        statusText.text = getString(R.string.status_starting)
        val intent = Intent(this, AudioCaptureService::class.java).apply {
            action = AudioCaptureService.ACTION_START
            putExtra(AudioCaptureService.EXTRA_HOST, host)
            putExtra(AudioCaptureService.EXTRA_PORT, port)
            putExtra(AudioCaptureService.EXTRA_TOKEN, token)
            putExtra(AudioCaptureService.EXTRA_VAD, vadCheckBox.isChecked)
            putExtra(AudioCaptureService.EXTRA_OPUS, opusCheckBox.isChecked)
        }
        ContextCompat.startForegroundService(this, intent)
    }

    private fun stopCapture() {
        val intent = Intent(this, AudioCaptureService::class.java).apply {
            action = AudioCaptureService.ACTION_STOP
        }
        startService(intent)
    }

    /** Acepta decimal (5005) o hexadecimal (0x1A2B3C4D); vacío/0 = sin token. */
    private fun parseToken(raw: String): Int? {
        val text = raw.trim()
        if (text.isEmpty()) return 0
        return try {
            val value = if (text.startsWith("0x", ignoreCase = true)) {
                text.substring(2).toULong(16)
            } else {
                text.toULong(10)
            }
            if (value > 0xFFFFFFFFuL) null else value.toLong().toInt()
        } catch (_: NumberFormatException) {
            null
        }
    }

    companion object {
        private const val KEY_HOST = "host"
        private const val KEY_PORT = "port"
        private const val KEY_TOKEN = "token"
        private const val KEY_VAD = "vad"
        private const val KEY_OPUS = "opus"
    }
}
