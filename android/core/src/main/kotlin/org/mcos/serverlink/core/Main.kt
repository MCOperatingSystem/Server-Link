// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink.core

import java.io.File
import kotlin.concurrent.thread

/**
 * The phone's Server Link without the phone, for tests on a computer:
 *   java -jar core.jar DIR join CODE HOST:PORT [NAME]
 *   java -jar core.jar DIR run [PORT]     then lines on stdin:
 *       found DEVICE HOST PORT | send CHANNEL TEXT | sendfile CHANNEL PATH | sync | leave | status | quit
 * Everything that happens is printed as one JSON line each.
 */
fun main(args: Array<String>) {
    val dir = File(args[0])
    fun say(vararg kv: Pair<String, Any?>) = synchronized(System.out) { println(Json.dumps(linkedMapOf(*kv))); System.out.flush() }
    val node = Node(dir, object : Node.Events() {
        override fun message(m: Map<String, Any?>) = say("event" to "message", "message" to m)
        override fun left(why: String) = say("event" to "left", "why" to why)
    })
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
                        "leave" -> { node.leave(); say("ok" to true) }
                        "status" -> say("plan" to node.plan(), "channels" to node.myChannels(), "contacts" to node.contacts())
                        "quit" -> break
                    }
                } catch (e: PeerError) {
                    say("error" to e.message)
                }
            }
            node.stop()
        }
        else -> println("Usage: DIR join CODE HOST:PORT [NAME] | DIR run [PORT]")
    }
}
