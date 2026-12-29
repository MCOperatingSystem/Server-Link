// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink.core

import java.io.File
import java.io.InputStream
import java.io.OutputStream
import java.net.Socket
import java.net.URLDecoder
import java.net.URLEncoder
import java.security.KeyFactory
import java.security.MessageDigest
import java.security.spec.X509EncodedKeySpec
import javax.crypto.KeyAgreement
import kotlin.concurrent.thread

/**
 * "My devices" on a phone, the same as node/own.py on the computers (that file explains how it works): the
 * machines of one person, each of which said yes to each other one on its own screen. They reach each
 * other's files (/own/files/…) and hear about this phone's calls (/own/line).
 */
class Own(private val node: Node) {
    companion object {
        const val FILE = "own.json"
        const val TRASH = ".server-link-deleted"

        fun commitOf(public: String) = Crypto.sha256hex(public.toByteArray())

        fun number(asker: String, asked: String, pubAsker: String, pubAsked: String): String {
            val h = Crypto.sha256hex("server-link-own-check|$asker|$asked|${commitOf(pubAsker)}|${commitOf(pubAsked)}".toByteArray())
            val n = h.substring(0, 8).toLong(16) % 1000000
            return "%03d %03d".format(java.util.Locale.ROOT, n / 1000, n % 1000)
        }

        fun sharedSecret(keyPem: String, ownPublic: String, otherPublic: String, a: String, b: String): String {
            val mine = Crypto.unpem(ownPublic)
            val theirs = Crypto.unpem(otherPublic)
            // (the same kind of key: everything in front of the point itself says so)
            if (theirs.size != mine.size || !theirs.copyOf(mine.size - 64).contentEquals(mine.copyOf(mine.size - 64)))
                throw IllegalArgumentException("unsupported key")
            val ka = KeyAgreement.getInstance("ECDH")
            ka.init(Crypto.privateKey(keyPem))
            ka.doPhase(KeyFactory.getInstance("EC").generatePublic(X509EncodedKeySpec(theirs)), true)
            val raw = ka.generateSecret().joinToString("") { "%02x".format(it) }
            return Crypto.sha256hex(("server-link-own|$raw|" + listOf(a, b).sorted().joinToString("|")).toByteArray())
        }
    }

    /** What this phone shows of itself: "Phone storage" and so on (the app says, once it's allowed to). */
    @Volatile var places: () -> Map<String, File> = { emptyMap() }
    @Volatile var closed: List<File> = emptyList()  // (never shown: Server Link's own folder)

    private val lock = Any()
    private class Asked(val commit: String, val key: String, val public: String, val t: Long, val owner: String)
    private val asked = HashMap<String, Asked>()
    private val nonces = HashMap<String, LinkedHashSet<String>>()

    private fun nowS() = System.currentTimeMillis() / 1000.0

    private fun load(): MutableMap<String, Any?> {
        val d = node.loadFile(FILE) ?: linkedMapOf()
        for (k in listOf("peers", "asks", "removed")) if (d[k] !is Map<*, *>) d[k] = linkedMapOf<String, Any?>()
        return d
    }

    private fun <T> change(fn: (MutableMap<String, Any?>) -> T): T {
        val r = synchronized(lock) {
            val d = load()
            if (d["master"] !is String) d["master"] = Crypto.nonce() + Crypto.nonce()
            val before = Json.dumps(d)
            fn(d).also { if (Json.dumps(d) != before) node.saveFile(FILE, d) }
        }
        node.events.changed()
        return r
    }

    private fun members() = node.plan()["members"].asMap()

    var owner: String
        get() = load()["owner"].asStr()
        set(v) { change { it["owner"] = v.trim().take(40) } }

    fun mutual(device: String, d: Map<String, Any?> = load()): Boolean {
        val p = d["peers"].asMap()[device].asMap()
        return p["yes"] == true && p["theirs"] == true && p["secrets"].asMap().isNotEmpty() && device in members()
    }

    /** This person's other devices: both sides said yes. */
    fun devices(): List<String> = load().let { d -> d["peers"].asMap().keys.filter { mutual(it, d) } }

    /** Devices this phone said yes to whose own yes is still missing. */
    fun waiting(): List<String> = members().let { m ->
        load()["peers"].asMap().filter { (k, v) -> k in m && v.asMap()["yes"] == true && v.asMap()["theirs"] != true }.keys.toList()
    }

