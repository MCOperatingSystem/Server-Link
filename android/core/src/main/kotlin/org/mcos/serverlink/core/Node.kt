// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink.core

import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.InputStream
import java.io.OutputStream
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import javax.net.ssl.SSLServerSocket
import javax.net.ssl.SSLSocket

class PeerError(msg: String) : Exception(msg)

/**
 * Server Link on a phone: a member of a network, or its admin (it can make a network, or be
 * made an admin by the network's creator, like a computer). It joins with the network code, keeps the signed plan the same as everyone (checking every signature like the
 * computers do), answers the other machines over TLS where both sides show the network's
 * certificates, and takes and sends text and files on its channels (MCOS Messenger too).
 *
 * The platform (the Android app, or the test program) gives it a folder to keep things in,
 * tells it which machines discovery found (found()), and hears about what arrives (events).
 */
class Node(val dir: File, val events: Events = Events()) {
    open class Events {
        open fun message(m: Map<String, Any?>) {}
        open fun changed() {}
        open fun left(why: String) {}
        /** A machine asks to join without the code (this phone is an admin). */
        open fun asked(name: String, check: String) {}
        /** Is this machine one of this person's own? NUMBER to compare, or VIA: another own device says so. */
        open fun ownAsked(name: String, number: String?, via: String?) {}
        /** A call in the network rings, is talked on, or ended (Calls.kt). */
        open fun call(c: Calls.Call) {}
        /** An own computer wants the phone's own call declined: null when done, else why not. */
        open fun lineDo(what: String): String? = "This phone can't do that."
        /** A file was put here, or taken away, by another own device. */
        open fun fileArrived(f: File) {}
    }

    /** This person's own devices: their files and calls. */
    val own by lazy { Own(this) }
    /** Calls between the machines of the network. */
    val calls by lazy { Calls(this) }

    companion object {
        const val PORT = 47820
        const val KIND = "phone"
        const val BLOCK = 1 shl 16
        val VERSION: String = Node::class.java.`package`?.implementationVersion ?: "android"
    }

    private val lock = Object()
    @Volatile var port = PORT
    private var server: ServerSocket? = null
    @Volatile private var stopped = false

    init {
        dir.mkdirs()
    }

    // ------------------------------------------------------------------ files

    private fun file(name: String) = File(dir, name)

    internal fun loadFile(name: String) = load(name)
    internal fun saveFile(name: String, data: Any?) = save(name, data)

    private fun load(name: String): MutableMap<String, Any?>? = try {
        Json.obj(file(name).readText())
    } catch (e: Exception) {
        null
    }

    private fun save(name: String, data: Any?) {
        val f = file(name)
        val tmp = File(dir, "$name.${Thread.currentThread().id}.tmp")
        tmp.writeText(Json.dumps(data))
        if (!tmp.renameTo(f)) {
            f.delete()
            tmp.renameTo(f)
        }
    }

    fun identity(): Map<String, Any?> = synchronized(lock) {
        load("identity.json")?.takeIf { it["key"] is String && it["public"] is String } ?: run {
            val (key, pub) = Crypto.newKey()
            val id = linkedMapOf<String, Any?>("key" to key, "public" to pub, "device" to Crypto.deviceId(pub))
            save("identity.json", id)
            id
        }
    }

    val device: String get() = identity()["device"].asStr()

    fun network(): MutableMap<String, Any?>? = synchronized(lock) { load("network.json") }

    fun plan(): MutableMap<String, Any?> = network()?.get("plan").asMap()

    fun settings(): MutableMap<String, Any?> = load("settings.json") ?: linkedMapOf("name" to "Phone")

    fun saveSettings(s: Map<String, Any?>) = synchronized(lock) { save("settings.json", s) }

    var name: String
        get() = settings()["name"].asStr("Phone")
        set(v) { saveSettings(settings().also { it["name"] = v.trim().take(60).ifEmpty { "Phone" } }) }

    // ------------------------------------------------------------------ machines found on the network

    /** device -> {"addresses": [..], "port", "seen", "name", "net", "admin"} */
    fun found(): MutableMap<String, Any?> = load("found.json") ?: linkedMapOf()

    fun rememberFound(device: String, address: String, port: Int, props: Map<String, Any?> = emptyMap()) = synchronized(lock) {
        val all = found()
        val old = all[device].asMap()
        val addrs = (listOf(address) + old["addresses"].asList().map { it.asStr() }).filter { it.isNotEmpty() }.distinct().take(8)
        all[device] = LinkedHashMap(old).apply {
            putAll(props)
            put("addresses", addrs)
            put("port", port.toLong())
            put("seen", System.currentTimeMillis() / 1000.0)
        }
        save("found.json", all)
    }

    private val good = HashMap<String, Pair<String, Int>>()

    fun targets(device: String): List<Pair<String, Int>> {
        val f = found()[device].asMap()
        val port = f["port"].asLong(PORT.toLong()).toInt()
        val mine = Ways.adapters()
        fun near(ip: String) = mine.any { Ways.inside(ip, it) }
        // the ones on a network of this phone first; a cable's address of a cable that doesn't end here never answers
        val all = f["addresses"].asList().map { it.asStr() } + peerState(device)["addrs"].asList().map { it.asList().firstOrNull().asStr() }.filter { near(it) }
        val out = all.filter { near(it) || !it.startsWith("169.254.") }.sortedBy { !near(it) }.map { it to port }.toMutableList()
        synchronized(good) { good[device] }?.let { out.remove(it); out.add(0, it) }
        return out.distinct()
    }

    fun nameOf(device: String?): String =
        plan()["members"].asMap()[device].asMap()["name"].asStr("That machine")

    // ------------------------------------------------------------------ joining and leaving

    private class Unreachable(val where: String, why: String) : Exception(why)

    /** What to do when no address answered: the tried ones are "host:port (why)". */
    private fun unreachableHelp(tried: List<String>): String {
        val list = "Tried: ${tried.joinToString("; ").ifEmpty { "no address" }}"
        if (tried.isEmpty()) return list
        val hosts = tried.map { it.substringBefore(" (").substringBeforeLast(":") }
        val mine = ownAddresses()
        if (mine.isNotEmpty() && hosts.none { h -> mine.any { (a, prefix) -> sameSubnet(a, h, prefix) } })
            return "This phone (${mine.joinToString { it.first }}) is on a different network than the computer " +
                "(${hosts.distinct().joinToString()}). Connect the phone to the same Wi-Fi as the computer " +
                "(not a guest Wi-Fi or a different router). $list"
        if (tried.all { it.endsWith("(no answer)") })
            return "The computer was found, but it doesn't let this phone connect. On that computer open Server Link and press " +
                "\"Let Server Link through\" (or ☰ → Let Server Link through the firewall). If that doesn't help, the router keeps " +
                "Wi-Fi devices apart from the others: turn off \"AP isolation\" (or \"client isolation\") in the router's settings. $list"
        if (tried.all { it.endsWith("(refused or blocked)") })
            return "The computer was found, but Server Link isn't answering there: open Server Link on it (if it's open, " +
                "its firewall turns the phone away: ☰ → Let Server Link through the firewall). $list"
        return "If it is on, its firewall may block Server Link: on that computer open Server Link, ☰ → Let Server Link through the firewall. $list"
    }

    /** This phone's IPv4 addresses with their prefix length (Wi-Fi, not mobile data's own). */
    private fun ownAddresses(): List<Pair<String, Int>> = try {
        java.net.NetworkInterface.getNetworkInterfaces().toList()
            .filter { it.isUp && !it.isLoopback && !it.name.startsWith("rmnet") && !it.name.startsWith("tun") }
            .flatMap { it.interfaceAddresses }
            .filter { it.address is java.net.Inet4Address }
            .map { it.address.hostAddress!! to it.networkPrefixLength.toInt() }
    } catch (e: Exception) { emptyList() }

    private fun sameSubnet(a: String, b: String, prefix: Int): Boolean {
        fun bits(ip: String): Long? = ip.split(".").takeIf { it.size == 4 }?.fold(0L) { acc, p ->
            (acc shl 8) or (p.toLongOrNull() ?: return null) }
        val x = bits(a) ?: return true
        val y = bits(b) ?: return true  // (not an IPv4 address: can't tell)
        if (prefix <= 0 || prefix > 32) return true
        val mask = (0xFFFFFFFFL shl (32 - prefix)) and 0xFFFFFFFFL
        return (x and mask) == (y and mask)
    }

    /** Joins through the first of the admin's addresses that answers (a computer can have
     * several: Wi-Fi, cable, a VM's or VPN's network). Returns the network's name. */
    fun joinAny(targets: List<Pair<String, Int>>, codeTyped: String): String {
        val tried = mutableListOf<String>()
        for ((host, port) in targets.distinct()) {
            try {
                return joinAt(host, port, codeTyped)
            } catch (e: Unreachable) {
                tried.add("${e.where} (${e.message})")
            }
        }
        throw PeerError("The network's admin didn't answer. Its computer has to be switched on (or, on a phone, " +
            "Server Link open) and on the same Wi-Fi as this phone. ${unreachableHelp(tried)}")
    }

    /** Joins the network whose admin is at host:port. Returns the network's name. */
    fun join(host: String, port: Int, codeTyped: String): String = joinAny(listOf(host to port), codeTyped)

    private fun joinAt(host: String, port: Int, codeTyped: String): String {
        val code = codeTyped.uppercase().filter { it.isLetterOrDigit() }
        if (code.length != 10 || code.any { it !in "23456789ABCDEFGHJKLMNPQRSTUVWXYZ" })
            throw PeerError("The network code is 10 letters and numbers, like K7QM2-XPA9D. The admin finds it in Server Link.")
        if (network() != null) throw PeerError("This phone is already in a network. Leave it first.")
        val id = identity()
        val pub = id["public"].asStr()
        val nonce = Crypto.nonce()
        val (status, raw, fp) = openPost(host, port, "/net/join") { fp ->
            Json.dumps(linkedMapOf("name" to name, "kind" to KIND, "public_key" to pub, "nonce" to nonce,
                "proof" to Crypto.joinProof(code, fp, nonce, pub)))
        }
        if (status != 200) throw PeerError(errorText(raw, "The admin's computer said no. Try again."))
        val answer = try { Json.obj(String(raw)) } catch (e: Exception) { throw PeerError("The answer was garbled. Try again.") }
        val cert = answer["cert"].asStr()
        if (cert.isEmpty() || answer["proof"].asStr() != Crypto.adminProof(code, fp, nonce, cert))
            throw PeerError("The computer that answered isn't the network's admin. Nothing was joined.")
        return joined(answer, cert, host, port)
    }

    /** A POST to a machine this phone isn't in a network with yet: (status, body, its certificate's fingerprint). */
    private fun openPost(host: String, port: Int, path: String, body: (String) -> String): Triple<Int, ByteArray, String> =
        try {
            val s = Crypto.openContext().socketFactory.createSocket() as SSLSocket
            s.connect(InetSocketAddress(host, port), 5000)
            s.soTimeout = 20000
            Crypto.tls13Only(s)
            s.startHandshake()
            Crypto.checkAes256(s)
            val fp = Crypto.peerFingerprint(s)
            s.use {
                val r = Http.request(it, "POST", path, body(fp).toByteArray())
                Triple(r.status, r.body, fp)
            }
        } catch (e: java.io.IOException) {
            val why = when (e) {
                is java.net.SocketTimeoutException -> "no answer"
                is java.net.ConnectException -> "refused or blocked"
                is java.net.NoRouteToHostException -> "not reachable from here"
                is javax.net.ssl.SSLException -> "encryption failed: ${e.message}"
                else -> e.message ?: e.javaClass.simpleName
            }
            throw Unreachable("$host:$port", why)
        }

    private fun joined(answer: Map<String, Any?>, cert: String, host: String, port: Int): String {
        val ca = answer["ca"].asStr()
        val plan = answer["plan"].asMap()
        val sig = answer["signature"].asStr()
        if (!Crypto.verify(Crypto.cert(ca).publicKey, plan, sig))
            throw PeerError("The network's plan wasn't signed right. Nothing was joined.")
        if (Crypto.commonName(Crypto.cert(cert)) != device)
            throw PeerError("The admin's computer signed the wrong key. Nothing was joined.")
        synchronized(lock) {
            save("network.json", linkedMapOf("ca" to ca, "cert" to cert, "plan" to plan, "signature" to sig))
        }
        rememberFound(plan["admin"].asStr(), host, port)
        events.changed()
        return plan["network"].asMap()["name"].asStr("the network")
    }

