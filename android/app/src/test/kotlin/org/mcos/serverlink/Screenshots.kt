// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.graphics.Bitmap
import androidx.activity.ComponentActivity
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.mcos.serverlink.core.Json
import org.mcos.serverlink.core.asMap
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.File
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.fillMaxSize

/**
 * Pictures of every screen with a made-up home network (build/screenshots), to look at the
 * app without a phone. CI keeps them with each build.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [34], qualifiers = "w400dp-h860dp-xxhdpi")
class Screenshots {
    @get:Rule
    val rule = createAndroidComposeRule<ComponentActivity>()

    private fun shot(name: String) {
        // (the app looks again every few seconds, so it's never "idle": step the clock and draw it by hand)
        rule.mainClock.autoAdvance = false
        repeat(3) {
            rule.mainClock.advanceTimeBy(700)
            org.robolectric.shadows.ShadowLooper.idleMainLooper()
        }
        var bmp: Bitmap? = null
        rule.runOnUiThread {
            val v = rule.activity.window.decorView
            bmp = Bitmap.createBitmap(v.width.coerceAtLeast(1), v.height.coerceAtLeast(1), Bitmap.Config.ARGB_8888)
            v.draw(android.graphics.Canvas(bmp!!))
        }
        val dir = File("build/screenshots").apply { mkdirs() }
        File(dir, "$name.png").outputStream().use { bmp!!.compress(Bitmap.CompressFormat.PNG, 100, it) }
    }

    /** A home network: this phone made it; two computers, a server and another phone. */
    private fun demo() {
        val app = App.app
        @Suppress("DEPRECATION")
        app.sendStickyBroadcast(android.content.Intent("android.hardware.usb.action.USB_STATE").putExtra("connected", true))
        val node = app.node
        node.name = "Anna's phone"
        node.create("Home")
        val me = node.device
        val f = File(app.dirOf(""), "network.json")
        val net = Json.obj(f.readText())
        val plan = net["plan"].asMap()
        val members = plan["members"].asMap()
        members["pc1"] = linkedMapOf("name" to "Dad's PC", "kind" to "pc")
        members["srv"] = linkedMapOf("name" to "Home server", "kind" to "server", "ai_contact" to true)
        members["pc2"] = linkedMapOf("name" to "Gaming PC", "kind" to "pc")
        members["ph2"] = linkedMapOf("name" to "Mia's phone", "kind" to "phone")
        val ch = plan["channels"].asMap()
        var n = 0
        fun chan(type: String, a: String, b: String, both: Boolean, name: String = "", messenger: Boolean = false) {
            ch["c${n++}"] = linkedMapOf("type" to type, "a" to a, "b" to b, "both" to both, "name" to name, "messenger" to messenger)
        }
        for (o in listOf("pc1", "srv", "pc2", "ph2")) {
            chan("text", me, o, true, messenger = true)
            chan("files", me, o, true, messenger = true)
        }
        f.writeText(Json.dumps(net))
        node.heardFrom("pc1", mapOf("nas" to true, "nas_used" to 182_000_000_000L, "nas_limit" to 500_000_000_000L, "app_version" to "0.0.17"))
        node.heardFrom("srv", mapOf("nas" to true, "nas_used" to 182_000_000_000L, "nas_limit" to 0L, "app_version" to "0.0.17"))
        node.heardFrom("pc2", mapOf("ai" to mapOf("on" to true, "ready" to true), "app_version" to "0.0.18"))
        val now = System.currentTimeMillis() / 1000.0
        val msgs = listOf(
            linkedMapOf("id" to "m1", "channel" to "c0", "from" to "pc1", "text" to "Dinner is ready!", "sent" to false, "time" to now - 3600),
            linkedMapOf("id" to "m2", "channel" to "c0", "from" to null, "text" to "Coming 👍", "sent" to true, "time" to now - 3500),
            linkedMapOf("id" to "m3", "channel" to "c1", "from" to "pc1", "text" to "holiday.jpg", "sent" to false, "time" to now - 600, "file" to "/x/holiday.jpg"),
            linkedMapOf("id" to "m4", "channel" to "c0", "from" to null, "text" to "Can you send the rest of the photos?", "sent" to true, "time" to now - 120),
            linkedMapOf("id" to "m5", "channel" to "c2", "from" to "srv", "text" to "Hi! I'm the home server's AI. Ask me anything.", "sent" to false, "time" to now - 7200),
            linkedMapOf("id" to "m6", "channel" to "c6", "from" to null, "text" to "See you tomorrow", "sent" to true, "time" to now - 60,
                "waiting" to true, "why" to "Mia's phone can't be reached right now."))
        File(app.dirOf(""), "messages.json").writeText(Json.dumps(msgs))
        File(app.dirOf(""), "own.json").writeText(Json.dumps(linkedMapOf("owner" to "Anna", "master" to "x", "removed" to linkedMapOf<String, Any?>(),
            "peers" to linkedMapOf("pc2" to linkedMapOf("yes" to true, "theirs" to true, "secrets" to linkedMapOf("direct" to "x"), "t" to now),
                "srv" to linkedMapOf("yes" to true, "theirs" to false, "secrets" to linkedMapOf("direct" to "x"), "t" to now)),
            "asks" to linkedMapOf("pc1" to linkedMapOf("number" to "123 456", "secrets" to linkedMapOf("direct" to "y"), "t" to now)))))
        app.changed()
    }

    @Test
    fun screens() {
        var screen by mutableStateOf("join")
        var dark by mutableStateOf(true)
        val chat = mutableStateOf<String?>(null)
        rule.mainClock.autoAdvance = false
        rule.setContent {
            ServerLinkTheme(dark = dark) {
                key(screen) {
                    when (screen) {
                        "join" -> JoinScreen()
                        "network" -> Root(chat, Tab.Network)
                        "messenger" -> Root(chat, Tab.Messenger)
                        "nas" -> Root(chat, Tab.Nas)
                        "devices" -> Root(chat, Tab.Devices)
                        "call-rings" -> CallView(CallLook("Dad's PC", "is calling you", true, false, false, false), {}, {}, {})
                        "call-active" -> CallView(CallLook("Dad's PC", "1:05", false, true, false, true), {}, {}, {})
                        "settings" -> Root(chat, Tab.Settings)
                        "chat" -> ChatScreen("pc1", null) {}
                        "qr" -> androidx.compose.foundation.layout.Box(androidx.compose.ui.Modifier.fillMaxSize()
                            .background(androidx.compose.ui.graphics.Color.White), contentAlignment = androidx.compose.ui.Alignment.Center) {
                            QrImage(joinLink("K7QM2-XPA9D", "Home", listOf("192.168.1.20"), 47820), 300)
                        }
                    }
                }
            }
        }
        shot("1-join")
        rule.runOnUiThread { demo() }
        for ((i, s) in listOf("network", "messenger", "chat", "nas", "settings", "devices", "call-rings", "call-active").withIndex()) {
            rule.runOnUiThread { screen = s }
            shot("${i + 2}-$s")
        }
        rule.runOnUiThread { dark = false }
        for ((i, s) in listOf("network", "messenger", "join", "devices").withIndex()) {
            rule.runOnUiThread { screen = s }
            shot("light-${i + 1}-$s")
        }
        rule.runOnUiThread { screen = "qr" }
        shot("qr")
    }
}