    /** {device: {"number" or "via"}} questions for the person at this phone. */
    fun asks(): Map<String, Map<String, Any?>> = members().let { m ->
        load()["asks"].asMap().mapValues { it.value.asMap() }
            .filter { (k, v) -> k in m && (v["via"] is String || nowS() - v["t"].asDouble() < 15 * 60) }
    }

    // ---------------------------------------------------------------- signing

    private fun mac(secret: String, sender: String, receiver: String, method: String, path: String, nonce: String) =
        Crypto.hmac(secret, sender, receiver, method, path, nonce)

    private fun secretsFor(device: String): List<String> = load().let { d ->
        listOf("peers", "asks").flatMap { d[it].asMap()[device].asMap()["secrets"].asMap().values.map { s -> s.asStr() } }.distinct()
    }

    private fun header(device: String, method: String, path: String): String {
        val nonce = Crypto.nonce().take(24)
        return (listOf(nonce) + secretsFor(device).take(16).map { mac(it, node.device, device, method, path, nonce) }).joinToString(",")
    }

    private fun proved(who: String, head: Http.Head, d: Map<String, Any?>): String? {
        val parts = head.headers["x-own"].orEmpty().split(",")
        val nonce = parts[0]
        if (nonce.length != 24 || parts.size < 2) return null
        for (kind in listOf("peers", "asks")) for (s in d[kind].asMap()[who].asMap()["secrets"].asMap().values) {
            val want = mac(s.asStr(), who, node.device, head.method, head.path, nonce).toByteArray()
            if (parts.drop(1).take(16).any { MessageDigest.isEqual(want, it.toByteArray()) }) return synchronized(nonces) {
                val used = nonces.getOrPut(who) { LinkedHashSet() }
                if (!used.add(nonce)) null else {
                    if (used.size > 20000) used.remove(used.first())
                    kind
                }
            }
        }
        return null
    }

    private fun q(path: String) = "?path=" + URLEncoder.encode(path, "UTF-8").replace("+", "%20")

    /** (status, answer) of a signed request. */
    private fun request(device: String, method: String, path: String, data: Any? = null, timeout: Int = 10000): Pair<Int, MutableMap<String, Any?>> {
        val body = data?.let { Json.dumps(it).toByteArray() }
        val extra = if (body != null) "Content-Type: application/json\r\nContent-Length: ${body.size}\r\n" else if (method == "POST") "Content-Length: 0\r\n" else ""
        return node.raw(device, "$method $path HTTP/1.1\r\nX-Own: ${header(device, method, path)}\r\n$extra", timeout, false,
            body?.let { b -> { o: OutputStream -> o.write(b) } }) { h, inp ->
            h.status to try { Json.obj(String(Http.readBody(inp, h, 16 shl 20))) } catch (e: Exception) { linkedMapOf() }
        }
    }

    fun call(device: String, method: String, path: String, data: Any? = null, timeout: Int = 10000): MutableMap<String, Any?> {
        val (status, answer) = request(device, method, path, data, timeout)
        if (status >= 400) throw PeerError(answer["error"].asStr("${node.nameOf(device)} answered with an error ($status)."))
        return answer
    }

    private fun quiet(device: String, path: String, data: Any? = null, timeout: Int = 5000) {
        try { request(device, "POST", path, data, timeout) } catch (e: PeerError) { }
    }

    // ---------------------------------------------------------------- adding a device

    class Asking(val device: String, val number: String, internal val secret: String)

    /** Asks DEVICE to be one of this person's devices; both screens show the number, then confirm(). */
    fun ask(device: String, ownerName: String? = null): Asking {
        if (mutual(device)) throw PeerError("${node.nameOf(device)} is one of your devices already.")
        if (ownerName != null) owner = ownerName
        val (key, pub) = Crypto.newKey()
        val theirs = plain(device, "/own/ask", linkedMapOf("commit" to commitOf(pub), "owner" to owner))["public"].asStr()
        val secret = try { sharedSecret(key, pub, theirs, node.device, device) } catch (e: Exception) {
            throw PeerError("The answer was garbled. Try again.")
        }
        plain(device, "/own/open", mapOf("public" to pub))
        return Asking(device, number(node.device, device, pub, theirs), secret)
    }