    // ------------------------------------------------------------------ joining while no admin is on

    /** Joins by taking a free place (see Spares) from any member at host:port. The network's name. */
    fun takeSpare(host: String, port: Int, codeTyped: String, nameTyped: String? = null): String {
        val code = codeTyped.uppercase().filter { it.isLetterOrDigit() }
        if (code.length != 10) throw PeerError("The network code is 10 letters and numbers, like K7QM2-XPA9D. The admin finds it in Server Link.")
        if (network() != null) throw PeerError("This phone is already in a network. Leave it first.")
        if (nameTyped != null) name = nameTyped
        val (status, raw, _) = openPost(host, port, "/net/spare") { "{}" }
        if (status == 401 || status == 404 || status == 405)
            throw PeerError("That machine's Server Link is older and can't let others in. The admin's computer has to be on, or update Server Link there.")
        if (status != 200) throw PeerError(errorText(raw, "That machine can't let others in right now."))
        val a = try { Json.obj(String(raw)) } catch (e: Exception) { throw PeerError("The answer was garbled. Try again.") }
        val ca = a["ca"].asStr()
        val spares = a["spares"].asList()
        if (spares.isEmpty()) throw PeerError("The network has no free places right now (its admin's computer makes them when it's on). Try again when the admin's computer is on.")
        val got = spares.firstNotNullOfOrNull { Spares.unlock(code, it.asMap()) }
            ?: throw PeerError("That network code isn't right. Check it with the network's admin.")
        val certPem = got["cert"].asStr()
        val keyPem = got["key"].asStr()
        val pub = got["public"].asStr()
        val did = Crypto.deviceId(pub)
        try {
            Crypto.cert(certPem).verify(Crypto.cert(ca).publicKey)
            if (Crypto.commonName(Crypto.cert(certPem)) != did) throw Exception()
        } catch (e: Exception) {
            throw PeerError("That free place wasn't signed by the network. Nothing was joined.")
        }
        val (plan, sig, by) = try {
            val s = Crypto.memberContext(certPem, keyPem, ca).socketFactory.createSocket() as SSLSocket
            s.connect(InetSocketAddress(host, port), 5000)
            s.soTimeout = 20000
            Crypto.tls13Only(s)
            s.startHandshake()
            Crypto.checkAes256(s)
            val by = Crypto.peerDevice(s) ?: ""
            s.use {
                val r = Http.request(it, "GET", "/net/plan", null)
                val d = Json.obj(String(r.body))
                Triple(d["plan"].asMap(), d["signature"].asStr(), by)
            }
        } catch (e: Exception) {
            throw PeerError("Couldn't get the network's plan from that machine. Nothing was joined.")
        }
        if (!Crypto.verify(Crypto.cert(ca).publicKey, plan, sig) || did !in plan["members"].asMap())
            throw PeerError("The network's plan wasn't signed right. Nothing was joined.")
        synchronized(lock) {
            save("identity.json", linkedMapOf("key" to keyPem, "public" to pub, "device" to did))
            save("my-claim.json", linkedMapOf("name" to name))
            save("network.json", linkedMapOf("ca" to ca, "cert" to certPem, "plan" to plan, "signature" to sig))
        }
        if (by.isNotEmpty()) rememberFound(by, host, port)
        events.changed()
        return plan["network"].asMap()["name"].asStr("the network")
    }

    /** Joins with the code: through an admin when one answers, else through any member (a free place).
     * targets: (host, port, is it an admin). */
    fun joinOrTake(targets: List<Triple<String, Int, Boolean>>, codeTyped: String): String {
        val tried = mutableListOf<String>()
        for ((host, port, admin) in targets.distinct().sortedBy { !it.third }) {
            try {
                return if (admin) joinAt(host, port, codeTyped) else takeSpare(host, port, codeTyped)
            } catch (e: Unreachable) {
                tried.add("${e.where} (${e.message})")
            } catch (e: PeerError) {
                if (e.message?.contains("older") != true) throw e
                tried.add("$host:$port (older Server Link)")
            }
        }
        throw PeerError("Nobody in the network answered. One of its computers has to be on and on the same Wi-Fi as this phone. " +
            unreachableHelp(tried))
    }

    // ------------------------------------------------------------------ asking to join (no code)

    /** Asks the first admin address that answers to let this phone in, without the code. The ask:
     * host, port, rid, nonce, check (the number both screens show), netname, admin. */
    fun askAny(targets: List<Pair<String, Int>>, nameTyped: String? = null): Map<String, String> {
        if (network() != null) throw PeerError("This phone is already in a network. Leave it first.")
        if (nameTyped != null) name = nameTyped
        val pub = identity()["public"].asStr()
        val tried = mutableListOf<String>()
        for ((host, port) in targets.distinct()) {
            val nonce = Crypto.nonce()
            val (status, raw, fp) = try {
                openPost(host, port, "/net/ask") {
                    Json.dumps(linkedMapOf("name" to name, "kind" to KIND, "public_key" to pub, "nonce" to nonce))
                }
            } catch (e: Unreachable) {
                tried.add("${e.where} (${e.message})")
                continue
            }
            if (status == 401 || status == 404 || status == 405)
                throw PeerError("The admin's Server Link is older and can't be asked. Join with the network code, or update Server Link on the admin's computer.")
            if (status != 202) throw PeerError(errorText(raw, "The admin's computer said no. Try again."))
            val a = try { Json.obj(String(raw)) } catch (e: Exception) { throw PeerError("The answer was garbled. Try again.") }
            val check = Crypto.askCheck(fp, nonce, pub)
            if (a["check"].asStr() != check)
                throw PeerError("Something between this phone and the admin's computer changed the connection. Nothing was joined. Try again, or join with the network code.")
            return linkedMapOf("host" to host, "port" to port.toString(), "rid" to a["rid"].asStr(), "nonce" to nonce,
                "check" to check, "netname" to a["netname"].asStr(), "admin" to a["admin"].asStr())
        }
        throw PeerError("The network's admin didn't answer. Its computer has to be switched on and on the same Wi-Fi as this phone. " +
            unreachableHelp(tried))
    }

    /** null while the admin hasn't answered; the network's name once let in. PeerError when not. */
    fun askResult(ask: Map<String, String>): String? {
        val host = ask["host"]!!
        val port = ask["port"]!!.toInt()
        val (status, raw, _) = try {
            openPost(host, port, "/net/ask/answer") { Json.dumps(linkedMapOf("rid" to ask["rid"], "nonce" to ask["nonce"])) }
        } catch (e: Unreachable) {
            return null  // (the Wi-Fi blinked: ask again in a moment)
        }
        if (status == 202) return null
        if (status != 200) throw PeerError(errorText(raw, "The network's admin said no."))
        if (network() != null) throw PeerError("This phone is already in a network.")
        val answer = try { Json.obj(String(raw)) } catch (e: Exception) { throw PeerError("The answer was garbled. Ask again.") }
        val cert = answer["cert"].asStr()
        if (cert.isEmpty()) throw PeerError("The answer was garbled. Ask again.")
        return joined(answer, cert, host, port)
    }

    private val asksLock = Any()

    private fun loadAsks(): MutableMap<String, Any?> {
        val now = System.currentTimeMillis() / 1000.0
        return (load("join-asks.json") ?: linkedMapOf()).filterValues { now - it.asMap()["t"].asDouble() < 15 * 60 }.toMutableMap()
    }

    /** {rid: ask} waiting for this admin's answer, oldest first. */
    fun waitingAsks(): Map<String, Map<String, Any?>> = synchronized(asksLock) {
        loadAsks().mapValues { it.value.asMap() }.filterValues { it["state"] == "waiting" }
            .entries.sortedBy { it.value["t"].asDouble() }.associate { it.key to it.value }
    }

    /** The admin's answer to a machine asking to join. Allowed: it's signed into the network now. */
    fun answerAsk(rid: String, yes: Boolean) {
        synchronized(asksLock) {
            val all = loadAsks()
            val a = all[rid].asMap().toMutableMap()
            if (a["state"] != "waiting") throw PeerError("That machine stopped asking (asks end after 15 minutes).")
            if (yes) {
                val (cert, net) = admit(a["public_key"].asStr(), a["name"].asStr(), a["kind"].asStr())
                    ?: throw PeerError("This phone isn't the network's admin.")
                a["answer"] = linkedMapOf("ca" to net["ca"], "cert" to cert, "plan" to net["plan"], "signature" to net["signature"])
            }
            a["state"] = if (yes) "allowed" else "denied"
            a["t"] = System.currentTimeMillis() / 1000.0
            all[rid] = a
            save("join-asks.json", all)
        }
        events.changed()
    }

    private fun answerAskRequest(inp: InputStream, out: OutputStream, head: Http.Head, fp: String, from: String) {
        val net = network()
        if (!isAdmin(net)) return Http.respond(out, 409, mapOf("error" to "This machine isn't a network's admin."))
        val data = try { Json.obj(String(Http.readBody(inp, head, 262144))) } catch (e: Exception) { linkedMapOf() }
        val pub = data["public_key"].asStr()
        val nonce = data["nonce"].asStr()
        if (nonce.length < 16 || !pub.startsWith("-----BEGIN PUBLIC KEY-----") || pub.length > 4000)
            return Http.respond(out, 400, mapOf("error" to "That ask isn't complete."))
        val name = data["name"].asStr("A machine").take(60)
        val kind = data["kind"].asStr().takeIf { it in listOf("pc", "server", "phone") } ?: "pc"
        val rid = Crypto.nonce()
        val check = Crypto.askCheck(fp, nonce, pub)
        synchronized(asksLock) {
            val all = loadAsks()
            all.entries.removeAll { it.value.asMap()["public_key"] == pub && it.value.asMap()["state"] == "waiting" }
            if (all.values.count { it.asMap()["state"] == "waiting" } >= 12)
                return Http.respond(out, 429, mapOf("error" to "Too many machines are asking to join right now. Try again in a few minutes."))
            all[rid] = linkedMapOf("name" to name, "kind" to kind, "public_key" to pub, "nonce" to nonce, "check" to check,
                "address" to from, "t" to System.currentTimeMillis() / 1000.0, "state" to "waiting")
            save("join-asks.json", all)
        }
        events.asked(name, check)
        events.changed()
        val me = members(net!!["plan"].asMap())[device].asMap()["name"].asStr()
        Http.respond(out, 202, linkedMapOf("rid" to rid, "check" to check, "netname" to net["plan"].asMap()["network"].asMap()["name"].asStr(), "admin" to me))
    }

    private fun askAnswerRequest(inp: InputStream, out: OutputStream, head: Http.Head) {
        val data = try { Json.obj(String(Http.readBody(inp, head, 65536))) } catch (e: Exception) { linkedMapOf() }
        val a = synchronized(asksLock) { loadAsks()[data["rid"].asStr()].asMap() }
        if (a.isEmpty() || !java.security.MessageDigest.isEqual(a["nonce"].asStr().toByteArray(), data["nonce"].asStr().toByteArray()))
            return Http.respond(out, 410, mapOf("error" to "The admin's phone forgot this ask (after 15 minutes, or it restarted). Ask again."))
        when (a["state"]) {
            "waiting" -> Http.respond(out, 202, linkedMapOf("waiting" to true, "check" to a["check"]))
            "denied" -> Http.respond(out, 403, mapOf("error" to "The network's admin said no."))
            else -> Http.respond(out, 200, a["answer"].asMap())
        }
    }

    /** Signs a machine with this key into the network (with the code, or let in by this admin). */
    private fun admit(pub: String, nameAsked: String, kindAsked: String): Pair<String, Map<String, Any?>>? {
        val net = network() ?: return null
        if (!isAdmin(net)) return null
        val (did, cert) = Crypto.issue(net["ca_key"].asStr(), net["ca"].asStr(), pub)
        val after = synchronized(lock) {
            val cur = network() ?: return null
            val plan = Json.obj(Json.dumps(cur["plan"]))
            val kind = kindAsked.takeIf { it in listOf("pc", "server", "phone") } ?: "pc"
            val old = members(plan)[did].asMap()
            val n = members(plan).size
            members(plan)[did] = linkedMapOf<String, Any?>("name" to (old["name"] as? String ?: uniqueName(plan, nameAsked, did)),
                "kind" to kind, "x" to (old["x"] ?: (420L * (n % 3))), "y" to (old["y"] ?: (280L * (n / 3))), "key" to pub)
            signPlan(cur, plan)
        }
        events.changed()
        return cert to after
    }

