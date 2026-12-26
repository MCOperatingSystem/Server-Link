// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink.core

/**
 * The ways from this phone to another machine: Wi-Fi, the USB cable (while the phone shares its
 * connection over USB), and through a computer it's connected to. See node/ways.py.
 */
data class Way(val iface: String, val address: String, val host: String, val port: Int, val kind: String, val net: String,
               val via: Pair<String, Way>? = null)

object Ways {
    data class Adapter(val name: String, val ip: String, val prefix: Int, val kind: String)

    private val RANK = mapOf("cable" to 0, "wired" to 1, "wifi" to 2)

    fun kindOf(name: String) = when {
        name.startsWith("rndis") || name.startsWith("usb") || name.startsWith("ncm") -> "cable"
        name.startsWith("eth") -> "wired"
        else -> "wifi"
    }

    /** This phone's connections to networks at home (not mobile data, VPNs or Bluetooth). */
    fun adapters(): List<Adapter> = try {
        java.net.NetworkInterface.getNetworkInterfaces().toList()
            .filter { i -> i.isUp && !i.isLoopback && listOf("rmnet", "tun", "ccmni", "pdp", "wwan", "bt-pan", "dummy", "v4-", "ipsec").none { i.name.startsWith(it) } }
            .flatMap { i -> i.interfaceAddresses.filter { it.address is java.net.Inet4Address }
                .map { Adapter(i.name, it.address.hostAddress!!, it.networkPrefixLength.toInt(), kindOf(i.name)) } }
    } catch (e: Exception) { emptyList() }

    private fun bits(ip: String): Long? {
        val p = ip.split(".").map { it.toLongOrNull() ?: return null }
        return if (p.size == 4 && p.all { it in 0..255 }) p.fold(0L) { a, b -> (a shl 8) or b } else null
    }

    private fun mask(prefix: Int) = if (prefix <= 0) 0L else (0xFFFFFFFFL shl (32 - prefix)) and 0xFFFFFFFFL

    fun network(ip: String, prefix: Int): String {
        val n = (bits(ip) ?: 0L) and mask(prefix)
        return "${n shr 24}.${(n shr 16) and 255}.${(n shr 8) and 255}.${n and 255}/$prefix"
    }

    fun inside(ip: String, a: Adapter): Boolean {
        val x = bits(ip) ?: return false
        return (x and mask(a.prefix)) == ((bits(a.ip) ?: return false) and mask(a.prefix))
    }

    /** The ways to a machine that answers at theirs (address -> kind), each connection used once. */
    fun direct(theirs: Map<String, String>, port: Int, bad: (Way) -> Boolean): List<Way> {
        val pairs = ArrayList<Pair<Int, Way>>()
        for (a in adapters()) for ((host, k) in theirs) if (host != a.ip && inside(host, a)) {
            val kind = if ("cable" == a.kind || "cable" == k) "cable" else if ("wifi" == a.kind || "wifi" == k) "wifi" else a.kind
            pairs.add((RANK[kind] ?: 3) to Way(a.name, a.ip, host, port, kind, network(a.ip, a.prefix)))
        }
        val used = HashSet<String>()
        return pairs.filter { !bad(it.second) }.sortedBy { it.first }.map { it.second }.filter {
            if ("<" + it.iface in used || ">" + it.host in used) false else { used.add("<" + it.iface); used.add(">" + it.host) }
        }
    }

    fun gone(w: Way): Boolean {
        val first = w.via?.second ?: w
        return first.iface.isNotEmpty() && adapters().none { it.name == first.iface && it.ip == first.address }
    }
}