    private fun plain(device: String, path: String, data: Any?): Map<String, Any?> {
        val body = Json.dumps(data).toByteArray()
        return node.raw(device, "POST $path HTTP/1.1\r\nContent-Type: application/json\r\nContent-Length: ${body.size}\r\n", 10000, false,
            { it.write(body) }) { h, inp ->
            val a = try { Json.obj(String(Http.readBody(inp, h))) } catch (e: Exception) { linkedMapOf() }
            if (h.status == 404) throw PeerError("The Server Link on ${node.nameOf(device)} is too old for this. Update it there, then try again.")
            if (h.status >= 400) throw PeerError(a["error"].asStr("${node.nameOf(device)} said no."))
            a
        }
    }

    /** The person saw the same number on the other screen. */
    fun confirm(a: Asking) = sayYes(a.device, linkedMapOf("direct" to a.secret), false)

    private fun sayYes(device: String, new: Map<String, Any?>, theirs: Boolean) {
        change { d ->
            val peers = d["peers"].asMap()
            val old = peers[device].asMap()
            val q = d["asks"].asMap().remove(device).asMap()
            d["removed"].asMap().remove(device)
            val keep = if ("direct" in new) linkedMapOf() else LinkedHashMap(old["secrets"].asMap() + q["secrets"].asMap())
            peers[device] = linkedMapOf("yes" to true, "theirs" to (theirs || q["theirs"] == true || (old["theirs"] == true &&
                (keep.isNotEmpty() || old["secrets"].asMap() == new))), "secrets" to LinkedHashMap(keep + new), "t" to nowS())
            if (d["owner"].asStr().isEmpty() && q["owner"].asStr().isNotEmpty()) d["owner"] = q["owner"]
        }
        quiet(device, "/own/yes", mapOf("owner" to owner))
    }

    fun answer(device: String, yes: Boolean) {
        val a = asks()[device] ?: throw PeerError("That question is gone. Add the device again.")
        if (yes) return sayYes(device, a["secrets"].asMap(), a["theirs"] == true)
        quiet(device, "/own/bye")
        change { d ->
            d["asks"].asMap().remove(device)
            d["removed"].asMap()[device] = nowS()
        }
    }

    /** Takes a device out of this person's group: the others drop it too. */
    fun remove(device: String) {
        quiet(device, "/own/bye")
        change { d ->
            d["peers"].asMap().remove(device)
            d["asks"].asMap().remove(device)
            d["removed"].asMap()[device] = nowS()
        }
        for (other in devices()) thread(isDaemon = true) { quiet(other, "/own/yes", mapOf("owner" to owner)) }
    }

    // ---------------------------------------------------------------- keeping up with the group

    @Volatile private var busy = false

    fun sync() {
        val d = load()
        if (busy || d["peers"].asMap().isEmpty() && d["asks"].asMap().isEmpty()) return
        busy = true
        try {
            val m = members()
            if (m.isNotEmpty() && (d["peers"].asMap().keys + d["asks"].asMap().keys).any { it !in m }) change { c ->
                c["peers"].asMap().keys.retainAll(m.keys)
                c["asks"].asMap().keys.retainAll(m.keys)
            }
            for ((x, p) in d["peers"].asMap()) if (x in m && node.online(x) && p.asMap()["yes"] == true) syncOne(x)
        } finally {
            busy = false
        }
    }

    private fun syncOne(device: String) {
        val (status, got) = try { request(device, "GET", "/own/state", null, 6000) } catch (e: PeerError) { return }
        if (status == 410 && load()["peers"].asMap()[device].asMap()["theirs"] == true) change { it["peers"].asMap().remove(device) }
        if (status == 200) learn(device, got)
    }

    private fun learn(device: String, got: Map<String, Any?>) {
        val m = members()
        val new = ArrayList<String>()
        change { d ->
            val peers = d["peers"].asMap()
            val asks = d["asks"].asMap()
            val p = peers[device] as? MutableMap<*, *> ?: return@change
            p.asMap()["theirs"] = got["yes"] == true
            if (!mutual(device, d)) return@change
            for ((x, t) in got["removed"].asMap()) {
                val q = (peers[x] ?: asks[x]) ?: continue
                if (x != node.device && t is Number && t.toDouble() > q.asMap()["t"].asDouble()) {
                    peers.remove(x)
                    asks.remove(x)
                    d["removed"].asMap()[x] = t.toDouble()
                }
            }
            for ((x, v) in got["with"].asMap()) {
                val s = v.asMap()["secret"].asStr()
                if (x == node.device || x !in m || s.length != 64) continue
                val q = peers[x] ?: asks[x]
                if (q != null) {
                    val secrets = q.asMap()["secrets"].asMap()
                    secrets[device] = s
                    q.asMap()["secrets"] = secrets
                } else if (v.asMap()["t"].asDouble() > d["removed"].asMap()[x].asDouble()) {
                    asks[x] = linkedMapOf("via" to device, "secrets" to linkedMapOf(device to s), "t" to nowS())
                    new.add(x)
                }
            }
        }
        for (x in new) node.events.ownAsked(node.nameOf(x), null, node.nameOf(device))
    }