    fun leave() {
        val net = network() ?: return
        if (isCreator(net)) throw PeerError("The phone that made the network can't leave it. Delete the network instead.")
        val plan = net["plan"].asMap()
        var told = false
        for (admin in admins(plan)) {
            if (admin == device) continue
            try {
                call(admin, "POST", "/net/leave", null, 6000)
                told = true
                break
            } catch (e: PeerError) {
            }
        }
        if (!told && isAdmin(net)) {  // (no other admin answered: this one signs its own leaving)
            val after = synchronized(lock) {
                val cur = network() ?: return
                signPlan(cur, withoutMember(Json.obj(Json.dumps(cur["plan"])), device))
            }
            for (did in after["plan"].asMap()["members"].asMap().keys) {
                try {
                    call(did, "POST", "/net/plan", linkedMapOf("plan" to after["plan"], "signature" to after["signature"]), 5000)
                } catch (e: PeerError) {
                }
            }
        }
        forget("You left the network.")
    }

    private fun forget(why: String) {
        synchronized(lock) { file("network.json").delete() }
        events.left(why)
        events.changed()
    }

    // ------------------------------------------------------------------ the plan

    fun admins(plan: Map<String, Any?>): List<String> {
        val members = plan["members"].asMap()
        val creator = plan["admin"].asStr()
        return listOf(creator) + plan["admins_grant"].asMap()["admins"].asList().map { it.asStr() }
            .filter { it != creator && it in members }
    }

    /** Which plan wins: the creator's newest admin list first, then the version, then the signature. */
    fun order(plan: Map<String, Any?>, signature: String): Triple<Long, Long, String> =
        Triple(plan["admins_grant"].asMap()["n"].asLong(), plan["version"].asLong(),
            Crypto.sha256hex(signature.toByteArray()).substring(0, 16))

    private fun less(a: Triple<Long, Long, String>, b: Triple<Long, Long, String>) =
        a.first < b.first || (a.first == b.first && (a.second < b.second || (a.second == b.second && a.third < b.third)))

    private fun memberKey(plans: List<Map<String, Any?>>, device: String): java.security.PublicKey? {
        for (p in plans) {
            val pem = p["members"].asMap()[device].asMap()["key"] as? String ?: continue
            try {
                if (Crypto.deviceId(pem) == device) return Crypto.publicKey(pem)
            } catch (e: Exception) {
            }
        }
        return null
    }

    private fun grantBody(plan: Map<String, Any?>, grant: Map<String, Any?>) = linkedMapOf<String, Any?>(
        "network" to plan["network"].asMap()["id"], "admins" to grant["admins"].asList(), "n" to grant["n"].asLong())

    private fun grantOk(cur: Map<String, Any?>, new: Map<String, Any?>): Boolean {
        val gOld = cur["admins_grant"].asMap()
        val gNew = new["admins_grant"].asMap()
        if (Json.dumps(grantBody(cur, gOld)) == Json.dumps(grantBody(new, gNew)) && gOld["sig"] == gNew["sig"]) return true
        if (gNew.isEmpty() || gNew["n"].asLong() <= gOld["n"].asLong()) return false
        val root = memberKey(listOf(cur, new), cur["admin"].asStr()) ?: return false
        return Crypto.verify(root, grantBody(new, gNew), gNew["sig"].asStr())
    }

    /** With more than one admin every plan names who made it, signed with their own key. */
    private fun signerOk(cur: Map<String, Any?>, new: Map<String, Any?>): Boolean {
        if (cur["admins_grant"] == null && new["admins_grant"] == null) return true
        if (new["admin"] != cur["admin"] || !grantOk(cur, new)) return false
        val signer = new["signer"].asMap()
        val who = signer["device"].asStr()
        val leaving = who in admins(cur) && who !in new["members"].asMap()
        if (who !in admins(new) && !leaving) return false
        val key = memberKey(listOf(cur, new), who) ?: return false
        val body = LinkedHashMap(new).apply { put("signer", linkedMapOf("device" to who)) }
        return Crypto.verify(key, body, signer["sig"].asStr())
    }

    /** A newer plan from another member. True when taken. */
    fun adopt(plan: Map<String, Any?>, signature: String): Boolean {
        val gone: Boolean
        synchronized(lock) {
            val net = network() ?: return false
            val cur = net["plan"].asMap()
            if (plan["network"].asMap()["id"] != cur["network"].asMap()["id"]) return false
            if (!less(order(cur, net["signature"].asStr()), order(plan, signature))) return false
            if (!Crypto.verify(Crypto.cert(net["ca"].asStr()).publicKey, plan, signature) || !signerOk(cur, plan)) return false
            gone = plan["deleted"].asBool() || device !in plan["members"].asMap()
            if (!gone) {
                net["plan"] = plan
                net["signature"] = signature
                if (net["ca_key"] != null && device !in admins(plan)) {  // (not an admin any more: the keys go)
                    net.remove("ca_key")
                    net.remove("code")
                }
                save("network.json", net)
            }
        }
        if (gone) forget(if (plan["deleted"].asBool()) "The network was deleted by its admin." else "The admin took this phone out of the network.")
        else events.changed()
        return true
    }

    private val lastOk = HashMap<String, Double>()
    private val peerInfo = HashMap<String, Map<String, Any?>>()

    /** (also for the app's screenshots) That machine answered just now. */
    fun heardFrom(did: String, info: Map<String, Any?>? = null) = synchronized(lastOk) {
        lastOk[did] = System.currentTimeMillis() / 1000.0
        if (info != null) peerInfo[did] = info
    }

    /** Has this phone heard from that machine lately (or is it this phone)? */
    fun online(did: String): Boolean = did == device ||
        synchronized(lastOk) { System.currentTimeMillis() / 1000.0 - (lastOk[did] ?: 0.0) < 90 }

    /** What that machine said about itself last (its version, NAS, ...): empty when unknown. */
    fun peerState(did: String): Map<String, Any?> = synchronized(lastOk) { peerInfo[did] ?: emptyMap() }

    /** Asks the machines it can find for their plan; takes a newer one, passes its own on. */
    fun syncPlans() {
        val plan = plan()
        val now = System.currentTimeMillis() / 1000.0
        val found = found()
        for (did in plan["members"].asMap().keys) {
            if (did == device) continue
            val seen = found[did].asMap()["seen"]
            if (seen !is Number || now - seen.toDouble() > 3600) continue
            try {
                val got = try {
                    call(did, "GET", "/net/state", null, 8000)
                } catch (e: PeerError) {
                    if (e.message?.contains("anymore") != true) throw e
                    // (it says this phone isn't in the network: taken out while it was away?)
                    val data = call(did, "GET", "/net/plan", null, 8000)
                    adopt(data["plan"].asMap(), data["signature"].asStr())
                    if (network() == null) return
                    continue
                }
                Spares.seen(this, did, got["claim"])
                heardFrom(did, got)
                startPulls(did, got["pull"])
                calls.fetch(did, got["call"])
                val theirs = orderOf(got)
                val net = network() ?: return
                val mine = order(net["plan"].asMap(), net["signature"].asStr())
                if (less(mine, theirs)) {
                    val data = call(did, "GET", "/net/plan", null, 8000)
                    adopt(data["plan"].asMap(), data["signature"].asStr())
                } else if (less(theirs, mine)) {
                    call(did, "POST", "/net/plan", linkedMapOf("plan" to net["plan"], "signature" to net["signature"]), 8000)
                }
            } catch (e: PeerError) {
            }
            if (network() == null) return
        }
        keepKeys()
        try { messengerSync() } catch (e: PeerError) { }
        try { nasSync() } catch (e: PeerError) { }
        flushOutbox()
        own.sync()
    }

    private fun orderOf(got: Map<String, Any?>): Triple<Long, Long, String> {
        val o = got["order"].asList()
        return when (o.size) {
            3 -> Triple(o[0].asLong(), o[1].asLong(), o[2].asStr())
            2 -> Triple(0L, o[0].asLong(), o[1].asStr())
            else -> Triple(0L, got["version"].asLong(), "")
        }
    }

    /** This phone's public key is in the plan (older networks didn't take it when joining), and
     * an admin phone has the network's keys and newest code (from another admin). */
    private fun keepKeys() {
        val net = network() ?: return
        val plan = net["plan"].asMap()
        if (plan["members"].asMap()[device].asMap()["key"] == null) {
            if (isAdmin(net)) {
                change(catch = false) { it["members"].asMap()[device].asMap()["key"] = identity()["public"] }
                return
            }
            for (admin in admins(plan)) {
                try {
                    call(admin, "POST", "/net/key", linkedMapOf("key" to identity()["public"]), 6000)
                    break
                } catch (e: PeerError) {
                }
            }
        }
        val want = device in admins(plan) && (net["ca_key"] == null || net["code_n"].asLong() < plan["code_n"].asLong())
        if (!want) return
        for (did in admins(plan)) {
            if (did == device) continue
            try {
                val got = call(did, "POST", "/net/keys", linkedMapOf<String, Any?>(), 6000)
                if (got["code_n"].asLong() >= plan["code_n"].asLong() && got["ca_key"] is String) {
                    synchronized(lock) {
                        val cur = network() ?: return
                        cur["ca_key"] = got["ca_key"]
                        cur["code"] = got["code"]
                        cur["code_n"] = got["code_n"].asLong()
                        save("network.json", cur)
                    }
                    events.changed()
                    return
                }
            } catch (e: PeerError) {
            }
        }
    }

    // ------------------------------------------------------------------ being an admin (like admin.py)

    fun isAdmin(net: Map<String, Any?>? = network()): Boolean =
        net != null && net["ca_key"] is String && device in admins(net["plan"].asMap())

    fun isCreator(net: Map<String, Any?>? = network()): Boolean = net != null && net["plan"].asMap()["admin"] == device

    /** An admin that has the newest network code (only that one lets machines join). */
    fun hasCode(net: Map<String, Any?>? = network()): Boolean =
        isAdmin(net) && net!!["code"] is String && net["code_n"].asLong() >= net["plan"].asMap()["code_n"].asLong()

    /** The network code as people type it (K7QM2-XPA9D), for admins. */
    fun code(): String? = network()?.takeIf { hasCode(it) }?.get("code")?.asStr()?.let { it.take(5) + "-" + it.drop(5) }

    private fun newCodeText(): String {
        val r = java.security.SecureRandom()
        val abc = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
        return (1..10).map { abc[r.nextInt(abc.length)] }.joinToString("")
    }

    /** A new network with this phone as its admin. */
    fun create(networkName: String) {
        if (network() != null) throw PeerError("This phone is already in a network. Leave it (or delete it) first.")
        val netName = networkName.trim().take(60).ifEmpty { "Home" }
        val pub = identity()["public"].asStr()
        val (caKey, ca) = Crypto.newCa(netName)
        val (did, cert) = Crypto.issue(caKey, ca, pub)
        val plan = linkedMapOf<String, Any?>(
            "network" to linkedMapOf("id" to Crypto.nonce().take(16), "name" to netName, "messenger" to true), "version" to 1L, "admin" to did,
            "deleted" to false,  // (MCOS Messenger on from the start: it's what a phone is for)
            "members" to linkedMapOf(did to linkedMapOf<String, Any?>("name" to name, "kind" to KIND, "x" to 0L, "y" to 0L, "key" to pub)),
            "channels" to linkedMapOf<String, Any?>(), "suggestions" to linkedMapOf<String, Any?>())
        synchronized(lock) {
            if (network() != null) throw PeerError("This phone is already in a network. Leave it (or delete it) first.")
            save("network.json", linkedMapOf("ca" to ca, "cert" to cert, "ca_key" to caKey, "code" to newCodeText(),
                "plan" to plan, "signature" to Crypto.sign(caKey, plan)))
        }
        events.changed()
    }

    private fun signPlan(net: MutableMap<String, Any?>, plan: MutableMap<String, Any?>): MutableMap<String, Any?> {
        val p = LinkedHashMap(plan)
        p["version"] = net["plan"].asMap()["version"].asLong() + 1
        if (p["admins_grant"].asMap().isNotEmpty() || net["plan"].asMap()["admins_grant"].asMap().isNotEmpty()) {
            val body = LinkedHashMap(p).apply { put("signer", linkedMapOf("device" to device)) }
            p["signer"] = linkedMapOf("device" to device, "sig" to Crypto.sign(identity()["key"].asStr(), body))
        }
        net["plan"] = p
        net["signature"] = Crypto.sign(net["ca_key"].asStr(), p)
        save("network.json", net)
        return net
    }

