package com.makakinho.falante.net

import java.io.Closeable
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.Inet4Address
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.NetworkInterface

/**
 * Envío UDP simple.
 *
 * Usa un DatagramSocket "conectado" a host:port. connect() en UDP no establece
 * una sesión como TCP; solo fija el destino por defecto y filtra paquetes
 * entrantes no relacionados, simplificando send().
 *
 * La instancia no es thread-safe por sí misma; en este proyecto se usa desde
 * un único hilo de captura.
 */
class UdpSender(host: String, port: Int) : Closeable {
    private val address: InetAddress = InetAddress.getByName(host)
    private val socket: DatagramSocket

    val localAddress: String
        get() = socket.localAddress?.hostAddress ?: "?"

    init {
        // En USB tethering el celular puede tener ruta por defecto por datos móviles.
        // Intentamos bindear a una IP local en la misma /24 que el destino (RNDIS),
        // para forzar salida por esa interfaz.
        val localBind = findLocalAddressInSameSubnet(address)
        socket = if (localBind != null) {
            DatagramSocket(InetSocketAddress(localBind, 0))
        } else {
            DatagramSocket()
        }
        socket.connect(address, port)
    }

    fun send(data: ByteArray) {
        val packet = DatagramPacket(data, data.size)
        socket.send(packet)
    }

    override fun close() {
        socket.close()
    }

    private fun findLocalAddressInSameSubnet(target: InetAddress): InetAddress? {
        if (target !is Inet4Address) return null
        val targetBytes = target.address
        val interfaces = NetworkInterface.getNetworkInterfaces() ?: return null
        for (iface in interfaces.asSequence()) {
            if (!iface.isUp || iface.isLoopback) continue
            for (addr in iface.inetAddresses.asSequence()) {
                if (addr !is Inet4Address || addr.isLoopbackAddress) continue
                val localBytes = addr.address
                // Heurística /24: mismos 3 primeros octetos. Suficiente para RNDIS.
                if (localBytes[0] == targetBytes[0] &&
                    localBytes[1] == targetBytes[1] &&
                    localBytes[2] == targetBytes[2]
                ) {
                    return addr
                }
            }
        }
        return null
    }
}
