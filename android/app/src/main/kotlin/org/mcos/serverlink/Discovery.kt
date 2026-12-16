// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import org.mcos.serverlink.core.Node
import java.util.concurrent.ConcurrentHashMap

/**
 * Finding the computers on the Wi-Fi with mDNS (Android's NsdManager), the same way the
 * computers find each other, and telling them where this phone is.
 */
class Discovery(context: Context, private val node: Node?) {
    companion object {
        const val TYPE = "_server-link._tcp."
    }

    /** Machines seen now: device -> (address, port, props). For the join screen too. */
    val seen = ConcurrentHashMap<String, Triple<String, Int, Map<String, String>>>()
    var onChange: () -> Unit = {}

    private val nsd = context.getSystemService(Context.NSD_SERVICE) as NsdManager
    private var registration: NsdManager.RegistrationListener? = null
    private var browse: NsdManager.DiscoveryListener? = null
    private val queue = ArrayDeque<NsdServiceInfo>()
    @Volatile private var resolving = false

    fun start() {
        if (node != null && node.network() != null) register()
        browse()
    }

    fun restart() {
        stop()
        start()
    }

    fun stop() {
        registration?.let { try { nsd.unregisterService(it) } catch (e: Exception) {} }
        browse?.let { try { nsd.stopServiceDiscovery(it) } catch (e: Exception) {} }
        registration = null
        browse = null
    }

    private fun register() {
        val info = NsdServiceInfo().apply {
            serviceName = node!!.device
            serviceType = TYPE
            port = node.port
            for ((k, v) in node.props()) setAttribute(k, v?.toString()?.take(200) ?: "")
            setAttribute("id", node.device)
        }
        val l = object : NsdManager.RegistrationListener {
            override fun onServiceRegistered(info: NsdServiceInfo) {}
            override fun onRegistrationFailed(info: NsdServiceInfo, code: Int) {}
            override fun onServiceUnregistered(info: NsdServiceInfo) {}
            override fun onUnregistrationFailed(info: NsdServiceInfo, code: Int) {}
        }
        registration = l
        try { nsd.registerService(info, NsdManager.PROTOCOL_DNS_SD, l) } catch (e: Exception) {}
    }

    private fun browse() {
        val l = object : NsdManager.DiscoveryListener {
            override fun onDiscoveryStarted(type: String) {}
            override fun onDiscoveryStopped(type: String) {}
            override fun onStartDiscoveryFailed(type: String, code: Int) {}
            override fun onStopDiscoveryFailed(type: String, code: Int) {}
            override fun onServiceFound(info: NsdServiceInfo) {
                if (node != null && info.serviceName == node.device) return
                synchronized(queue) { queue.addLast(info) }
                next()
            }
            override fun onServiceLost(info: NsdServiceInfo) {
                seen.remove(info.serviceName)
                onChange()
            }
        }
        browse = l
        try { nsd.discoverServices(TYPE, NsdManager.PROTOCOL_DNS_SD, l) } catch (e: Exception) {}
    }

    /** NsdManager resolves one at a time. */
    @Suppress("DEPRECATION")
    private fun next() {
        val info = synchronized(queue) {
            if (resolving || queue.isEmpty()) return
            resolving = true
            queue.removeFirst()
        }
        try {
            nsd.resolveService(info, object : NsdManager.ResolveListener {
                override fun onResolveFailed(info: NsdServiceInfo, code: Int) { done() }
                override fun onServiceResolved(info: NsdServiceInfo) {
                    val props = info.attributes.mapValues { (_, v) -> v?.let { String(it) } ?: "" }
                    val id = props["id"] ?: info.serviceName
                    // every IPv4 address it has (a computer on Wi-Fi and cable, or with a VM's or
                    // VPN's network, has several; Android resolves only one of them)
                    val all = (listOfNotNull(info.host?.hostAddress) +
                        (if (android.os.Build.VERSION.SDK_INT >= 34) info.hostAddresses.mapNotNull { it.hostAddress } else emptyList()) +
                        (props["addrs"] ?: "").split(",")).map { it.trim() }.filter { it.isNotEmpty() && !it.contains(':') }.distinct()
                    val host = (props["addrs"] ?: "").split(",").firstOrNull { it.isNotBlank() && it in all } ?: all.firstOrNull()
                    if (host != null) {
                        seen[id] = Triple(host, info.port, props + ("addrs" to all.joinToString(",")))
                        node?.let { n -> if (n.network() != null) all.reversed().forEach { a -> n.rememberFound(id, a, info.port, props) } }
                        onChange()
                    }
                    done()
                }
            })
        } catch (e: Exception) {
            done()
        }
    }

    private fun done() {
        resolving = false
        next()
    }
}