    @Volatile private var caught = 0L

    /** With more than one admin: first takes a newer plan another admin may have just made. */
    private fun catchUp() {
        val net = network() ?: return
        val plan = net["plan"].asMap()
        val now = System.currentTimeMillis() / 1000.0
        val found = found()
        for (did in admins(plan)) {
            if (did == device) continue
            val seen = found[did].asMap()["seen"]
            if (seen !is Number || now - seen.toDouble() > 600) continue
            try {
                val theirs = orderOf(call(did, "GET", "/net/state", null, 1500))
                val cur = network() ?: return
                if (less(order(cur["plan"].asMap(), cur["signature"].asStr()), theirs)) {
                    val data = call(did, "GET", "/net/plan", null, 3000)
                    adopt(data["plan"].asMap(), data["signature"].asStr())
                }
            } catch (e: PeerError) {
            }
        }
    }

    private fun <T> change(catch: Boolean = true, fn: (MutableMap<String, Any?>) -> T): T {
        var net = network() ?: throw PeerError("This phone isn't in a network.")
        if (!isAdmin(net)) throw PeerError("Only the network's admins can change that.")
        if (catch && net["plan"].asMap()["admins_grant"].asMap().isNotEmpty() && System.currentTimeMillis() - caught > 3000) {
            catchUp()
            caught = System.currentTimeMillis()
            net = network() ?: throw PeerError("This phone isn't in a network any more.")
            if (!isAdmin(net)) throw PeerError("Only the network's admins can change that.")
        }
        val r = synchronized(lock) {
            val cur = network() ?: throw PeerError("This phone isn't in a network any more.")
            val plan = Json.obj(Json.dumps(cur["plan"]))
            val r = fn(plan)
            signPlan(cur, plan)
            r
        }
        events.changed()
        Thread({ try { syncPlans() } catch (e: Exception) { } }, "server-link-spread").apply { isDaemon = true; start() }
        return r
    }

    private fun members(plan: Map<String, Any?>) = plan["members"].asMap()

    private fun uniqueName(plan: Map<String, Any?>, wanted: String, dev: String?): String {
        val base = wanted.trim().take(56).ifEmpty { "A computer" }
        val taken = members(plan).filter { it.key != dev }.map { it.value.asMap()["name"].asStr().lowercase() }.toSet()
        var out = base
        var n = 2
        while (out.lowercase() in taken) out = "$base ${n++}"
        return out
    }

    private fun withoutMember(plan: MutableMap<String, Any?>, dev: String): MutableMap<String, Any?> {
        members(plan).remove(dev)
        plan["suggestions"].asMap().remove(dev)
        val chans = plan["channels"].asMap()
        for (v in chans.values) for (end in listOf("a", "b")) if (v.asMap()[end] == dev) v.asMap()[end] = ""
        plan["channels"] = LinkedHashMap(chans.filter { it.value.asMap()["a"].asStr().isNotEmpty() || it.value.asMap()["b"].asStr().isNotEmpty() })
        return plan
    }

    /** A member by device id or (any case) name. */
    fun findMember(text: String): String {
        val m = members(plan())
        if (text in m) return text
        val hits = m.filter { it.value.asMap()["name"].asStr().equals(text, true) }.keys
        return hits.singleOrNull() ?: throw PeerError("No single machine called \"$text\" in the network.")
    }

    val channelKinds = linkedMapOf("text" to "Text", "files" to "Files", "video" to "Live video", "audio" to "Live audio",
        "input" to "Mouse & keyboard")

    /** A new channel from machine a to b (both ways when both); either end may be "" (not connected yet). */
    fun addChannel(kind: String, a: String, b: String, both: Boolean = false, chName: String = ""): String {
        if (kind !in channelKinds) throw PeerError("There's no channel kind called \"$kind\".")
        if (a.isNotEmpty() && a == b) throw PeerError("A channel goes between two different machines.")
        return change { plan ->
            for (d in listOf(a, b)) if (d.isNotEmpty() && d !in members(plan)) throw PeerError("That machine isn't in the network.")
            val cid = Crypto.nonce().take(10)
            plan["channels"] = plan["channels"].asMap().also {
                it[cid] = linkedMapOf("type" to kind, "a" to a, "b" to b, "both" to both, "name" to chName.trim().take(60))
            }
            cid
        }
    }

    fun setChannel(cid: String, a: String? = null, b: String? = null, both: Boolean? = null, chName: String? = null, flip: Boolean = false) =
        change { plan ->
            val ch = plan["channels"].asMap()[cid]?.asMap() ?: throw PeerError("That channel isn't there any more.")
            if (both != null) ch["both"] = both
            if (chName != null) ch["name"] = chName.trim().take(60)
            if (flip) ch["a"] = ch["b"].also { ch["b"] = ch["a"] }
            for ((end, d) in listOf("a" to a, "b" to b)) {
                if (d == null) continue
                if (d.isNotEmpty() && d !in members(plan)) throw PeerError("That machine isn't in the network.")
                ch[end] = d
            }
            if (ch["a"].asStr().isNotEmpty() && ch["a"] == ch["b"]) throw PeerError("A channel goes between two different machines.")
        }

    fun removeChannel(cid: String) = change { plan ->
        plan["channels"].asMap().remove(cid) ?: throw PeerError("That channel isn't there any more.")
        Unit
    }

    fun renameMember(dev: String, newName: String) {
        val n = newName.trim().take(60)
        if (n.isEmpty()) throw PeerError("A name can't be empty.")
        change { plan -> members(plan)[dev]?.asMap()?.let { it["name"] = uniqueName(plan, n, dev) }; Unit }
    }

    fun renameNetwork(newName: String) {
        val n = newName.trim().take(60)
        if (n.isNotEmpty()) change { plan -> plan["network"].asMap()["name"] = n }
    }

    /** Takes a machine out of the network (its channel ends stay, not connected). */
    fun removeMember(dev: String) {
        val net = network() ?: throw PeerError("This phone isn't in a network.")
        if (!isAdmin(net)) throw PeerError("Only the network's admins can change that.")
        if (dev == device) throw PeerError(if (isCreator(net)) "The phone that made the network can't remove itself. Delete the network instead."
            else "To take this phone out, choose \"Leave the network\".")
        val plan = net["plan"].asMap()
        if (dev in admins(plan) && !isCreator(net)) throw PeerError("Only the machine that made the network can take an admin out.")
        if (dev in admins(plan)) setAdmin(dev, false)
        change { p -> withoutMember(p, dev); Unit }
    }

    /** A new network code (the other admins pick it up by themselves). */
    fun newCode(): String {
        val code = newCodeText()
        change(catch = false) { plan -> plan["code_n"] = plan["code_n"].asLong() + 1 }
        synchronized(lock) {
            val net = network() ?: throw PeerError("This phone isn't in a network any more.")
            net["code"] = code
            net["code_n"] = net["plan"].asMap()["code_n"].asLong()
            save("network.json", net)
        }
        events.changed()
        return code
    }

    /** (only the network's creator) Makes a machine an admin too, or not any more. */
    fun setAdmin(dev: String, on: Boolean) {
        val net = network() ?: throw PeerError("This phone isn't in a network.")
        if (!isCreator(net) || !isAdmin(net)) throw PeerError("Only the machine that made the network can choose its admins.")
        val plan = net["plan"].asMap()
        if (dev == plan["admin"]) throw PeerError("The machine that made the network is always its admin.")
        val m = members(plan)[dev]?.asMap() ?: throw PeerError("That machine isn't in the network.")
        if (on && m["key"] == null) throw PeerError("${m["name"].asStr("That machine")} needs to be switched on once with a newer Server Link first. Try again in a minute.")
        val cur = admins(plan).toSet() - plan["admin"].asStr()
        val want = if (on) cur + dev else cur - dev
        if (want == cur) return
        val old = plan["admins_grant"].asMap()
        val grant = linkedMapOf<String, Any?>("admins" to want.sorted(), "n" to old["n"].asLong() + 1)
        grant["sig"] = Crypto.sign(identity()["key"].asStr(), grantBody(plan, grant))
        change { p ->
            p["admins_grant"] = grant
            members(p)[p["admin"].asStr()].asMap().let { if (it["key"] == null) it["key"] = identity()["public"] }
        }
        if (!on) newCode()  // (the old code goes with the admin who knew it)
    }

    /** Everyone leaves (the signed "deleted" plan reaches the others). Only its creator. */
    fun deleteNetwork() {
        if (!isCreator()) throw PeerError("Only the machine that made the network can delete it.")
        change { plan ->
            plan["deleted"] = true
            plan["channels"] = linkedMapOf<String, Any?>()
            plan["suggestions"] = linkedMapOf<String, Any?>()
        }
        val net = network() ?: return
        val threads = members(net["plan"].asMap()).keys.filter { it != device }.map { did ->
            Thread {
                try {
                    call(did, "POST", "/net/plan", linkedMapOf("plan" to net["plan"], "signature" to net["signature"]), 5000)
                } catch (e: PeerError) {
                }
            }.apply { start() }
        }
        threads.forEach { it.join(6000) }
        forget("You deleted the network.")
    }

    // MCOS Messenger for the whole network (like messenger.py's admin side): every two machines
    // get a two-way "Messenger" text channel and a "Messenger files" channel.

    fun messengerOn(plan: Map<String, Any?> = plan()): Boolean = plan["network"].asMap()["messenger"] != false  // (on unless turned off)

    // The NAS (like nas.py's admin side): a two-way "NAS" files channel between every two
    // computers (not phones); each computer's person decides whether it takes part.

    fun nasOn(plan: Map<String, Any?> = plan()): Boolean = plan["network"].asMap()["nas"] != false

    private fun nasChanges(plan: Map<String, Any?>): Pair<List<Pair<String, String>>, List<String>> {
        val kept = members(plan).filter { it.value.asMap()["kind"] != "phone" }.keys.sorted()
        // (free places, see Spares, get none; one an older admin made stays)
        val pcs = kept.filter { !members(plan)[it].asMap()["spare"].asBool() }
        val have = HashSet<String>()
        val remove = mutableListOf<String>()
        for ((cid, v) in plan["channels"].asMap()) {
            val ch = v.asMap()
            if (!ch["nas"].asBool()) continue
            val pair = listOf(ch["a"].asStr(), ch["b"].asStr()).sorted()
            val key = pair.joinToString("|")
            if (!nasOn(plan) || pair[0] !in kept || pair[1] !in kept || key in have) remove.add(cid) else have.add(key)
        }
        val add = mutableListOf<Pair<String, String>>()
        if (nasOn(plan)) for (i in pcs.indices) for (j in i + 1 until pcs.size)
            if ("${pcs[i]}|${pcs[j]}" !in have) add.add(pcs[i] to pcs[j])
        return add to remove
    }

    fun nasSync(): Boolean {
        val net = network() ?: return false
        if (!isAdmin(net)) return false
        val (add, remove) = nasChanges(net["plan"].asMap())
        if (add.isEmpty() && remove.isEmpty()) return false
        change(catch = false) { plan ->
            val (a2, r2) = nasChanges(plan)
            val chans = plan["channels"].asMap()
            r2.forEach { chans.remove(it) }
            for ((a, b) in a2) chans[Crypto.nonce().take(10)] = linkedMapOf("type" to "files", "a" to a, "b" to b, "both" to true,
                "name" to "NAS", "nas" to true)
            plan["channels"] = chans
        }
        return true
    }

    fun setNas(on: Boolean) {
        change { plan -> plan["network"].asMap()["nas"] = on }
        nasSync()
    }

