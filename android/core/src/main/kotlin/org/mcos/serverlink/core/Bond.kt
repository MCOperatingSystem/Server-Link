// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink.core

import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.InetAddress
import java.net.Socket
import java.net.SocketTimeoutException
import java.nio.ByteBuffer
import kotlin.concurrent.thread

/**
 * One stream over several connections at once: Wi-Fi and a USB cable together. The same as
 * src/server_link/node/bond.py (its text explains the frames), for the phone.
 */
class Bond {
    companion object {
        const val DATA = 0
        const val ACK = 1
        const val RESET = 2
        const val PIECE = 256 * 1024
        const val MAX_PIECE = 1 shl 20
        const val WINDOW = 12 * 1024 * 1024   // (what this phone sends ahead)
        const val MAX_EARLY = 72L * 1024 * 1024
        const val GIVE_UP = 20_000L
        const val EXTRA_AFTER = 1 shl 20
        const val MAX_LEGS = 6
    }

    class Leg(val sock: Socket, val inp: InputStream, val way: Any) {
        val out: OutputStream = sock.getOutputStream()
        var toldUsed = 0L
        var toldIn = 0L
        var again = false
        var pace = 50.0  // milliseconds a piece takes on it, lately
        var dead = false
    }

    private class Flying(val data: ByteArray) {
        val on = HashSet<Leg>()
        var since = 0L
    }

    private val lock = Object()
    private val legs = ArrayList<Leg>()
    private var noLegs = now()
    @Volatile var over = false
        private set
    private var failed = false
    @Volatile var moved = 0L
        private set
    // sending
    private val queue = ArrayDeque<Pair<Long, ByteArray>>()
    private val flight = LinkedHashMap<Long, Flying>()
    private val lost = ArrayDeque<Long>()
    private val sizes = ArrayDeque<Int>()
    private var waiting = 0L
    private var nextOut = 0L
    private var usedThere = 0L
    private var endOut = false
    // receiving
    private val early = HashMap<Long, ByteArray>()
    private var earlyBytes = 0L
    private val ready = ArrayDeque<ByteArray>()
    private var nextIn = 0L
    private var used = 0L
    private var endUsed = false
    private var appClosed = false

    private fun now() = System.nanoTime() / 1_000_000

    /** The program's end of the stream. */
    val app: Socket = App()

    private inner class App : Socket() {
        @Volatile private var timeout = 0
        private var cur = ByteArray(0)
        private var pos = 0

        private val input = object : InputStream() {
            override fun read(): Int {
                val b = ByteArray(1)
                return if (read(b, 0, 1) < 0) -1 else b[0].toInt() and 255
            }

            override fun read(b: ByteArray, off: Int, len: Int): Int {
                if (len == 0) return 0
                synchronized(lock) {
                    val end = now() + timeout
                    while (pos == cur.size) {
                        if (endUsed) return -1
                        if (appClosed) throw IOException("closed")
                        val next = ready.removeFirstOrNull()
                        if (next == null) {
                            if (over) throw IOException("The connection was lost.")
                            val left = if (timeout == 0) 5000 else end - now()
                            if (left <= 0) throw SocketTimeoutException("no answer")
                            lock.wait(left)
                            continue
                        }
                        cur = next
                        pos = 0
                        used++
                        moved += next.size
                        if (next.isEmpty()) endUsed = true
                        lock.notifyAll()
                    }
                    val n = minOf(len, cur.size - pos)
                    System.arraycopy(cur, pos, b, off, n)
                    pos += n
                    return n
                }
            }

            override fun available() = synchronized(lock) { cur.size - pos }
            override fun close() = this@App.close()
        }

        private val output = object : OutputStream() {
            override fun write(b: Int) = write(byteArrayOf(b.toByte()), 0, 1)
            override fun write(b: ByteArray, off: Int, len: Int) {
                var at = off
                while (at < off + len) {
                    val n = minOf(PIECE, off + len - at)
                    put(b.copyOfRange(at, at + n))
                    at += n
                }
            }
            override fun close() = this@App.close()
        }

        override fun getInputStream(): InputStream = input
        override fun getOutputStream(): OutputStream = output
        override fun setSoTimeout(timeout: Int) { this.timeout = timeout }
        override fun getSoTimeout() = timeout
        override fun setTcpNoDelay(on: Boolean) {}
        override fun isClosed() = synchronized(lock) { appClosed || over }
        override fun isConnected() = true
        override fun getInetAddress(): InetAddress? = null
        override fun shutdownOutput() = put(ByteArray(0))

        override fun close() {
            val rest = synchronized(lock) {
                if (appClosed) return
                appClosed = true
                val unread = pos < cur.size || ready.any { it.isNotEmpty() }
                lock.notifyAll()
                unread
            }
            if (rest) return fail(true)
            try { put(ByteArray(0)) } catch (e: IOException) { }
            synchronized(lock) { skipEnd() }
        }
    }