    private fun describe(who: String, d: Map<String, Any?>): Map<String, Any?> {
        val out = linkedMapOf<String, Any?>("yes" to (d["peers"].asMap()[who].asMap()["yes"] == true), "owner" to d["owner"].asStr())
        if (mutual(who, d)) {
            out["with"] = d["peers"].asMap().filterKeys { it != who && mutual(it, d) }.mapValues { (x, v) ->
                linkedMapOf("secret" to Crypto.hmac(d["master"].asStr(), listOf(x, who).sorted().joinToString("|")), "t" to v.asMap()["t"]) }
            out["removed"] = d["removed"]
        }
        return out
    }

    // ---------------------------------------------------------------- answering the others

    internal fun serve(sock: Socket, inp: InputStream, out: OutputStream, head: Http.Head, who: String) {
        val path = head.path.substringBefore('?')
        fun error(status: Int, text: String) {
            if (head.method != "PUT") try { Http.readBody(inp, head) } catch (e: Exception) { }
            Http.respond(out, status, mapOf("error" to text))
        }
        fun json(): MutableMap<String, Any?> = try { Json.obj(String(Http.readBody(inp, head, 65536))) } catch (e: Exception) { linkedMapOf() }
        val me = node.nameOf(node.device)
        if (path == "/own/ask" && head.method == "POST") {
            val data = json()
            val commit = data["commit"].asStr()
            if (commit.length != 64) return error(400, "That ask isn't complete.")
            val (key, pub) = Crypto.newKey()
            synchronized(asked) {
                asked.entries.removeAll { System.currentTimeMillis() - it.value.t > 60000 }
                asked[who] = Asked(commit, key, pub, System.currentTimeMillis(), data["owner"].asStr().take(40))
            }
            return Http.respond(out, 200, mapOf("public" to pub))
        }
        if (path == "/own/open" && head.method == "POST") {
            val pub = json()["public"].asStr()
            val got = synchronized(asked) { asked.remove(who) }
            if (got == null || System.currentTimeMillis() - got.t > 60000 || commitOf(pub) != got.commit)
                return Http.respond(out, 409, mapOf("error" to "Something changed the question on the way. Try again."))
            val secret = try { sharedSecret(got.key, got.public, pub, node.device, who) } catch (e: Exception) {
                return Http.respond(out, 400, mapOf("error" to "That isn't a key."))
            }
            val n = number(who, node.device, pub, got.public)
            change { it["asks"].asMap()[who] = linkedMapOf("number" to n, "secrets" to linkedMapOf("direct" to secret), "owner" to got.owner, "t" to nowS()) }
            node.events.ownAsked(node.nameOf(who), n, null)
            return Http.respond(out, 200, mapOf("ok" to true))
        }
        val d = load()
        if (who !in d["peers"].asMap() && who !in d["asks"].asMap()) return error(410, "$me isn't one of your devices (any more).")
        val kind = proved(who, head, d) ?: return error(403, "That request isn't signed by one of this device's group.")
        if (path == "/own/yes" && head.method == "POST") {
            val name = json()["owner"].asStr().take(40)
            change { c ->
                (c[kind].asMap()[who] as? MutableMap<*, *>)?.asMap()?.put("theirs", true)
                if (c["owner"].asStr().isEmpty()) c["owner"] = name
            }
            Http.respond(out, 200, mapOf("ok" to true))
            thread(isDaemon = true) { if (kind == "peers") syncOne(who) }
            return
        }
        if (path == "/own/bye" && head.method == "POST") {
            Http.readBody(inp, head)
            change { it[kind].asMap().remove(who) }
            return Http.respond(out, 200, mapOf("ok" to true))
        }
        if (path == "/own/state" && head.method == "GET")
            return Http.respond(out, 200, if (kind == "peers") describe(who, d) else mapOf("yes" to false))
        if (kind != "peers" || !mutual(who, d)) return error(403, "Say yes to this on $me first (Server Link, My devices).")
        if (path.startsWith("/own/files/")) return try {
            serveFiles(inp, out, head, path)
        } catch (e: PeerError) {
            error(400, e.message ?: "That didn't work there.")
        }
        if (path == "/own/line/do" && head.method == "POST") {
            val problem = node.events.lineDo(json()["do"].asStr())
            return if (problem == null) Http.respond(out, 200, mapOf("ok" to true)) else Http.respond(out, 409, mapOf("error" to problem))
        }
        error(404, "Not here.")
    }