    private fun messengerChanges(plan: Map<String, Any?>): Pair<List<Triple<String, String, String>>, List<String>> {
        val ms = members(plan).keys.sorted()
        val have = HashSet<String>()
        val remove = mutableListOf<String>()
        for ((cid, v) in plan["channels"].asMap()) {
            val ch = v.asMap()
            if (!ch["messenger"].asBool()) continue
            val pair = listOf(ch["a"].asStr(), ch["b"].asStr()).sorted()
            val key = pair.joinToString("|") + "|" + ch["type"].asStr()
            if (!messengerOn(plan) || ch["a"].asStr() !in ms || ch["b"].asStr() !in ms || key in have) remove.add(cid) else have.add(key)
        }
        val add = mutableListOf<Triple<String, String, String>>()
        val spare = members(plan).filter { it.value.asMap()["spare"].asBool() }.keys
        if (messengerOn(plan)) for (i in ms.indices) for (j in i + 1 until ms.size) for (kind in listOf("text", "files"))
            if ("${ms[i]}|${ms[j]}|$kind" !in have && !(ms[i] in spare && ms[j] in spare)) add.add(Triple(kind, ms[i], ms[j]))
        return add to remove
    }

    /** (admin) Keeps Messenger's channels matching the network. */
    fun messengerSync(): Boolean {
        val net = network() ?: return false
        if (!isAdmin(net)) return false
        if (!net["plan"].asMap()["network"].asMap().containsKey("messenger")) {  // (older versions read none as "off")
            change(catch = false) { plan -> plan["network"].asMap().putIfAbsent("messenger", true) }
            return true
        }
        val (add, remove) = messengerChanges(net["plan"].asMap())
        if (add.isEmpty() && remove.isEmpty()) return false
        change(catch = false) { plan ->
            val (a2, r2) = messengerChanges(plan)
            val chans = plan["channels"].asMap()
            r2.forEach { chans.remove(it) }
            for ((kind, a, b) in a2) chans[Crypto.nonce().take(10)] = linkedMapOf("type" to kind, "a" to a, "b" to b, "both" to true,
                "name" to (if (kind == "text") "Messenger" else "Messenger files"), "messenger" to true)
            plan["channels"] = chans
        }
        return true
    }

    fun setMessenger(on: Boolean) {
        change { plan -> plan["network"].asMap()["messenger"] = on }
        messengerSync()
    }

    /** (admin) A machine answers Messenger with its AI (it needs Local AI: computers only). */
    fun setAiContact(dev: String, on: Boolean) = change { plan ->
        val m = members(plan)[dev]?.asMap() ?: throw PeerError("That machine isn't in the network.")
        m["ai_contact"] = on
    }

    /** An admin makes a server (nobody sits at it) the network's AI, or not: plan member "roles". */
    fun setRole(dev: String, role: String, on: Boolean) = change { plan ->
        val m = members(plan)[dev]?.asMap() ?: throw PeerError("That machine isn't in the network.")
        val roles = LinkedHashMap(m["roles"].asMap())
        roles[role] = on
        m["roles"] = roles
    }

    private val joinFails = mutableListOf<Long>()

    private fun answerJoin(inp: InputStream, out: OutputStream, head: Http.Head) {
        val net = network()
        if (!isAdmin(net)) return Http.respond(out, 409, mapOf("error" to "This machine isn't a network's admin."))
        if (!hasCode(net)) return Http.respond(out, 409, mapOf("error" to "This admin doesn't have the newest network code yet. Try again in a minute."))
        val data = try { Json.obj(String(Http.readBody(inp, head, 262144))) } catch (e: Exception) { linkedMapOf() }
        val now = System.currentTimeMillis()
        synchronized(joinFails) {
            joinFails.removeAll { now - it > 15 * 60_000L }
            if (joinFails.size >= 5) return Http.respond(out, 429, mapOf("error" to "The code was typed wrong too often. Wait 15 minutes, then try again."))
        }
        val pub = data["public_key"].asStr()
        val nonce = data["nonce"].asStr()
        val code = net!!["code"].asStr()
        val fp = Crypto.fingerprintPem(net["cert"].asStr())
        val proof = data["proof"].asStr()
        if (nonce.length < 16 || pub.isEmpty() || !java.security.MessageDigest.isEqual(proof.toByteArray(),
                Crypto.joinProof(code, fp, nonce, pub).toByteArray())) {
            synchronized(joinFails) { joinFails.add(now) }
            return Http.respond(out, 403, mapOf("error" to "That network code isn't right. Check it with the network's admin."))
        }
        val (cert, after) = try {
            admit(pub, data["name"].asStr(), data["kind"].asStr())
                ?: return Http.respond(out, 409, mapOf("error" to "This machine isn't a network's admin."))
        } catch (e: Exception) {
            return Http.respond(out, 400, mapOf("error" to "That machine's key can't be used."))
        }
        Http.respond(out, 200, linkedMapOf("ca" to after["ca"], "cert" to cert, "plan" to after["plan"], "signature" to after["signature"],
            "proof" to Crypto.adminProof(code, fp, nonce, cert)))
    }

    // ------------------------------------------------------------------ channels

    /** {id: channel + "other", "send", "receive"} of the channels that touch this phone. */
    fun myChannels(): Map<String, Map<String, Any?>> {
        val me = device
        val out = LinkedHashMap<String, Map<String, Any?>>()
        for ((cid, v) in plan()["channels"].asMap()) {
            val ch = v.asMap()
            val a = ch["a"].asStr()
            val b = ch["b"].asStr()
            if (me != a && me != b) continue
            val mineA = me == a
            out[cid] = LinkedHashMap(ch).apply {
                put("other", if (mineA) b else a)
                put("send", mineA || ch["both"].asBool())
                put("receive", !mineA || ch["both"].asBool())
            }
        }
        return out
    }

    fun whyNot(cid: String, direction: String, who: String? = null): String? {
        if (network() == null) return "This phone isn't in a network."
        val ch = myChannels()[cid] ?: return "That channel isn't there (any more)."
        if (!ch[direction].asBool()) return "That channel only goes the other way."
        if (ch["other"].asStr().isEmpty()) return "This channel isn't connected to another machine yet (the admin connects it)."
        if (who != null && who != ch["other"]) return "That machine isn't on this channel."
        if (ch["type"] !in listOf("text", "files", "video", "audio")) return "A phone doesn't take mouse & keyboard channels."
        return null
    }

    /** Contacts of MCOS Messenger: {device: {"name", "network_name", "text", "files"}}. */
    fun contacts(): Map<String, MutableMap<String, Any?>> {
        val renames = load("contacts.json") ?: linkedMapOf()
        val members = plan()["members"].asMap()
        val out = LinkedHashMap<String, MutableMap<String, Any?>>()
        for ((cid, ch) in myChannels()) {
            if (!ch["messenger"].asBool()) continue
            val other = ch["other"].asStr()
            if (other.isEmpty()) continue
            val claimed = Spares.claimedName(this, other)
            if (members[other].asMap()["spare"].asBool() && claimed == null) continue  // (a free place nobody took)
            val c = out.getOrPut(other) {
                val net = claimed ?: members[other].asMap()["name"].asStr("?")
                linkedMapOf("name" to renames[other].asStr(net), "network_name" to net,
                    "ai" to members[other].asMap()["ai_contact"].asBool())
            }
            c[if (ch["type"] == "text") "text" else "files"] = cid
        }
        return out
    }

    fun rename(device: String, name: String) = synchronized(lock) {
        val r = load("contacts.json") ?: linkedMapOf()
        if (name.isBlank()) r.remove(device) else r[device] = name.trim().take(60)
        save("contacts.json", r)
    }

    fun messages(): List<Map<String, Any?>> = (try {
        Json.parse(file("messages.json").readText()).asList()
    } catch (e: Exception) {
        emptyList()
    }).map { it.asMap() }

    fun addMessage(cid: String, who: String?, text: String, sent: Boolean, path: String? = null, waiting: Boolean = false): String {
        val id = Crypto.sha256hex((cid + text + System.nanoTime()).toByteArray()).take(12)
        val item = linkedMapOf<String, Any?>("id" to id, "channel" to cid, "from" to who, "text" to text, "sent" to sent,
            "time" to System.currentTimeMillis() / 1000.0)
        if (path != null) item["file"] = path
        if (waiting) item["waiting"] = true
        synchronized(lock) {
            val all = messages().toMutableList()
            all.add(item)
            save("messages.json", all.takeLast(5000))
        }
        events.message(item)
        return id
    }

    /** Why messages still wait (shown under them). */
    fun noteWaiting(ids: Set<String>, why: String) {
        if (ids.isEmpty() || why.isEmpty()) return
        var changed = false
        synchronized(lock) {
            val all = messages().map { m ->
                if (m["id"].asStr() in ids && m["waiting"] == true && m["why"] != why) {
                    changed = true
                    LinkedHashMap(m).apply { put("why", why) }
                } else m
            }
            if (changed) save("messages.json", all)
        }
        if (changed) events.changed()
    }

    // A message to a machine that's off (or while this phone is away from home) waits here
    // and goes once that machine can be reached, like a phone messenger.
    fun outbox(): List<Map<String, Any?>> = (try {
        Json.parse(file("outbox.json").readText()).asList()
    } catch (e: Exception) {
        emptyList()
    }).map { it.asMap() }

    /** Sends what waits (oldest first); called now and then. */
    fun flushOutbox() {
        val box = outbox()
        if (box.isEmpty()) return
        val left = mutableListOf<Map<String, Any?>>()
        val stuck = mutableSetOf<String>()
        val done = mutableMapOf<String, String>()
        for (item in box) {
            val cid = item["channel"].asStr()
            if (cid in stuck) { left.add(item); continue }
            if (myChannels()[cid] == null) { done[item["id"].asStr()] = "gone"; continue }
            try {
                sendNow(cid, item["text"].asStr())
                done[item["id"].asStr()] = "sent"
            } catch (e: Exception) {
                stuck.add(cid)
                left.add(item)
                noteWaiting(box.filter { it["channel"] == cid }.map { it["id"].asStr() }.toSet(), e.message ?: "")
            }
        }
        if (left.size == box.size) return
        synchronized(lock) {
            save("outbox.json", left)
            val all = messages().map { m ->
                val how = done[m["id"].asStr()] ?: return@map m
                LinkedHashMap(m).apply { remove("waiting"); remove("why"); if (how == "gone") put("failed", true) }
            }
            save("messages.json", all)
        }
        events.changed()
    }

    fun receivedDir(): File = File(settings()["received"].asStr(File(dir, "Received").path))

    // ------------------------------------------------------------------ sending

    // When this phone can't reach the other end of a channel (its firewall, its router) but it
    // can reach the phone, it comes and fetches: /net/state's "pull" lists the channels with
    // something waiting for it, and it opens POST /pull/ID, which waits here for a sender.
    private class Parked(val who: String, val sock: Socket) { @Volatile var taken = false }
    private val parked = HashMap<String, MutableList<Parked>>()
    private val wanted = HashMap<String, Double>()

    private fun nowS() = System.currentTimeMillis() / 1000.0

    private fun want(cid: String) = synchronized(parked) { wanted[cid] = nowS() }

    /** Channels with something waiting that this phone couldn't deliver itself. */
    fun wants(): List<String> = synchronized(parked) {
        wanted.entries.removeIf { nowS() - it.value > 600 }
        wanted.keys.sorted()
    }

    private fun takeParked(cid: String, who: String): Socket? = synchronized(parked) {
        val p = parked[cid]?.firstOrNull { it.who == who } ?: return null
        parked[cid]!!.remove(p)
        wanted.remove(cid)
        p.taken = true
        p.sock
    }

    private fun park(cid: String, who: String, sock: Socket) {
        val p = Parked(who, sock)
        synchronized(parked) { parked.getOrPut(cid) { mutableListOf() }.add(p) }
        val end = nowS() + 90
        while (!sock.isClosed) {
            if (!p.taken && nowS() > end) {
                synchronized(parked) { if (!p.taken) { parked[cid]?.remove(p); return } }
            }
            Thread.sleep(300)
        }
    }

    private fun pull(sock: Socket, inp: InputStream, out: OutputStream, head: Http.Head, who: String, cid: String) {
        if (!head.headers["upgrade"].equals("server-link-channel", true))
            return Http.respond(out, 400, mapOf("error" to "A channel needs \"Upgrade: server-link-channel\"."))
        val ch = myChannels()[cid]
        if (ch == null || ch["other"].asStr() != who || ch["send"] != true)
            return Http.respond(out, 409, mapOf("error" to "That channel doesn't send to that machine from here."))
        Http.readBody(inp, head)
        out.write("HTTP/1.1 101 Switching Protocols\r\nUpgrade: server-link-channel\r\nConnection: Upgrade\r\n\r\n".toByteArray())
        out.flush()
        sock.soTimeout = 0
        park(cid, who, sock)
    }