    /** (the program closed its end) The other one's end needs nobody to read it; more data does. */
    private fun skipEnd() {
        while (appClosed && ready.isNotEmpty() && ready.first().isEmpty()) {
            ready.removeFirst()
            used++
            endUsed = true
        }
        lock.notifyAll()
    }

    private fun put(piece: ByteArray) = synchronized(lock) {
        if (endOut && piece.isEmpty()) return
        while (waiting > WINDOW && !over) lock.wait(1000)
        if (over || endOut) throw IOException("The connection was lost.")
        queue.addLast(nextOut++ to piece)
        sizes.addLast(piece.size)
        waiting += piece.size
        if (piece.isEmpty()) endOut = true
        lock.notifyAll()
    }

    // ------------------------------------------------------------------ the legs

    fun add(sock: Socket, inp: InputStream, way: Any): Leg? = synchronized(lock) {
        if (over || legs.size >= MAX_LEGS * 2) return null
        val leg = Leg(sock, inp, way)
        legs.add(leg)
        lock.notifyAll()
        leg
    }

    fun legs(): List<Leg> = synchronized(lock) { legs.toList() }

    /** Reads a leg until it ends. */
    fun run(leg: Leg) {
        leg.sock.soTimeout = 0
        val w = thread(isDaemon = true, name = "server-link-leg") { write(leg) }
        try {
            val head = ByteArray(13)
            while (exact(leg.inp, head)) {
                val b = ByteBuffer.wrap(head)
                val kind = b.get().toInt()
                val n = b.long
                val size = b.int
                if (size < 0 || size > MAX_PIECE) throw IOException("too big")
                val body = ByteArray(size)
                if (!exact(leg.inp, body)) break
                got(leg, kind, n, body)
            }
        } catch (e: Exception) {
        }
        drop(leg)
        w.join(20_000)
    }

    private fun exact(inp: InputStream, b: ByteArray): Boolean {
        var at = 0
        while (at < b.size) {
            val r = inp.read(b, at, b.size - at)
            if (r < 0) return false
            at += r
        }
        return true
    }

    fun drop(leg: Leg) {
        synchronized(lock) {
            if (leg.dead) return
            leg.dead = true
            legs.remove(leg)
            if (legs.isEmpty()) noLegs = now()
            for ((n, f) in flight) {
                f.on.remove(leg)
                if (f.on.isEmpty()) lost.addLast(n)
            }
            lock.notifyAll()
        }
        // (closing says goodbye first, which can take long on a way that's gone)
        thread(isDaemon = true) { try { leg.sock.close() } catch (e: Exception) { } }
    }