    // ---------------------------------------------------------------- this phone's files

    private fun parts(rel: String): List<String> = rel.replace('\\', '/').split("/").filter { it.isNotEmpty() && it != "." }.also {
        if (".." in it || it.any { p -> '\u0000' in p }) throw PeerError("That path can't be used.")
    }

    private fun local(rel: String): Pair<File, File> {
        val p = parts(rel)
        val all = places()
        if (all.isEmpty()) throw PeerError("This phone doesn't let Server Link at its files yet: allow it on the phone (Server Link, My devices).")
        val base = all[p.firstOrNull() ?: throw PeerError("Open a folder first.")] ?: throw PeerError("That place isn't there (any more).")
        val f = File(base, p.drop(1).joinToString("/"))
        val real = f.canonicalPath
        if (closed.any { real == it.canonicalPath || real.startsWith(it.canonicalPath + "/") })
            throw PeerError("Server Link keeps its own keys there: that folder stays closed.")
        return f to base
    }

    private fun serveFiles(inp: InputStream, out: OutputStream, head: Http.Head, path: String) {
        val rel = head.path.substringAfter('?', "").split("&").firstOrNull { it.startsWith("path=") }
            ?.let { URLDecoder.decode(it.removePrefix("path="), "UTF-8") } ?: ""
        if (path == "/own/files/list" && head.method == "GET") {
            val entries = if (parts(rel).isEmpty()) {
                if (places().isEmpty()) local("x")
                places().keys.map { linkedMapOf("name" to it, "dir" to true, "size" to 0L, "time" to 0L) }
            } else {
                val f = local(rel).first
                if (!f.isDirectory) throw PeerError("That folder isn't there (any more).")
                val all = f.listFiles() ?: throw PeerError("Android keeps that folder closed.")
                all.filter { it.name != TRASH }.sortedWith(compareBy({ !it.isDirectory }, { it.name.startsWith(".") }, { it.name.lowercase() }))
                    .map { linkedMapOf("name" to it.name, "dir" to it.isDirectory, "size" to (if (it.isDirectory) 0L else it.length()), "time" to it.lastModified() / 1000) }
            }
            return Http.respond(out, 200, linkedMapOf("path" to parts(rel).joinToString("/"), "entries" to entries))
        }
        if (path == "/own/files/file" && head.method == "GET") {
            val f = local(rel).first
            if (!f.isFile || !f.canRead()) throw PeerError("That file isn't there (any more).")
            f.inputStream().use {
                val n = f.length()
                out.write("HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nContent-Length: $n\r\nConnection: close\r\n\r\n".toByteArray())
                copy(it, out, n)
                out.flush()
            }
            return
        }
        if (path == "/own/files/file" && head.method == "PUT") {
            val n = head.headers["content-length"]?.toLongOrNull() ?: throw PeerError("The file's size is missing.")
            val (f, base) = local(rel)
            if (f == base || f.isDirectory) throw PeerError("Give the file a name.")
            val part = File(f.path + ".part")
            try {
                f.parentFile?.mkdirs()
                part.outputStream().use { copy(inp, it, n) }
                if (part.length() != n || !part.renameTo(f)) throw PeerError("The file didn't arrive whole. Try again.")
            } catch (e: java.io.IOException) {
                throw PeerError("The phone couldn't keep that file: ${e.message}")
            } finally {
                part.delete()
            }
            node.events.fileArrived(f)
            return Http.respond(out, 200, mapOf("ok" to true))
        }
        if (head.method == "POST" && (path == "/own/files/delete" || path == "/own/files/mkdir")) {
            val data = Json.obj(String(Http.readBody(inp, head)))
            val (f, base) = local(data["path"].asStr())
            if (path.endsWith("mkdir")) {
                if (!f.isDirectory && !f.mkdirs()) throw PeerError("The phone couldn't make that folder.")
            } else {
                if (f == base || closed.any { it.canonicalPath.startsWith(f.canonicalPath + "/") }) throw PeerError("That can't be deleted.")
                trash(f, base)
            }
            return Http.respond(out, 200, mapOf("ok" to true))
        }
        Http.respond(out, 404, mapOf("error" to "Not here."))
    }

