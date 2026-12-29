package io.github.mickinca.flyscreen

import java.net.Inet4Address
import java.net.NetworkInterface

/**
 * Finds the tablet's local IPv4 address to display during pairing.
 */
object NetworkUtils {
    fun localIpv4Address(): String? {
        val candidates = mutableListOf<Pair<Int, String>>()
        val interfaces = try {
            NetworkInterface.getNetworkInterfaces()
        } catch (_: Exception) {
            return null
        } ?: return null
        for (iface in interfaces) {
            if (!iface.isUp || iface.isLoopback || iface.isVirtual) continue
            val priority = when {
                iface.name.startsWith("wlan") -> 0
                iface.name.startsWith("eth") -> 1
                else -> 2
            }
            for (addr in iface.inetAddresses) {
                if (addr is Inet4Address && !addr.isLoopbackAddress && !addr.isLinkLocalAddress) {
                    val host = addr.hostAddress ?: continue
                    candidates.add(priority to host)
                }
            }
        }
        return candidates.minByOrNull { it.first }?.second
    }
}
