// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink.core

import java.io.DataInputStream
import java.io.InputStream
import java.io.OutputStream
import java.net.Socket
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/** Calls between the machines of the network, the same as node/calls.py on the computers (that file says
 * what goes over the connection). The app rings, and gives the microphone and speaker (voice). */
class Calls(private val node: Node) {
    companion object {
        const val UPGRADE = "server-link-call"
        const val PIECE = 48000 / 50 * 2  // 20 ms
        const val RING_MS = 60_000L
        const val LOST_MS = 12_000L
    }

    /** The microphone and speaker while a call lasts. */
    interface Voice {
        fun play(pcm: ByteArray)
        fun close()
    }

    /** Opens the microphone (its sound goes to the given function in pieces of 20 ms) and the speaker. */
    @Volatile var voice: (mic: (ByteArray) -> Unit) -> Voice = { throw PeerError("This phone can't make calls.") }
    @Volatile var canRing: () -> Boolean = { true }

    enum class State { CALLING, RINGING, ACTIVE, ENDED }

    private inner class Wire(val sock: Socket, val inp: InputStream, val out: OutputStream) {
        private val queue = LinkedBlockingQueue<ByteArray>(200)
        @Volatile var over = false
        @Volatile private var closing = false
        @Volatile private var heard = System.currentTimeMillis()

        init {
            sock.soTimeout = 0
            try { sock.tcpNoDelay = true } catch (e: Exception) { }
            thread(isDaemon = true, name = "server-link-call-out") {
                var ping = 0L
                try {
                    while (!over) {
                        val b = queue.poll(500, TimeUnit.MILLISECONDS)
                        if (b != null) { out.write(b); out.flush() } else if (closing) break
                        val now = System.currentTimeMillis()
                        if (now - ping > 2000) { ping = now; out.write(byteArrayOf('P'.code.toByte(), 0, 0)); out.flush() }
                    }
                } catch (e: Exception) {
                } finally {
                    over = true
                    try { sock.close() } catch (e: Exception) { }
                }
            }
            thread(isDaemon = true, name = "server-link-call-watch") {
                while (!over) {
                    Thread.sleep(1000)
                    if (System.currentTimeMillis() - heard > LOST_MS) {
                        over = true
                        try { sock.close() } catch (e: Exception) { }
                    }
                }
            }
        }

        private fun put(kind: Char, data: ByteArray) {
            queue.offer(byteArrayOf(kind.code.toByte(), (data.size shr 8).toByte(), data.size.toByte()) + data)
        }

        fun sound(pcm: ByteArray) { if (queue.size < 12) put('A', pcm) }
        fun say(state: String) = put('J', Json.dumps(mapOf("state" to state)).toByteArray())

        fun read(onSound: (ByteArray) -> Unit, onSay: (Map<String, Any?>) -> Unit) {
            val d = DataInputStream(inp)
            try {
                while (!over) {
                    val kind = d.readUnsignedByte().toChar()
                    val data = ByteArray(d.readUnsignedShort()).also { d.readFully(it) }
                    heard = System.currentTimeMillis()
                    when (kind) {
                        'A' -> onSound(data)
                        'J' -> try { Json.obj(String(data)) } catch (e: Exception) { null }?.let(onSay)
                    }
                }
            } catch (e: Exception) {
            } finally {
                close()
            }
        }

        /** What was said before still goes out. */
        fun close() { closing = true }
    }

    inner class Call internal constructor(val device: String, val out: Boolean, val id: String) {
        @Volatile var state = if (out) State.CALLING else State.RINGING
            private set
        @Volatile var reason = ""
            private set
        @Volatile var since = 0L
            private set
        @Volatile var muted = false
        val name: String get() = node.nameOf(device)
        private var wire: Wire? = null
        private var voiceNow: Voice? = null
        internal var saidYes = false

        internal fun dial() {
            val w = try {
                open(device, "/call", "X-Call: $id\r\n")
            } catch (e: Refused) {
                return end(e.message ?: "")
            } catch (e: PeerError) {
                if (state == State.ENDED) return
                synchronized(wants) { wants[device] = this }  // (it may reach this phone all the same)
                val until = System.currentTimeMillis() + RING_MS / 2
                while (System.currentTimeMillis() < until && state == State.CALLING) Thread.sleep(200)
                if (state == State.CALLING) end(e.message ?: "")
                return
            }
            run(w)
        }

        private fun run(w: Wire) {
            synchronized(this) {
                if (state == State.ENDED || wire != null) return w.close()
                wire = w
            }
            thread(isDaemon = true) {
                Thread.sleep(RING_MS)
                if (state == State.CALLING || state == State.RINGING) end(if (out) "Nobody answered." else "You missed this call.", "missed")
            }
            if (!out) w.say("ringing")
            if (saidYes) answer()
            w.read({ voiceNow?.play(it) }, ::told)
            end(if (state == State.ACTIVE) "The connection was lost." else "The call ended.")
        }

        internal fun take(sock: Socket, inp: InputStream, o: OutputStream) = run(Wire(sock, inp, o))
        internal fun fetch() = try { run(open(device, "/callback/$id", "")) } catch (e: PeerError) { end("The call ended.") }

        private fun told(got: Map<String, Any?>) {
            when (got["state"]) {
                "ringing" -> if (out && state == State.CALLING) set(State.RINGING)
                "answered" -> if (out) begin()
                "declined" -> end("$name can't talk right now.")
                "ended", "missed" -> end(if (!out && state == State.RINGING) "You missed this call." else "The call ended.")
            }
        }

        private fun set(s: State) {
            synchronized(this) {
                if (state == State.ENDED || state == s) return
                state = s
                if (s == State.ACTIVE) since = System.currentTimeMillis()
            }
            node.events.call(this)
        }

        private fun begin() {
            synchronized(this) { if (state == State.ACTIVE || state == State.ENDED) return }
            set(State.ACTIVE)
            val v = try { voice { pcm -> wire?.sound(if (muted) ByteArray(pcm.size) else pcm) } } catch (e: Exception) {
                return end("The microphone or speaker didn't start: ${e.message}", "ended")
            }
            synchronized(this) { if (state != State.ENDED) { voiceNow = v; return } }
            v.close()
        }

        fun answer() {
            if (out || state != State.RINGING) return
            saidYes = true
            val w = wire ?: return
            w.say("answered")
            begin()
        }

        fun hangup() =
            if (state == State.RINGING && !out) end("You didn't take this call.", "declined") else end("The call ended.", "ended")

        internal fun end(why: String, tell: String? = null) {
            val v = synchronized(this) {
                if (state == State.ENDED) return
                state = State.ENDED
                reason = why
                voiceNow.also { voiceNow = null }
            }
            synchronized(wants) { if (wants[device] === this) wants.remove(device) }
            tell?.let { wire?.say(it) }
            wire?.close()
            synchronized(this@Calls) { if (current === this) current = null }
            v?.close()
            node.events.call(this)
        }
    }