    /** Deleted from another device: kept for 30 days in a hidden folder. */
    private fun trash(f: File, base: File) {
        val folder = File(base, TRASH).apply { mkdirs() }
        val old = System.currentTimeMillis() - 30L * 86400_000
        folder.listFiles()?.forEach { if ((it.name.substringBefore('-').toLongOrNull() ?: old) < old) it.deleteRecursively() }
        if (!f.exists()) return
        if (!f.renameTo(File(folder, "${System.currentTimeMillis()}-${f.name}"))) throw PeerError("The phone couldn't delete that.")
        node.events.fileArrived(f)  // (its gallery forgets it)
    }

    private fun copy(inp: InputStream, out: OutputStream, size: Long, progress: (Long) -> Unit = {}) {
        val buf = ByteArray(65536)
        var done = 0L
        while (done < size) {
            val r = inp.read(buf, 0, minOf(buf.size.toLong(), size - done).toInt())
            if (r < 0) throw java.io.IOException("it ended early")
            out.write(buf, 0, r)
            done += r
            progress(done)
        }
    }

    // ---------------------------------------------------------------- another own device's files

    fun list(device: String, path: String): Map<String, Any?> = call(device, "GET", "/own/files/list" + q(path), null, 20000)
    fun delete(device: String, path: String) { call(device, "POST", "/own/files/delete", mapOf("path" to path), 20000) }
    fun mkdir(device: String, path: String) { call(device, "POST", "/own/files/mkdir", mapOf("path" to path), 20000) }

    fun download(device: String, path: String, out: OutputStream, progress: (Long, Long) -> Unit = { _, _ -> }) {
        val p = "/own/files/file" + q(path)
        node.raw(device, "GET $p HTTP/1.1\r\nX-Own: ${header(device, "GET", p)}\r\n", 30000, true, null) { h, inp ->
            if (h.status >= 400) fail(device, h, inp)
            val total = h.headers["content-length"]?.toLongOrNull() ?: throw PeerError("The answer was garbled. Try again.")
            try { copy(inp, out, total) { progress(it, total) } } catch (e: java.io.IOException) { throw PeerError("The file didn't arrive whole. Try again.") }
        }
    }

    fun upload(device: String, path: String, size: Long, open: () -> InputStream) {
        val p = "/own/files/file" + q(path)
        node.raw(device, "PUT $p HTTP/1.1\r\nX-Own: ${header(device, "PUT", p)}\r\nContent-Length: $size\r\n", 30000, true,
            { o -> open().use { it.copyTo(o, 65536) } }) { h, inp -> if (h.status >= 400) fail(device, h, inp) else Http.readBody(inp, h) }
    }

    private fun fail(device: String, h: Http.Head, inp: InputStream): Nothing =
        throw PeerError(try { Json.obj(String(Http.readBody(inp, h)))["error"].asStr() } catch (e: Exception) { "" }
            .ifEmpty { "${node.nameOf(device)} said no (${h.status})." })

    // ---------------------------------------------------------------- this phone's calls

    private val lineLocks = java.util.concurrent.ConcurrentHashMap<String, Any>()
    private val lineCount = java.util.concurrent.atomic.AtomicInteger()

    /** Tells this person's computers what the phone's line does (STATE: ringing, active, idle), in order. */
    fun line(state: String, id: String, name: String, number: String) {
        val n = lineCount.incrementAndGet()
        val m = members()
        for (d in devices()) if (m[d].asMap()["kind"] != "phone") thread(isDaemon = true) {
            // (a phone that just woke up may not have its Wi-Fi back yet)
            for (wait in listOf(0L, 700L, 2000L, 4000L)) {
                Thread.sleep(wait)
                val done = synchronized(lineLocks.getOrPut(d) { Any() }) {
                    if (n != lineCount.get()) true  // (it's something else by now)
                    else try {
                        call(d, "POST", "/own/line", linkedMapOf("state" to state, "id" to id, "name" to name, "number" to number), 5000)
                        true
                    } catch (e: PeerError) { false }
                }
                if (done) break
            }
        }
    }
}
