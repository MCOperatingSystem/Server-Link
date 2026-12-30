// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink.core

import java.io.File
import kotlin.concurrent.thread

/**
 * The phone's Server Link without the phone, for tests on a computer:
 *   java -jar core.jar DIR join CODE HOST:PORT [NAME]
 *   java -jar core.jar DIR create NETWORK [NAME]      (this phone makes a network and is its admin)
 *   java -jar core.jar DIR run [PORT]     then lines on stdin:
 *       found DEVICE HOST PORT | send CHANNEL TEXT | sendfile CHANNEL PATH | sync | leave | status | quit
 *       (admin) asks | allow NAME | deny NAME
 *   java -jar core.jar DIR ask HOST:PORT [NAME]       (asks the admin to let it in, no code)
 *       (admin) code | newcode | channel KIND A B [both] | admin DEVICE on|off | remove DEVICE | delete
 * Everything that happens is printed as one JSON line each.
 */
fun main(args: Array<String>) {
    val dir = File(args[0])
    fun say(vararg kv: Pair<String, Any?>) = synchronized(System.out) { println(Json.dumps(linkedMapOf(*kv))); System.out.flush() }
    val node = Node(dir, object : Node.Events() {
        override fun message(m: Map<String, Any?>) = say("event" to "message", "message" to m)
        override fun ownAsked(name: String, number: String?, via: String?) = say("event" to "own-asked", "name" to name, "number" to number, "via" to via)
        override fun call(c: Calls.Call) = say("event" to "call", "state" to c.state.name.lowercase(), "name" to c.name, "reason" to c.reason, "out" to c.out)
        override fun lineDo(what: String): String? { say("event" to "line-do", "do" to what); return null }
        override fun left(why: String) = say("event" to "left", "why" to why)
    })
    node.own.places = { mapOf("Phone storage" to File(dir, "storage").apply { mkdirs() }) }
    // calls: the microphone is a file played over and over, what's heard goes into another file
    node.calls.voice = { mic ->
        object : Calls.Voice {
            @Volatile var on = true
            val heard = File(dir, "heard").outputStream()
            init {
                val pcm = File(dir, "mic").readBytes()
                thread(isDaemon = true) {
                    val start = System.nanoTime()
                    var n = 0
                    while (on) {
                        val at = (n * Calls.PIECE) % (pcm.size - Calls.PIECE + 1)
                        mic(pcm.copyOfRange(at, at + Calls.PIECE))
                        n++
                        val wait = n * 20L - (System.nanoTime() - start) / 1_000_000
                        if (wait > 0) Thread.sleep(wait)
                    }
                }
            }
            override fun play(pcm: ByteArray) = synchronized(heard) { heard.write(pcm) }
            override fun close() { on = false }
        }
    }
    when (args.getOrNull(1)) {
        "join" -> {
            val (host, port) = args[3].split(":").let { it[0] to (it.getOrNull(1)?.toInt() ?: Node.PORT) }
            if (args.size > 4) node.name = args[4]
            try {
                say("joined" to node.join(host, port, args[2]), "device" to node.device)
            } catch (e: PeerError) {
                say("error" to e.message)
                kotlin.system.exitProcess(1)
            }
        }
        "join-member" -> {  // join-member CODE HOST:PORT [NAME]: a free place from a member, no admin needed
            val (host, port) = args[3].split(":").let { it[0] to (it.getOrNull(1)?.toInt() ?: Node.PORT) }
            try {
                if (args.size > 4) node.name = args[4]
                say("joined" to node.joinOrTake(listOf(Triple(host, port, false)), args[2]), "device" to node.device)
            } catch (e: PeerError) {
                say("error" to e.message)
                kotlin.system.exitProcess(1)
            }
        }
        "ask" -> {  // ask HOST:PORT [NAME]: asks the admin to let it in (no code), waits for the answer
            val (host, port) = args[2].split(":").let { it[0] to (it.getOrNull(1)?.toInt() ?: Node.PORT) }
            try {
                val a = node.askAny(listOf(host to port), args.getOrNull(3))
                say("asked" to a["netname"], "check" to a["check"])
                val end = System.currentTimeMillis() + 120_000
                while (System.currentTimeMillis() < end) {
                    node.askResult(a)?.let { say("joined" to it, "device" to node.device); return }
                    Thread.sleep(1000)
                }
                say("error" to "no answer")
                kotlin.system.exitProcess(1)
            } catch (e: PeerError) {
                say("error" to e.message)
                kotlin.system.exitProcess(1)
            }
        }
        "create" -> {
            if (args.size > 3) node.name = args[3]
            try {
                node.create(args[2])
                say("created" to args[2], "device" to node.device, "code" to node.code())
            } catch (e: PeerError) {
                say("error" to e.message)
                kotlin.system.exitProcess(1)
            }
        }
        "run" -> {
            node.serve(args.getOrNull(2)?.toInt() ?: Node.PORT)
            say("event" to "listening", "port" to node.port, "device" to node.device)
            thread(isDaemon = true) {
                while (true) {
                    try { if (node.network() != null) node.syncPlans() } catch (e: Exception) { say("error" to e.toString()) }
                    Thread.sleep(500)
                }
            }
            while (true) {
                val line = readLine() ?: break
                val p = line.split(" ", limit = 3)
                try {
                    when (p[0]) {
                        "found" -> { val (d, h, pt) = p[1].let { listOf(it) + p[2].split(" ") }; node.rememberFound(d, h, pt.toInt()); say("ok" to true) }
                        "send" -> { val how = node.sendText(p[1], p[2]); say("ok" to true, "how" to how) }
                        "sendfile" -> { val f = File(p[2]); node.sendFiles(p[1], listOf(Triple(f.name, f.length()) { f.inputStream() })); say("ok" to true) }
                        "sync" -> { node.syncPlans(); say("ok" to true) }
                        "asks" -> say("asks" to node.waitingAsks())
                        "allow", "deny" -> {
                            val rid = node.waitingAsks().entries.first { it.value["name"] == p[1] }.key
                            node.answerAsk(rid, p[0] == "allow"); say("ok" to true)
                        }
                        "leave" -> { node.leave(); say("ok" to true) }
                        "status" -> say("plan" to node.plan(), "channels" to node.myChannels(), "contacts" to node.contacts())
                        "live-recv" -> {  // live-recv CHANNEL FILE: keeps what arrives, counts what it holds
                            val f = File(p[2])
                            node.liveSink(p[1]) { inp ->
                                var v = 0; var a = 0
                                f.outputStream().use { o ->
                                    val tee = object : java.io.InputStream() {
                                        override fun read() = inp.read().also { if (it >= 0) o.write(it) }
                                        override fun read(b: ByteArray, off: Int, len: Int) = inp.read(b, off, len).also { if (it > 0) o.write(b, off, it) }
                                    }
                                    TsDemuxer({ _, _ -> if (++v % 30 == 1) say("event" to "live", "video" to v) },
                                        { _, _ -> if (++a % 50 == 1) say("event" to "live", "audio" to a) }).run(tee)
                                }
                            }
                            say("ok" to true)
                        }
                        "live-send" -> {  // live-send CHANNEL FILE.ts: sends it again through the phone's own muxer
                            val out = node.openLive(p[1])
                            thread(isDaemon = true) {
                                try {
                                    remux(File(p[2]).inputStream(), out, paced = true)
                                } catch (e: Exception) {
                                    say("error" to e.toString())
                                } finally {
                                    try { out.close() } catch (e: Exception) { }
                                }
                            }
                            say("ok" to true)
                        }
                        "code" -> say("ok" to true, "code" to node.code(), "admin" to node.isAdmin())
                        "newcode" -> say("ok" to true, "code" to node.newCode())
                        "channel" -> {
                            val q = line.split(" ")
                            say("ok" to true, "channel" to node.addChannel(q[1], q[2].replace("-", ""), q[3].replace("-", ""), q.getOrNull(4) == "both"))
                        }
                        "admin" -> { val q = line.split(" "); node.setAdmin(q[1], q[2] == "on"); say("ok" to true) }
                        "remove" -> { node.removeMember(p[1]); say("ok" to true) }
                        "delete" -> { node.deleteNetwork(); say("ok" to true) }
                        "own" -> say("devices" to node.own.devices().map { node.nameOf(it) }, "waiting" to node.own.waiting().map { node.nameOf(it) },
                            "asks" to node.own.asks().mapKeys { node.nameOf(it.key) }.mapValues { it.value["number"] ?: "" }, "owner" to node.own.owner)
                        "own-add" -> node.own.ask(p[1], "Alex").let { a -> say("number" to a.number); node.own.confirm(a) }
                        "own-yes" -> { node.own.answer(p[1], true); say("ok" to true) }
                        "own-remove" -> { node.own.remove(p[1]); say("ok" to true) }
                        "own-list" -> say("list" to node.own.list(p[1], p.getOrElse(2) { "" })["entries"].asList().map { it.asMap()["name"] })
                        "own-get" -> { File(dir, "got").outputStream().use { node.own.download(p[1], p[2], it) }; say("ok" to true) }
                        "own-put" -> { val f = File(dir, "put"); node.own.upload(p[1], p[2], f.length()) { f.inputStream() }; say("ok" to true) }
                        "line" -> { node.own.line(p[1], "id" + p[2].takeLast(3), "Mom", p[2]); say("ok" to true) }  // line ringing|active|idle NUMBER
                        "call" -> { node.calls.start(p[1]); say("ok" to true) }
                        "answer" -> { node.calls.current?.answer(); say("ok" to true) }
                        "hangup" -> { node.calls.current?.hangup(); say("ok" to true) }
                        "ways" -> say("ways" to node.ways(p[1]).map { (it.via?.second ?: it).kind + (it.via?.let { v -> " through " + node.nameOf(v.first) } ?: "") })
                        "ais" -> say("ais" to node.networkAis())
                        "ai" -> node.openAi(p[1]).use { s ->  // ai DEVICE PATH: one GET through that computer's AI runner
                            s.outputStream.write("GET ${p[2]} HTTP/1.1\r\nHost: ai\r\n\r\n".toByteArray())
                            s.outputStream.flush()
                            val head = Http.readHead(s.inputStream)
                            say("status" to head.status, "body" to String(Http.readBody(s.inputStream, head)))
                        }
                        "quit" -> break
                    }
                } catch (e: PeerError) {
                    say("error" to e.message)
                }
            }
            node.stop()
        }
        "tlsprobe" -> {  // tlsprobe HOST:PORT CIPHER: does that machine answer /net/hello over that TLS 1.3 cipher?
            val (host, port) = args[2].split(":").let { it[0] to it[1].toInt() }
            val ctx = javax.net.ssl.SSLContext.getInstance("TLSv1.3")  // (the JVM's own TLS, not the phone's)
            ctx.init(null, arrayOf<javax.net.ssl.TrustManager>(object : javax.net.ssl.X509TrustManager {
                override fun checkClientTrusted(c: Array<java.security.cert.X509Certificate>, a: String) {}
                override fun checkServerTrusted(c: Array<java.security.cert.X509Certificate>, a: String) {}
                override fun getAcceptedIssuers(): Array<java.security.cert.X509Certificate> = arrayOf()
            }), null)
            val answer = try {
                (ctx.socketFactory.createSocket(host, port) as javax.net.ssl.SSLSocket).use { s ->
                    s.soTimeout = 5000
                    s.enabledProtocols = arrayOf("TLSv1.3")
                    s.enabledCipherSuites = arrayOf(args[3])
                    s.startHandshake()
                    val r = Http.request(s, "GET", "/net/hello", null)
                    "${r.status} ${s.session.cipherSuite}"
                }
            } catch (e: Exception) {
                "refused: $e"
            }
            say("probe" to answer)
        }
                "tsremux" -> {  // tsremux IN.ts OUT.ts: through the phone's demuxer and muxer
            File(args[3]).outputStream().use { remux(File(args[2]).inputStream(), it, paced = false) }
        }
        else -> println("Usage: DIR join CODE HOST:PORT [NAME] | DIR create NETWORK [NAME] | DIR run [PORT] | DIR tsremux IN OUT")
    }
}


/** Reads MPEG-TS and writes it again with TsMuxer (paced: as fast as it plays). */
fun remux(inp: java.io.InputStream, out: java.io.OutputStream, paced: Boolean) {
    val bytes = inp.readBytes()
    var hasVideo = false
    var hasOpus = false
    val probe = TsDemuxer({ _, _ -> hasVideo = true }, { _, _ -> hasOpus = true })
    probe.run(bytes.inputStream())
    val mux = TsMuxer(out, hasVideo, if (hasOpus) probe.opusChannels else 0)
    val start = System.nanoTime()
    var first = -1L
    fun pace(pts: Long) {
        if (!paced || pts < 0) return
        if (first < 0) first = pts
        val wait = (pts - first) / 1000 - (System.nanoTime() - start) / 1_000_000
        if (wait > 0) Thread.sleep(wait)
    }
    TsDemuxer({ au, pts -> pace(pts); mux.video(au, pts, 5 in nalTypes(au)) }, { pkt, pts -> pace(pts); mux.opus(pkt, pts) })
        .run(bytes.inputStream())
}
