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
 * Server Link on a phone: a member of a network (never its admin). It joins with the network
 * code, keeps the signed plan the same as everyone (checking every signature like the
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
    }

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
        val addrs = (listOf(address) + old["addresses"].asList().map { it.asStr() }).filter { it.isNotEmpty() }.distinct().take(4)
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
        val out = f["addresses"].asList().map { it.asStr() to f["port"].asLong(PORT.toLong()).toInt() }.toMutableList()
        synchronized(good) { good[device] }?.let { out.remove(it); out.add(0, it) }
        return out.distinct()
    }

    fun nameOf(device: String?): String =
        plan()["members"].asMap()[device].asMap()["name"].asStr("That machine")

    // ------------------------------------------------------------------ joining and leaving

    /** Joins the network whose admin is at host:port. Returns the network's name. */
    fun join(host: String, port: Int, codeTyped: String): String {
        val code = codeTyped.uppercase().filter { it.isLetterOrDigit() }
        if (code.length != 10 || code.any { it !in "23456789ABCDEFGHJKLMNPQRSTUVWXYZ" })
            throw PeerError("The network code is 10 letters and numbers, like K7QM2-XPA9D. The admin finds it in Server Link.")
        if (network() != null) throw PeerError("This phone is already in a network. Leave it first.")
        val id = identity()
        val pub = id["public"].asStr()
        val nonce = Crypto.nonce()
        val (status, raw, fp) = try {
            val s = Crypto.openContext().socketFactory.createSocket() as SSLSocket
            s.connect(InetSocketAddress(host, port), 5000)
            s.soTimeout = 20000
            Crypto.tls13Only(s)
            s.startHandshake()
            val fp = Crypto.peerFingerprint(s)
            val body = Json.dumps(linkedMapOf("name" to name, "kind" to KIND, "public_key" to pub, "nonce" to nonce,
                "proof" to Crypto.joinProof(code, fp, nonce, pub)))
            s.use {
                val r = Http.request(it, "POST", "/net/join", body.toByteArray())
                Triple(r.status, r.body, fp)
            }
        } catch (e: java.io.IOException) {
            throw PeerError("The network's admin computer didn't answer. It has to be switched on for someone to join.")
        }
        if (status != 200) throw PeerError(errorText(raw, "The admin's computer said no. Try again."))
        val answer = try { Json.obj(String(raw)) } catch (e: Exception) { throw PeerError("The answer was garbled. Try again.") }
        val cert = answer["cert"].asStr()
        if (cert.isEmpty() || answer["proof"].asStr() != Crypto.adminProof(code, fp, nonce, cert))
            throw PeerError("The computer that answered isn't the network's admin. Nothing was joined.")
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

    fun leave() {
        val plan = plan()
        for (admin in admins(plan)) {
            if (admin == device) continue
            try {
                call(admin, "POST", "/net/leave", null, 6000)
                break
            } catch (e: PeerError) {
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
                save("network.json", net)
            }
        }
        if (gone) forget(if (plan["deleted"].asBool()) "The network was deleted by its admin." else "The admin took this phone out of the network.")
        else events.changed()
        return true
    }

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
                val o = got["order"].asList()
                val theirs = when (o.size) {
                    3 -> Triple(o[0].asLong(), o[1].asLong(), o[2].asStr())
                    2 -> Triple(0L, o[0].asLong(), o[1].asStr())
                    else -> Triple(0L, got["version"].asLong(), "")
                }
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
        keepKey()
        flushOutbox()
    }

    /** Puts this phone's public key in the plan (older networks didn't take it when joining). */
    private fun keepKey() {
        val plan = plan()
        if (plan["members"].asMap()[device].asMap()["key"] != null) return
        for (admin in admins(plan)) {
            try {
                call(admin, "POST", "/net/key", linkedMapOf("key" to identity()["public"]), 6000)
                return
            } catch (e: PeerError) {
            }
        }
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
            val c = out.getOrPut(other) {
                val net = members[other].asMap()["name"].asStr("?")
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
            }
        }
        if (left.size == box.size) return
        synchronized(lock) {
            save("outbox.json", left)
            val all = messages().map { m ->
                val how = done[m["id"].asStr()] ?: return@map m
                LinkedHashMap(m).apply { remove("waiting"); if (how == "gone") put("failed", true) }
            }
            save("messages.json", all)
        }
        events.changed()
    }

    fun receivedDir(): File = File(settings()["received"].asStr(File(dir, "Received").path))

    // ------------------------------------------------------------------ sending

    private fun openStream(other: String, cid: String): SSLSocket {
        var last: Exception? = null
        for ((host, port) in targets(other)) {
            try {
                val s = connect(other, host, port, 10000)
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
                synchronized(good) { good[other] = host to port }
                s.soTimeout = 0
                return s
            } catch (e: PeerError) {
                throw e
            } catch (e: Exception) {
                last = e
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
            s.soTimeout = timeout
            Crypto.tls13Only(s)
            s.startHandshake()
            if (Crypto.peerDevice(s) != device) throw PeerError("Another machine of the network answered at that address.")
            return s
        } catch (e: Exception) {
            s.close()
            throw e
        }
    }

    fun call(device: String, method: String, path: String, data: Any?, timeout: Int = 15000): MutableMap<String, Any?> {
        var lastPeer: PeerError? = null
        for ((host, port) in targets(device)) {
            val r = try {
                connect(device, host, port, timeout).use {
                    Http.request(it, method, path, data?.let { d -> Json.dumps(d).toByteArray() }, myPort())
                }
            } catch (e: PeerError) {
                lastPeer = e
                continue
            } catch (e: Exception) {
                continue
            }
            synchronized(good) { good[device] = host to port }
            if (r.status >= 400) throw PeerError(errorText(r.body, "${nameOf(device)} answered with an error (${r.status})."))
            return try { if (r.body.isEmpty()) linkedMapOf() else Json.obj(String(r.body)) } catch (e: Exception) {
                throw PeerError("The answer was garbled. Try again.")
            }
        }
        throw lastPeer ?: PeerError("${nameOf(device)} can't be reached right now. Check that it's switched on and on this network.")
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
            "admin" to "", "v" to VERSION)
    }

    /** Starts answering on the first free port from 47820. */
    fun serve(firstPort: Int = PORT) {
        stopped = false
        var last: Exception? = null
        for (p in firstPort until firstPort + 20) {
            try {
                val ctx = network()?.let { context() }
                val ss = if (ctx != null) (ctx.serverSocketFactory.createServerSocket() as SSLServerSocket).apply {
                    wantClientAuth = true
                    if (supportedProtocols.contains("TLSv1.3")) enabledProtocols = arrayOf("TLSv1.3")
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

    private fun acceptLoop(ss: ServerSocket) {
        while (!stopped && !ss.isClosed) {
            val s = try { ss.accept() } catch (e: Exception) { break }
            Thread({ handle(s) }, "server-link-peer").apply { isDaemon = true; start() }
        }
    }

    private fun handle(sock: Socket) {
        try {
            sock.soTimeout = 30000
            val inp = BufferedInputStream(sock.getInputStream())
            val out = sock.getOutputStream()
            val head = Http.readHead(inp)
            val path = head.path.substringBefore('?')
            if (head.method == "GET" && path == "/net/hello")
                return Http.respond(out, 200, LinkedHashMap(props()).apply { put("app", "server-link"); put("device", device) })
            if (path == "/net/join") return Http.respond(out, 409, mapOf("error" to "This machine isn't a network's admin."))
            val net = network()
            val who = (sock as? SSLSocket)?.let { Crypto.peerDevice(it) }
            if (net != null && who != null && head.method == "GET" && path == "/net/plan")  // (also to one taken out while away)
                return Http.respond(out, 200, linkedMapOf("plan" to net["plan"], "signature" to net["signature"]))
            if (net == null || who == null || who !in net["plan"].asMap()["members"].asMap())
                return Http.respond(out, 401, mapOf("error" to "This machine isn't (or isn't anymore) in this network."))
            when {
                head.method == "GET" && path == "/net/plan" ->
                    Http.respond(out, 200, linkedMapOf("plan" to net["plan"], "signature" to net["signature"]))
                head.method == "POST" && path == "/net/plan" -> {
                    val data = Json.obj(String(Http.readBody(inp, head, 4 shl 20)))
                    Http.respond(out, 200, mapOf("taken" to adopt(data["plan"].asMap(), data["signature"].asStr())))
                }
                head.method == "GET" && path == "/net/state" -> {
                    val o = order(net["plan"].asMap(), net["signature"].asStr())
                    Http.respond(out, 200, linkedMapOf("device" to device, "version" to net["plan"].asMap()["version"],
                        "order" to listOf(o.first, o.second, o.third), "app_version" to VERSION, "kind" to KIND,
                        "suggestion" to "none", "auto_accept" to false))
                }
                head.method == "GET" && path == "/net/setup" ->
                    Http.respond(out, 200, linkedMapOf("setup" to linkedMapOf("nodes" to linkedMapOf<String, Any?>(), "links" to listOf<Any?>()),
                        "locks" to listOf<Any?>(), "phone" to true))
                head.method == "POST" && path.startsWith("/chan/") -> channel(sock, inp, out, head, who, path.removePrefix("/chan/"))
                else -> Http.respond(out, 404, mapOf("error" to "A phone doesn't answer that."))
            }
        } catch (e: Exception) {
        } finally {
            try { sock.close() } catch (e: Exception) {}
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