    private val pulling = HashSet<String>()

    /** Fetches what DID has for this phone but can't send (it can't reach the phone). */
    private fun startPulls(did: String, cids: Any?) {
        for (c in cids.asList()) {
            val cid = c.asStr()
            val ch = myChannels()[cid] ?: continue
            if (ch["other"].asStr() != did || ch["type"] !in listOf("text", "files")) continue
            if (whyNot(cid, "receive", did) != null) continue
            val key = "$did/$cid"
            if (!synchronized(pulling) { pulling.add(key) }) continue
            Thread {
                try { pullFrom(did, cid, ch["type"].asStr()) } catch (e: Exception) { }
                finally { synchronized(pulling) { pulling.remove(key) } }
            }.start()
        }
    }

    private fun pullFrom(did: String, cid: String, type: String) {
        val bonded = if (type == "files") bonded(did) else null
        for (dial in bonded?.let { b -> listOf<() -> Socket> { b } } ?: dials(did, 10000)) {
            val s = try { dial() } catch (e: Exception) { continue }
            s.use {
                s.outputStream.write(("POST /pull/$cid HTTP/1.1\r\nHost: server-link\r\nUpgrade: server-link-channel\r\n" +
                    "Connection: Upgrade\r\nContent-Length: 0\r\n" + myPort().entries.joinToString("") { "${it.key}: ${it.value}\r\n" } +
                    "\r\n").toByteArray())
                s.outputStream.flush()
                val inp = s.inputStream
                if (Http.readHead(inp).status != 101) return
                s.soTimeout = 0
                if (type == "text") receiveText(cid, did, inp) else receiveFiles(cid, did, inp)
            }
            return
        }
    }

    // ------------------------------------------------------------------ every way to a machine (Bond.kt, Ways.kt)

    private val badWays = HashMap<Way, Long>()

    private fun failed(w: Way) { synchronized(badWays) { badWays[w] = System.currentTimeMillis() } }

    private fun isBad(w: Way) = synchronized(badWays) { System.currentTimeMillis() - (badWays[w] ?: 0L) < 8000 }

    private fun portOf(d: String) = found()[d].asMap()["port"].asLong(PORT.toLong()).toInt()

    private fun direct(d: String): List<Way> {
        val said = peerState(d)["addrs"].asList().map { it.asList() }.filter { it.size == 2 }.associate { it[0].asStr() to it[1].asStr() }
        val known = if (said.isNotEmpty() && online(d)) said else said + found()[d].asMap()["addresses"].asList().associate { it.asStr() to "" }
        return Ways.direct(known, portOf(d), ::isBad)
    }

    /** Through another machine that has a connection to it this phone isn't on. */
    private fun through(d: String): List<Way> {
        val mine = Ways.adapters().map { Ways.network(it.ip, it.prefix) }
        val out = ArrayList<Way>()
        for (r in plan()["members"].asMap().keys) {
            if (r == device || r == d || !online(r)) continue
            for (net in peerState(r)["near"].asMap()[d].asList().map { it.asStr() }) {
                if (net in mine && !net.startsWith("169.254.")) continue
                for (w in direct(r)) out.add(w.copy(host = d, port = 0, net = net, via = r to w))
            }
        }
        return out.filter { !isBad(it) }
    }

    /** Best first. For the app too, which shows them. */
    fun ways(d: String): List<Way> {
        val near = direct(d)
        return near.ifEmpty { targets(d).take(1).map { (h, p) -> Way("", "", h, p, "", "") }.filter { !isBad(it) } } + through(d)
    }

    fun canBond(d: String) = peerState(d)["bond"].asLong() == 1L

    /** "USB cable + Wi-Fi" when files to that machine use more than one way or a cable, else "". */
    fun waysText(d: String): String {
        if (!canBond(d)) return ""
        val ways = ways(d)
        if (ways.size < 2 && ways.none { it.kind == "cable" }) return ""
        val names = mapOf("cable" to "USB cable", "wired" to "Ethernet", "wifi" to "Wi-Fi", "" to "network")
        return ways.map { w -> names[(w.via?.second ?: w).kind] + (w.via?.let { " through " + nameOf(it.first) } ?: "") }.distinct().joinToString(" + ")
    }

    private fun dialWay(d: String, w: Way, timeout: Int): SSLSocket {
        val via = w.via ?: return connect(d, w.host, w.port, timeout)
        val outer = dialWay(via.first, via.second, timeout)
        try {
            outer.outputStream.write(("POST /relay/$d HTTP/1.1\r\nHost: server-link\r\nUpgrade: server-link-relay\r\n" +
                "Connection: Upgrade\r\nX-Net: ${w.net}\r\nContent-Length: 0\r\n\r\n").toByteArray())
            outer.outputStream.flush()
            if (Http.readHead(outer.inputStream).status != 101) throw java.io.IOException("can't pass it on")
            // (encrypted for that machine: the one in the middle can't read it)
            return handshake(d, context().socketFactory.createSocket(outer, d, PORT, true) as SSLSocket, timeout)
        } catch (e: Exception) {
            outer.close()
            throw e
        }
    }

    /** Ways to try one after another: its addresses, then through a machine that has a cable to it. */
    private fun dials(d: String, timeout: Int): List<() -> Socket> =
        targets(d).map { (host, port) -> {
            connect(d, host, port, timeout).also { synchronized(good) { good[d] = host to port } }
        } } + through(d).map { w -> { try { dialWay(d, w, timeout) } catch (e: Exception) { failed(w); throw e } } }

    /** A stream to that machine's service over every way at once, or null (then one way has to do). */
    private fun bonded(d: String): Socket? {
        if (!canBond(d)) return null
        val sid = java.math.BigInteger(1, ByteArray(16).also { java.security.SecureRandom().nextBytes(it) }).toString(16).padStart(32, '0')
        fun leg(w: Way, how: String): SSLSocket {
            val s = dialWay(d, w, 10000)
            try {
                s.tcpNoDelay = true
                val extra = if (w.via != null) "" else myPort().entries.joinToString("") { "${it.key}: ${it.value}\r\n" }
                s.outputStream.write(("POST /bond/$sid HTTP/1.1\r\nHost: server-link\r\nUpgrade: server-link-bond\r\n" +
                    "Connection: Upgrade\r\nX-Bond: $how\r\n${extra}Content-Length: 0\r\n\r\n").toByteArray())
                s.outputStream.flush()
                if (Http.readHead(s.inputStream).status != 101) throw java.io.IOException("said no")
                return s
            } catch (e: Exception) {
                s.close()
                throw e
            }
        }
        for (w in ways(d)) {
            val s = try { leg(w, "new") } catch (e: Exception) { failed(w); continue }
            val b = Bond()
            val first = b.add(s, s.inputStream, w)!!
            Thread({ b.run(first) }, "server-link-leg").apply { isDaemon = true; start() }
            Thread({ keepLegs(b, d) { leg(it, "join") } }, "server-link-bond").apply { isDaemon = true; start() }
            return b.app
        }
        return null
    }

    /** Opens the other ways once there's enough to send, and ones that appear later (a cable plugged in). */
    private fun keepLegs(b: Bond, d: String, open: (Way) -> SSLSocket) {
        val begin = System.currentTimeMillis()
        val dialing = java.util.Collections.synchronizedSet(HashSet<Way>())
        while (!b.over) {
            if (b.moved <= Bond.EXTRA_AFTER && b.legs().isNotEmpty() && System.currentTimeMillis() - begin < 2000) {
                Thread.sleep(20)
                continue
            }
            val legs = b.legs()
            for (l in legs) if (Ways.gone(l.way as Way)) b.drop(l)
            val busy = legs.filter { !it.dead }.map { it.way as Way }.toMutableSet()
            busy.addAll(synchronized(dialing) { dialing.toList() })
            for (w in ways(d)) if (w !in busy && busy.size < Bond.MAX_LEGS) {
                busy.add(w)
                dialing.add(w)
                Thread {
                    try {
                        val s = open(w)
                        val l = b.add(s, s.inputStream, w)
                        dialing.remove(w)
                        if (l == null) s.close() else b.run(l)
                    } catch (e: Exception) {
                        failed(w)
                    } finally {
                        dialing.remove(w)
                    }
                }.apply { isDaemon = true; start() }
            }
            if (b.stranded() > Bond.GIVE_UP) b.fail(false)
            Thread.sleep(1000)
        }
    }

    private val bonds = HashMap<String, Bond>()

    /** POST /bond/SID on this phone: one leg of a stream, until it ends. */
    private fun bondLeg(sock: Socket, inp: InputStream, out: OutputStream, head: Http.Head, who: String, sid: String) {
        if (!head.headers["upgrade"].equals("server-link-bond", true) || !Regex("[0-9a-f]{32}").matches(sid))
            return Http.respond(out, 400, mapOf("error" to "This needs \"Upgrade: server-link-bond\"."))
        Http.readBody(inp, head)
        val key = "$who/$sid"
        var fresh = false
        val b = synchronized(bonds) {
            bonds[key] ?: if (head.headers["x-bond"] == "new" && bonds.keys.count { it.startsWith("$who/") } < 16)
                Bond().also { bonds[key] = it; fresh = true } else null
        } ?: return Http.respond(out, 409, mapOf("error" to "That transfer is over."))
        if (fresh) {
            Thread({
                try {
                    val i = BufferedInputStream(b.app.getInputStream())
                    val o = b.app.getOutputStream()
                    b.app.soTimeout = 30000
                    val h = Http.readHead(i)
                    if (h.path.startsWith("/chan/") || h.path.startsWith("/pull/") || h.path.startsWith("/own/files/")) route(b.app, i, o, h, who, network() ?: throw PeerError("left"))
                    else Http.respond(o, 404, mapOf("error" to "Not here."))
                } catch (e: Exception) {
                } finally {
                    b.app.close()
                }
            }, "server-link-inside").apply { isDaemon = true; start() }
            Thread({
                while (!b.over) {
                    Thread.sleep(1000)
                    if (b.stranded() > Bond.GIVE_UP + 5000) b.fail(false)
                }
                synchronized(bonds) { bonds.remove(key) }
            }, "server-link-bond").apply { isDaemon = true; start() }
        }
        out.write("HTTP/1.1 101 Switching Protocols\r\nUpgrade: server-link-bond\r\nConnection: Upgrade\r\n\r\n".toByteArray())
        out.flush()
        b.add(sock, inp, sock.inetAddress?.hostAddress ?: "")?.let { b.run(it) }
    }

    private fun openStream(other: String, cid: String): Socket {
        takeParked(cid, other)?.let { return it }
        var last: Exception? = null
        val bonded = if (myChannels()[cid]?.get("type") == "files") bonded(other) else null
        for (dial in (bonded?.let { b -> listOf<() -> Socket> { b } } ?: emptyList()) + dials(other, 10000)) {
            try {
                val s = dial()
                val out = s.outputStream
                out.write(("POST /chan/$cid HTTP/1.1\r\nHost: server-link\r\nUpgrade: server-link-channel\r\n" +
                    "Connection: Upgrade\r\nContent-Length: 0\r\n" + myPort().entries.joinToString("") { "${it.key}: ${it.value}\r\n" } +
                    "\r\n").toByteArray())
                out.flush()
                val head = Http.readHead(s.inputStream)
                if (head.status != 101) {
                    val body = Http.readBody(s.inputStream, head)
                    s.close()
                    throw PeerError(errorText(body, "${nameOf(other)} said no (${head.status})."))
                }
                s.soTimeout = 0
                return s
            } catch (e: PeerError) {
                throw e
            } catch (e: Exception) {
                last = e
            }
        }
        want(cid)  // (it fetches it when it can reach this phone)
        Thread.sleep(200)
        takeParked(cid, other)?.let { return it }
        throw PeerError("${nameOf(other)} can't be reached right now. Check that it's switched on and on this network.")
    }

    // ------------------------------------------------------------------ the network's connected AI

