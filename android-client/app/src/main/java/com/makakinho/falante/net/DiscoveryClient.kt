package com.makakinho.falante.net

import android.content.Context
import android.net.wifi.WifiManager
import org.json.JSONObject
import java.io.Closeable
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetSocketAddress
import java.net.SocketTimeoutException
import java.util.concurrent.atomic.AtomicBoolean

data class DiscoveredServer(
    val name: String,
    val address: String,
    val port: Int,
    val sampleRate: Int,
    val codec: String,
    val requiresToken: Boolean,
)

/**
 * Escucha los anuncios UDP broadcast del servidor (puerto 5006, magic "MFDS").
 * El callback se invoca desde el hilo de fondo del cliente.
 */
class DiscoveryClient(
    context: Context,
    private val onServer: (DiscoveredServer) -> Unit,
) : Closeable {

    private val appContext = context.applicationContext
    private val running = AtomicBoolean(false)
    @Volatile private var socket: DatagramSocket? = null
    private var thread: Thread? = null
    private var multicastLock: WifiManager.MulticastLock? = null

    fun start() {
        if (!running.compareAndSet(false, true)) return
        acquireMulticastLock()
        thread = Thread({ listenLoop() }, "makakinho-discovery").apply {
            isDaemon = true
            start()
        }
    }

    private fun listenLoop() {
        var localSocket: DatagramSocket? = null
        try {
            localSocket = DatagramSocket(null).apply {
                reuseAddress = true
                broadcast = true
                soTimeout = 500
                bind(InetSocketAddress(DISCOVERY_PORT))
            }
            socket = localSocket
            val buffer = ByteArray(2048)
            while (running.get()) {
                val packet = DatagramPacket(buffer, buffer.size)
                try {
                    localSocket.receive(packet)
                } catch (_: SocketTimeoutException) {
                    continue
                } catch (_: Exception) {
                    if (!running.get()) break
                    continue
                }
                parsePacket(packet)?.let(onServer)
            }
        } catch (_: Exception) {
            // Puerto ocupado / red no disponible: el ingreso manual sigue funcionando.
        } finally {
            try {
                localSocket?.close()
            } catch (_: Exception) {
            }
            if (socket === localSocket) socket = null
        }
    }

    private fun parsePacket(packet: DatagramPacket): DiscoveredServer? {
        val length = packet.length
        if (length <= DISCOVERY_MAGIC.size) return null
        val data = packet.data
        val offset = packet.offset
        for (i in DISCOVERY_MAGIC.indices) {
            if (data[offset + i] != DISCOVERY_MAGIC[i]) return null
        }
        return try {
            val text = String(data, offset + DISCOVERY_MAGIC.size, length - DISCOVERY_MAGIC.size, Charsets.UTF_8)
            val json = JSONObject(text)
            if (json.optString("magic") != "MFDS") return null
            val port = json.optInt("port", 0)
            if (port !in 1..65535) return null
            val address = packet.address?.hostAddress ?: return null
            DiscoveredServer(
                name = json.optString("name", "PC"),
                address = address,
                port = port,
                sampleRate = json.optInt("sample_rate", 48000),
                codec = json.optString("codec", "pcm"),
                requiresToken = json.optBoolean("requires_token", false),
            )
        } catch (_: Exception) {
            null
        }
    }

    private fun acquireMulticastLock() {
        try {
            val wifi = appContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager ?: return
            val lock = wifi.createMulticastLock("makakinho-discovery")
            lock.setReferenceCounted(false)
            lock.acquire()
            multicastLock = lock
        } catch (_: Exception) {
        }
    }

    private fun releaseMulticastLock() {
        try {
            multicastLock?.release()
        } catch (_: Exception) {
        }
        multicastLock = null
    }

    fun stop() {
        if (!running.compareAndSet(true, false)) return
        try {
            socket?.close()
        } catch (_: Exception) {
        }
        try {
            thread?.join(300)
        } catch (_: InterruptedException) {
        }
        thread = null
        releaseMulticastLock()
    }

    override fun close() = stop()

    companion object {
        const val DISCOVERY_PORT = 5006
        private val DISCOVERY_MAGIC = "MFDS".toByteArray(Charsets.US_ASCII)
    }
}