    private fun got(leg: Leg, kind: Int, n: Long, body: ByteArray) {
        var broken = false
        synchronized(lock) {
            when (kind) {
                DATA -> if (n < nextIn || n in early) leg.again = true else {
                    early[n] = body
                    earlyBytes += body.size
                    if (earlyBytes > MAX_EARLY) throw IOException("too much")
                    while (true) {
                        val b = early.remove(nextIn) ?: break
                        earlyBytes -= b.size
                        ready.addLast(b)
                        nextIn++
                        if (appClosed && b.isNotEmpty()) broken = true  // (nobody here wants it any more)
                    }
                    if (!broken) skipEnd()
                }
                ACK -> {
                    val there = ByteBuffer.wrap(body).long
                    if (n > nextOut || there > nextOut) throw IOException("never sent")
                    while (usedThere < n) {
                        waiting -= sizes.removeFirst()
                        usedThere++
                    }
                    val it = flight.entries.iterator()
                    while (it.hasNext()) {
                        val (num, f) = it.next()
                        if (num >= there) break
                        f.on.singleOrNull()?.let { by -> by.pace = 0.8 * by.pace + 0.2 * (now() - f.since) }
                        it.remove()
                    }
                }
                RESET -> broken = true
            }
            lock.notifyAll()
        }
        if (broken) fail(kind != RESET)
    }

    private fun finished() = endUsed && endOut && usedThere == nextOut

    private fun frame(kind: Int, n: Long, size: Int): ByteArray =
        ByteBuffer.allocate(13).put(kind.toByte()).putLong(n).putInt(size).array()

    private val done = Pair(ByteArray(0), ByteArray(0))

    /** What this leg sends now: (header, content), null to wait, `done` when it's finished. */
    private fun job(leg: Leg): Pair<ByteArray, ByteArray>? {
        if (leg.dead) return done
        if (failed) return frame(RESET, 0, 0) to ByteArray(0)
        val changed = used != leg.toldUsed || nextIn != leg.toldIn
        if (leg.again || (changed && (used == nextIn || used - leg.toldUsed >= 4))) {
            leg.toldUsed = used
            leg.toldIn = nextIn
            leg.again = false
            return frame(ACK, used, 8) to ByteBuffer.allocate(8).putLong(nextIn).array()
        }
        if (finished()) return done
        while (lost.isNotEmpty()) {
            val n = lost.removeFirst()
            val f = flight[n] ?: continue
            if (f.on.isNotEmpty()) continue
            f.on.add(leg)
            f.since = now()
            return frame(DATA, n, f.data.size) to f.data
        }
        if (queue.isEmpty()) {
            // nothing new to send: help with what everyone waits for, when it's late
            val (n, f) = flight.entries.firstOrNull() ?: return null
            if (leg in f.on || now() - f.since <= 2 * leg.pace + 30) return null
            f.on.add(leg)
            return frame(DATA, n, f.data.size) to f.data
        }
        val (n, data) = queue.removeFirst()
        flight[n] = Flying(data).also { it.on.add(leg); it.since = now() }
        moved += data.size
        return frame(DATA, n, data.size) to data
    }

    private fun write(leg: Leg) {
        try {
            while (true) {
                val next = synchronized(lock) {
                    var j = job(leg)
                    while (j == null) {
                        lock.wait(if (flight.isNotEmpty() && legs.size > 1) 50 else 5000)
                        j = job(leg)
                    }
                    j
                }
                if (next === done) break
                val (head, data) = next
                if (data.size <= 4096) leg.out.write(head + data) else {
                    leg.out.write(head)
                    leg.out.write(data)
                }
                leg.out.flush()
                if (head[0].toInt() == RESET) break
            }
        } catch (e: Exception) {
            return drop(leg)
        }
        if (leg.dead) return
        synchronized(lock) {
            over = true
            lock.notifyAll()
        }
        Thread.sleep(1000)  // (the other end reads the rest and hangs up)
        drop(leg)
    }

    /** Breaks the stream off at both ends (tell: the other one doesn't know yet). */
    fun fail(tell: Boolean) {
        val gone = synchronized(lock) {
            if (over) return
            failed = tell
            over = true
            lock.notifyAll()
            if (tell) emptyList() else legs.toList()
        }
        gone.forEach { drop(it) }
    }

    /** Milliseconds without a single leg. */
    fun stranded(): Long = synchronized(lock) { if (over || legs.isNotEmpty()) 0 else now() - noLegs }
}