    /** The network's computers that are a connected AI, best first: id, name, ready, problem, specs.
     *  Computers this phone hasn't heard from lately are asked now. */
    fun networkAis(): List<Map<String, Any?>> {
        val ids = plan()["members"].asMap().filter { (id, m) -> id != device && m.asMap()["kind"] != "phone" && m.asMap()["spare"] != true }.keys
        val asking = ids.filter { !online(it) || peerState(it).isEmpty() }.map { did ->
            Thread {
                try { heardFrom(did, call(did, "GET", "/net/state", null, 4000)) } catch (e: PeerError) { }
            }.apply { isDaemon = true; start() }
        }
        val end = System.currentTimeMillis() + 6000
        for (t in asking) t.join(maxOf(1, end - System.currentTimeMillis()))
        return ids.filter { online(it) }.mapNotNull { did ->
            val ai = peerState(did)["ai"].asMap()
            if (!ai["on"].asBool()) null else linkedMapOf<String, Any?>("id" to did, "name" to nameOf(did),
                "ready" to ai["ready"].asBool(), "problem" to ai["problem"].asStr(), "specs" to ai["specs"].asMap())
        }.sortedByDescending { ai ->
            val vram = ai["specs"].asMap()["gpus"].asList().maxOfOrNull { it.asMap()["vram"].asLong() } ?: 0L
            (if (ai["ready"] == true) 1L shl 60 else 0L) + vram
        }
    }

    /** An encrypted stream to that computer's AI runner; exactly one HTTP call goes through it. */
    fun openAi(other: String): Socket {
        for ((host, port) in targets(other)) {
            var s: Socket? = null
            try {
                s = connect(other, host, port, 15000)
                s.tcpNoDelay = true  // (the question goes out at once, not up to 40 ms later)
                val out = s.outputStream
                out.write(("POST /ai HTTP/1.1\r\nHost: server-link\r\nUpgrade: server-link-ai\r\n" +
                    "Connection: Upgrade\r\nContent-Length: 0\r\n" + myPort().entries.joinToString("") { "${it.key}: ${it.value}\r\n" } +
                    "\r\n").toByteArray())
                out.flush()
                val head = Http.readHead(s.inputStream)
                if (head.status != 101)
                    throw PeerError(errorText(Http.readBody(s.inputStream, head), "${nameOf(other)}'s AI said no (${head.status})."))
                synchronized(good) { good[other] = host to port }
                s.soTimeout = 0
                return s
            } catch (e: PeerError) {
                s?.close()
                throw e
            } catch (e: Exception) {
                s?.close()
            }
        }
        throw PeerError("${nameOf(other)} can't be reached right now. Check that it's switched on and on this network.")
    }

    /** Sends now ("sent"), or keeps it for when the other machine can be reached ("waiting"). */
    fun sendText(cid: String, text: String): String {
        val t = text.trim().take(20000)
        if (t.isEmpty()) return "sent"
        whyNot(cid, "send")?.let { throw PeerError(it) }
        try {
            sendNow(cid, t)
        } catch (e: PeerError) {
            val id = addMessage(cid, null, t, true, waiting = true)
            synchronized(lock) { save("outbox.json", outbox() + linkedMapOf<String, Any?>("id" to id, "channel" to cid, "text" to t)) }
            noteWaiting(setOf(id), e.message ?: "")
            return "waiting"
        }
        addMessage(cid, null, t, true)
        return "sent"
    }

    private fun sendNow(cid: String, t: String) {
        whyNot(cid, "send")?.let { throw PeerError(it) }
        val other = myChannels()[cid]!!["other"].asStr()
        try {
            openStream(other, cid).use { s ->
                s.outputStream.write((Json.dumps(linkedMapOf("text" to t)) + "\n").toByteArray())
                s.outputStream.flush()
            }
        } catch (e: java.io.IOException) {
            throw PeerError("Couldn't reach it.")
        }
    }

    /** Sends files: (name, size, stream) each. */
    fun sendFiles(cid: String, files: List<Triple<String, Long, () -> InputStream>>, progress: (String) -> Unit = {}) {
        whyNot(cid, "send")?.let { throw PeerError(it) }
        val other = myChannels()[cid]!!["other"].asStr()
        openStream(other, cid).use { s ->
            val out = s.outputStream
            for ((fname, size, open) in files) {
                out.write((Json.dumps(linkedMapOf("file" to fname, "size" to size)) + "\n").toByteArray())
                var left = size
                open().use { inp ->
                    val buf = ByteArray(BLOCK)
                    while (left > 0) {
                        val n = inp.read(buf, 0, minOf(buf.size.toLong(), left).toInt())
                        if (n < 0) throw PeerError("$fname got shorter while it was sent.")
                        out.write(buf, 0, n)
                        left -= n
                    }
                }
                out.flush()
                addMessage(cid, null, fname, true)
                progress(fname)
            }
        }
    }

    // ------------------------------------------------------------------ talking to the others

    private fun context() = network()?.let { Crypto.memberContext(it["cert"].asStr(), identity()["key"].asStr(), it["ca"].asStr()) }
        ?: throw PeerError("This phone isn't in a network.")

    private fun connect(device: String, host: String, port: Int, timeout: Int): SSLSocket {
        val s = context().socketFactory.createSocket() as SSLSocket
        try {
            s.connect(InetSocketAddress(host, port), 3000)
            return handshake(device, s, timeout)
        } catch (e: Exception) {
            s.close()
            throw e
        }
    }

    private fun handshake(device: String, s: SSLSocket, timeout: Int): SSLSocket {
        try {
            s.soTimeout = timeout
            Crypto.tls13Only(s)
            s.startHandshake()
            Crypto.checkAes256(s)
            if (Crypto.peerDevice(s) != device) throw PeerError("Another machine of the network answered at that address.")
            return s
        } catch (e: Exception) {
            s.close()
            throw e
        }
    }

    fun call(device: String, method: String, path: String, data: Any?, timeout: Int = 15000): MutableMap<String, Any?> {
        var lastPeer: PeerError? = null
        for (dial in dials(device, timeout)) {
            val r = try {
                dial().use {
                    Http.request(it, method, path, data?.let { d -> Json.dumps(d).toByteArray() }, myPort())
                }
            } catch (e: PeerError) {
                lastPeer = e
                continue
            } catch (e: Exception) {
                continue
            }
            if (r.status >= 400) throw PeerError(errorText(r.body, "${nameOf(device)} answered with an error (${r.status})."))
            return try { if (r.body.isEmpty()) linkedMapOf() else Json.obj(String(r.body)) } catch (e: Exception) {
                throw PeerError("The answer was garbled. Try again.")
            }
        }
        throw lastPeer ?: PeerError("${nameOf(device)} can't be reached right now. Check that it's switched on and on this network.")
    }

    // ------------------------------------------------------------------ the NAS's files (on a NAS computer)

    /** The NAS computers that are on (they said so lately), the ones heard from most recently first. */
    fun nasSources(): List<String> = plan()["members"].asMap().keys.filter { d ->
        d != device && online(d) && peerState(d)["nas"] == true
    }

    private fun <T> onNas(fn: (String) -> T): T {
        var last: Exception? = null
        for (d in nasSources()) {
            try { return fn(d) } catch (e: PeerError) { last = e }
        }
        throw last ?: PeerError("No NAS computer is on right now. Switch one on, or make a computer a NAS in Server Link there.")
    }

    private fun q(path: String) = "path=" + java.net.URLEncoder.encode(path, "UTF-8").replace("+", "%20")

    /** What's in a NAS folder: {"path", "entries": [{"name", "dir", "size", "time"}]}. */
    fun nasList(path: String): Map<String, Any?> = onNas { d -> call(d, "GET", "/nas/list?${q(path)}", null, 20000) }

    fun nasDelete(path: String) { onNas { d -> call(d, "POST", "/nas/delete", mapOf("path" to path)) } }

    fun nasMkdir(path: String) { onNas { d -> call(d, "POST", "/nas/mkdir", mapOf("path" to path)) } }

    private fun <T> nasRaw(d: String, head: String, body: ((OutputStream) -> Unit)?, answer: (Http.Head, InputStream) -> T): T =
        raw(d, head, 30000, head.contains(" /nas/file"), body) { h, inp ->
            if (h.status >= 400) throw PeerError(errorText(Http.readBody(inp, h), "The NAS said no (${h.status})."))
            answer(h, inp)
        }

    /** A raw request to another machine: the head is sent, then body(out), then the answer comes back to answer(head, input).
     * bulk: over every way there at once (Bond.kt). */
    internal fun <T> raw(d: String, head: String, timeout: Int, bulk: Boolean, body: ((OutputStream) -> Unit)?, answer: (Http.Head, InputStream) -> T): T {
        var lastPeer: PeerError? = null
        val bonded = if (bulk) bonded(d) else null
        for (dial in bonded?.let { b -> listOf<() -> Socket> { b } } ?: dials(d, timeout)) {
            val s = try { dial().also { it.soTimeout = timeout } } catch (e: PeerError) { lastPeer = e; continue } catch (e: Exception) { continue }
            s.use {
                val out = java.io.BufferedOutputStream(it.getOutputStream(), 65536)
                val extra = myPort().entries.joinToString("") { (k, v) -> "$k: $v\r\n" }
                out.write((head + "Host: server-link\r\nConnection: close\r\n$extra\r\n").toByteArray())
                body?.invoke(out)
                out.flush()
                val inp = java.io.BufferedInputStream(it.getInputStream(), 65536)
                return try { answer(Http.readHead(inp), inp) } catch (e: java.io.IOException) {
                    throw PeerError("The connection to ${nameOf(d)} was lost. Try again.")
                }
            }
        }
        throw lastPeer ?: PeerError("${nameOf(d)} can't be reached right now. Check that it's switched on and on this network.")
    }

    /** A two-way connection to PATH of another machine after "101 Switching Protocols" (a call). REFUSED(status, why) must throw. */
    internal fun upgrade(d: String, path: String, protocol: String, extra: String, refused: (Int, String) -> Nothing): Pair<Socket, InputStream> {
        for (dial in dials(d, 10000)) {
            val s = try { dial() } catch (e: Exception) { continue }
            try {
                s.outputStream.write(("POST $path HTTP/1.1\r\nHost: server-link\r\nUpgrade: $protocol\r\nConnection: Upgrade\r\n" +
                    "Content-Length: 0\r\n$extra" + myPort().entries.joinToString("") { "${it.key}: ${it.value}\r\n" } + "\r\n").toByteArray())
                s.outputStream.flush()
                val inp = BufferedInputStream(s.inputStream)
                val h = Http.readHead(inp)
                if (h.status == 101) return s to inp
                val why = errorText(Http.readBody(inp, h), "${nameOf(d)} said no (${h.status}).")
                s.close()
                refused(h.status, why)
            } catch (e: java.io.IOException) {
                s.close()
            }
        }
        throw PeerError("${nameOf(d)} can't be reached right now. Check that it's switched on and on this network.")
    }

    /** Copies the NAS file PATH into OUT; progress(bytes so far, all bytes). */
    fun nasDownload(path: String, out: OutputStream, progress: (Long, Long) -> Unit = { _, _ -> }) = onNas { d ->
        nasRaw(d, "GET /nas/file?${q(path)} HTTP/1.1\r\n", null) { h, inp ->
            val total = h.headers["content-length"]?.toLongOrNull() ?: -1L
            val buf = ByteArray(65536)
            var done = 0L
            while (total < 0 || done < total) {
                val r = inp.read(buf, 0, if (total < 0) buf.size else minOf(buf.size.toLong(), total - done).toInt())
                if (r < 0) break
                out.write(buf, 0, r)
                done += r
                progress(done, total)
            }
            if (total >= 0 && done < total) throw PeerError("The file didn't arrive whole. Try again.")
        }
    }

    /** Puts SIZE bytes from open() into the NAS as PATH. */
    fun nasUpload(path: String, size: Long, open: () -> InputStream) = onNas { d ->
        nasRaw(d, "PUT /nas/file?${q(path)} HTTP/1.1\r\nContent-Length: $size\r\n", { out ->
            open().use { it.copyTo(out, 65536) }
        }) { h, inp -> Http.readBody(inp, h) }
    }

    /** Tells the others where this phone answers (their discovery may not see phones). */
    private fun myPort(): Map<String, String> = if (server != null) mapOf("X-Server-Link-Port" to port.toString()) else emptyMap()

    private fun errorText(raw: ByteArray, fallback: String) = try {
        Json.obj(String(raw))["error"].asStr(fallback)
    } catch (e: Exception) {
        fallback
    }

    // ------------------------------------------------------------------ answering the others

    fun props(): Map<String, Any?> {
        val plan = plan()
        return linkedMapOf("name" to (plan["members"].asMap()[device].asMap()["name"] as? String ?: name), "kind" to KIND,
            "net" to plan["network"].asMap()["id"].asStr(), "netname" to plan["network"].asMap()["name"].asStr(),
            "admin" to (if (hasCode()) "1" else ""), "v" to VERSION)
    }