    @Volatile var current: Call? = null
        private set
    private val wants = HashMap<String, Call>()
    private val fetched = HashSet<String>()

    private class Refused(msg: String) : Exception(msg)

    private fun open(device: String, path: String, extra: String): Wire {
        val (s, inp) = node.upgrade(device, path, UPGRADE, extra) { status, error ->
            throw Refused(if (status == 404) "The Server Link on ${node.nameOf(device)} is too old for calls. Update it there, then try again." else error)
        }
        return Wire(s, inp, s.outputStream).also { it.say("hello") }
    }

    private fun take(c: Call): Boolean = synchronized(this) { if (current != null) false else { current = c; true } }

    fun start(device: String): Call {
        val m = node.plan()["members"].asMap()[device].asMap()
        if (m.isEmpty() || device == node.device) throw PeerError("That machine isn't in the network.")
        if (m["kind"] == "server") throw PeerError("Nobody sits at a server, so it can't be called.")
        // (calling somebody who's calling here right now: that's the answer)
        current?.takeIf { !it.out && it.device == device && it.state == State.RINGING }?.let { ringing ->
            thread(isDaemon = true) { ringing.answer() }
            return ringing
        }
        val c = Call(device, true, Crypto.nonce().take(16))
        if (!take(c)) throw PeerError("You're in a call already. Hang up first.")
        node.events.call(c)
        thread(isDaemon = true, name = "server-link-call") { c.dial() }
        return c
    }

    /** Room for the call C? Two who call each other at the same moment are simply connected. */
    private fun meet(c: Call): Boolean = synchronized(this) {
        val mine = current
        if (mine != null && mine.out && mine.device == c.device && mine.state != State.ACTIVE && c.device < node.device) {
            current = null
            mine.end("")
            c.saidYes = true
        }
        take(c)
    }

    internal fun serve(sock: Socket, inp: InputStream, out: OutputStream, head: Http.Head, who: String) {
        Http.readBody(inp, head)
        if (!head.headers["upgrade"].equals(UPGRADE, true)) return Http.respond(out, 400, mapOf("error" to "This needs \"Upgrade: $UPGRADE\"."))
        val path = head.path.substringBefore('?')
        val c: Call
        if (path == "/call") {
            val me = node.nameOf(node.device)
            if (!canRing()) return Http.respond(out, 409, mapOf("error" to "$me doesn't take calls."))
            c = Call(who, false, head.headers["x-call"].orEmpty().take(32))
            if (!meet(c)) {
                // (both called at once and this phone's call is the one that stays: it has to get there before this no does)
                val mine = current?.takeIf { it.out && it.device == who }
                val until = System.currentTimeMillis() + 5000
                while (mine?.state == State.CALLING && System.currentTimeMillis() < until) Thread.sleep(50)
                return Http.respond(out, 409, mapOf("error" to "$me is in another call."))
            }
        } else {
            c = synchronized(wants) { wants[who]?.takeIf { it.id == path.removePrefix("/callback/") }?.also { wants.remove(who) } }
                ?: return Http.respond(out, 409, mapOf("error" to "That call is over."))
        }
        out.write("HTTP/1.1 101 Switching Protocols\r\nUpgrade: $UPGRADE\r\nConnection: Upgrade\r\n\r\n".toByteArray())
        out.flush()
        if (path == "/call") node.events.call(c)
        c.take(sock, inp, out)
    }

    internal fun wants(who: String): String? = synchronized(wants) { wants[who]?.takeIf { it.state == State.CALLING }?.id }

    /** DEVICE has a call for this phone but can't reach it. */
    internal fun fetch(device: String, id: Any?) {
        if (id !is String || !Regex("[0-9A-Za-z]{1,32}").matches(id) || !canRing() || !synchronized(fetched) { fetched.add(id) }) return
        val c = Call(device, false, id)
        if (!meet(c)) return
        node.events.call(c)
        thread(isDaemon = true, name = "server-link-call") { c.fetch() }
    }
}