    /** Starts answering on the first free port from 47820. */
    fun serve(firstPort: Int = PORT) {
        stopped = false
        var last: Exception? = null
        for (p in firstPort until firstPort + 20) {
            try {
                val ctx = network()?.let { Crypto.answerContext(it["cert"].asStr(), identity()["key"].asStr(), it["ca"].asStr()) }
                val ss = if (ctx != null) (ctx.serverSocketFactory.createServerSocket() as SSLServerSocket).apply {
                    wantClientAuth = true
                    Crypto.tls13Only(this)
                } else ServerSocket()
                ss.reuseAddress = true
                ss.bind(InetSocketAddress(p))
                server = ss
                port = p
                Thread({ acceptLoop(ss) }, "server-link-accept").apply { isDaemon = true; start() }
                return
            } catch (e: Exception) {
                last = e
            }
        }
        throw PeerError("No free port for Server Link: ${last?.message}")
    }

    /** After joining or leaving: answer with the network's certificate (or none). */
    fun restartServer() {
        val p = port
        stop()
        serve(p)
    }

    fun stop() {
        stopped = true
        try { server?.close() } catch (e: Exception) {}
        server = null
    }

    /** Answering the other machines now? */
    fun serving(): Boolean = server?.isClosed == false

    private fun acceptLoop(ss: ServerSocket) {
        while (!stopped && !ss.isClosed) {
            val s = try { ss.accept() } catch (e: Exception) { break }
            Thread({ handle(s) }, "server-link-peer").apply { isDaemon = true; start() }
        }
    }

    private fun handle(sock: Socket) {
        try {
            sock.soTimeout = 30000
            if (sock is SSLSocket) {
                sock.startHandshake()
                Crypto.checkAes256(sock)
            }
            val inp = BufferedInputStream(sock.getInputStream())
            val out = sock.getOutputStream()
            val head = Http.readHead(inp)
            val path = head.path.substringBefore('?')
            if (head.method == "GET" && path == "/net/hello")
                return Http.respond(out, 200, LinkedHashMap(props()).apply { put("app", "server-link"); put("device", device) })
            if (path == "/net/join") return if (head.method == "POST") answerJoin(inp, out, head)
                else Http.respond(out, 405, mapOf("error" to "Joining is a POST."))
            if (path == "/net/ask" && head.method == "POST") {
                val fp = network()?.let { Crypto.fingerprintPem(it["cert"].asStr()) } ?: ""
                return answerAskRequest(inp, out, head, fp, sock.inetAddress?.hostAddress ?: "")
            }
            if (path == "/net/ask/answer" && head.method == "POST") return askAnswerRequest(inp, out, head)
            if (path == "/net/spare" && head.method == "POST") {
                val cur = network() ?: return Http.respond(out, 409, mapOf("error" to "This machine isn't in a network."))
                val free = Spares.of(cur["plan"].asMap()).filter { Spares.claimedName(this, it.asMap()["device"].asStr()) == null }
                return Http.respond(out, 200, linkedMapOf("ca" to cur["ca"], "spares" to free))
            }
            val net = network()
            val who = if (net == null) null else (sock as? SSLSocket)?.let { Crypto.memberOf(it, net["ca"].asStr()) }
            if (who != null) heardFrom(who)
            if (net != null && who != null && head.method == "GET" && path == "/net/plan")  // (also to one taken out while away)
                return Http.respond(out, 200, linkedMapOf("plan" to net["plan"], "signature" to net["signature"]))
            if (net == null || who == null || who !in net["plan"].asMap()["members"].asMap())
                return Http.respond(out, 401, mapOf("error" to "This machine isn't (or isn't anymore) in this network."))
            if (head.method == "POST" && path.startsWith("/bond/")) return bondLeg(sock, inp, out, head, who, path.removePrefix("/bond/"))
            route(sock, inp, out, head, who, net)
        } catch (e: Exception) {
        } finally {
            try { sock.close() } catch (e: Exception) {}
        }
    }

    /** What a member asks (over its own connection, or inside a bond). */
    private fun route(sock: Socket, inp: InputStream, out: OutputStream, head: Http.Head, who: String, net: Map<String, Any?>) {
            val path = head.path.substringBefore('?')
            when {
                head.method == "GET" && path == "/net/plan" ->
                    Http.respond(out, 200, linkedMapOf("plan" to net["plan"], "signature" to net["signature"]))
                head.method == "POST" && path == "/net/plan" -> {
                    val data = Json.obj(String(Http.readBody(inp, head, 4 shl 20)))
                    Http.respond(out, 200, mapOf("taken" to adopt(data["plan"].asMap(), data["signature"].asStr())))
                }
                head.method == "GET" && path == "/net/state" -> {
                    val o = order(net["plan"].asMap(), net["signature"].asStr())
                    val st = linkedMapOf<String, Any?>("device" to device, "version" to net["plan"].asMap()["version"],
                        "order" to listOf(o.first, o.second, o.third), "app_version" to VERSION, "kind" to KIND,
                        "suggestion" to "none", "auto_accept" to false, "nas" to false)
                    Spares.myClaim(this)?.let { st["claim"] = it }
                    st["pull"] = wants().filter { myChannels()[it]?.get("other") == who }
                    calls.wants(who)?.let { st["call"] = it }
                    st["bond"] = 1
                    st["addrs"] = Ways.adapters().map { listOf(it.ip, it.kind) }
                    Http.respond(out, 200, st)
                }
                head.method == "POST" && path == "/net/leave" -> {
                    if (!isAdmin(net)) Http.respond(out, 403, mapOf("error" to "Only the network's admins can take a machine out."))
                    else {
                        change { p -> withoutMember(p, who); Unit }
                        Http.respond(out, 200, mapOf("ok" to true))
                    }
                }
                head.method == "POST" && path == "/net/keys" -> {
                    if (who !in admins(net["plan"].asMap()) || !isAdmin(net))
                        Http.respond(out, 403, mapOf("error" to "Only the network's admins get its keys."))
                    else Http.respond(out, 200, linkedMapOf("ca_key" to net["ca_key"], "code" to net["code"], "code_n" to net["code_n"].asLong()))
                }
                head.method == "POST" && path == "/net/key" -> {
                    val data = Json.obj(String(Http.readBody(inp, head, 262144)))
                    val key = data["key"].asStr()
                    val ok = try { Crypto.publicKey(key); true } catch (e: Exception) { false }
                    when {
                        !isAdmin(net) -> Http.respond(out, 403, mapOf("error" to "Only the network's admins add keys."))
                        !ok -> Http.respond(out, 400, mapOf("error" to "That isn't a key."))
                        Crypto.deviceId(key) != who -> Http.respond(out, 403, mapOf("error" to "That key isn't this machine's."))
                        else -> {
                            if (members(net["plan"].asMap())[who].asMap()["key"] == null)
                                change(catch = false) { p -> members(p)[who].asMap()["key"] = key }
                            Http.respond(out, 200, mapOf("ok" to true))
                        }
                    }
                }
                head.method == "GET" && path == "/net/setup" ->
                    Http.respond(out, 200, linkedMapOf("setup" to linkedMapOf("nodes" to linkedMapOf<String, Any?>(), "links" to listOf<Any?>()),
                        "locks" to listOf<Any?>(), "phone" to true))
                head.method == "POST" && path.startsWith("/chan/") -> channel(sock, inp, out, head, who, path.removePrefix("/chan/"))
                head.method == "POST" && path.startsWith("/pull/") -> pull(sock, inp, out, head, who, path.removePrefix("/pull/"))
                path.startsWith("/own/") -> own.serve(sock, inp, out, head, who)
                head.method == "POST" && (path == "/call" || path.startsWith("/callback/")) -> calls.serve(sock, inp, out, head, who)
                else -> Http.respond(out, 404, mapOf("error" to "A phone doesn't answer that."))
            }
    }

    private fun channel(sock: Socket, inp: InputStream, out: OutputStream, head: Http.Head, who: String, cid: String) {
        if (!head.headers["upgrade"].equals("server-link-channel", true))
            return Http.respond(out, 400, mapOf("error" to "A channel needs \"Upgrade: server-link-channel\"."))
        whyNot(cid, "receive", who)?.let { return Http.respond(out, 409, mapOf("error" to it)) }
        if (myChannels()[cid]!!["type"] in listOf("video", "audio") && synchronized(live) { live[cid] } == null)
            return Http.respond(out, 409, mapOf("error" to "Nothing on that phone is showing or playing this channel right now."))
        out.write("HTTP/1.1 101 Switching Protocols\r\nUpgrade: server-link-channel\r\nConnection: Upgrade\r\n\r\n".toByteArray())
        out.flush()
        sock.soTimeout = 0
        val type = myChannels()[cid]!!["type"]
        when (type) {
            "text" -> receiveText(cid, who, inp)
            "files" -> receiveFiles(cid, who, inp)
            else -> {
                val sink = synchronized(live) { live[cid] } ?: return
                try { sink(inp) } catch (e: Exception) { }
            }
        }
    }

    // ------------------------------------------------------------------ live video and sound
    // A live channel only flows while something on the phone shows or plays it (the app's
    // live screen): what arrives goes to that, as MPEG-TS (H.264 video / Opus sound).
    private val live = HashMap<String, (InputStream) -> Unit>()

    /** Starts taking what arrives on live channel CID (null stops it). */
    fun liveSink(cid: String, sink: ((InputStream) -> Unit)?) = synchronized(live) {
        if (sink == null) live.remove(cid) else live[cid] = sink
    }

    /** A stream into live channel CID (to write MPEG-TS into); close it to stop. */
    fun openLive(cid: String): OutputStream {
        whyNot(cid, "send")?.let { throw PeerError(it) }
        val ch = myChannels()[cid]!!
        if (ch["type"] !in listOf("video", "audio")) throw PeerError("That isn't a live channel.")
        val s = openStream(ch["other"].asStr(), cid)
        s.tcpNoDelay = true
        return java.io.BufferedOutputStream(s.outputStream, 64 * 1024).let { b ->
            object : java.io.FilterOutputStream(b) {
                override fun write(b: ByteArray, off: Int, len: Int) = out.write(b, off, len)
                override fun close() { try { super.close() } finally { s.close() } }
            }
        }
    }

    private fun readLine(inp: InputStream, max: Int = 1 shl 20): String? {
        val b = ByteArrayOutputStream()
        while (true) {
            val c = inp.read()
            if (c < 0) return if (b.size() > 0) b.toString("UTF-8") else null
            if (c == '\n'.code) return b.toString("UTF-8")
            if (b.size() < max) b.write(c)
        }
    }

    private fun receiveText(cid: String, who: String, inp: InputStream) {
        while (true) {
            val line = readLine(inp) ?: return
            val text = try { Json.obj(line)["text"].asStr().trim() } catch (e: Exception) { continue }
            if (text.isNotEmpty()) addMessage(cid, who, text.take(20000), false)
        }
    }

    private fun receiveFiles(cid: String, who: String, inp: InputStream) {
        while (true) {
            val line = readLine(inp, 65536) ?: return
            val head = try { Json.obj(line) } catch (e: Exception) { return }
            val fname = safeName(head["file"].asStr("file").replace('\\', '/').substringAfterLast('/'))
            var left = head["size"].asLong()
            val folder = File(receivedDir(), safeName(nameOf(who), "machine")).apply { mkdirs() }
            val target = freeName(File(folder, fname))
            val part = File(target.path + ".part")
            var ok = false
            try {
                part.outputStream().use { f ->
                    val buf = ByteArray(BLOCK)
                    while (left > 0) {
                        val n = inp.read(buf, 0, minOf(buf.size.toLong(), left).toInt())
                        if (n < 0) break
                        f.write(buf, 0, n)
                        left -= n
                    }
                }
                ok = left == 0L
            } finally {
                if (ok && part.renameTo(target)) addMessage(cid, who, fname, false, target.path)
                else part.delete()
            }
            if (!ok) return
        }
    }

    private fun freeName(f: File): File {
        var n = 1
        var cur = f
        val base = f.nameWithoutExtension
        val ext = if (f.extension.isEmpty()) "" else "." + f.extension
        while (cur.exists() || File(cur.path + ".part").exists()) {
            n++
            cur = File(f.parentFile, "$base ($n)$ext")
        }
        return cur
    }
}
