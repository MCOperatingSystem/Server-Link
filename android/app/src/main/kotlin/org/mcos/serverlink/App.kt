// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.app.Application
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.ContentValues
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.provider.MediaStore
import android.app.Notification
import org.mcos.serverlink.core.Json
import org.mcos.serverlink.core.Node
import org.mcos.serverlink.core.asMap
import org.mcos.serverlink.core.asStr
import java.io.File

/** Holds the phone's Server Link; screens listen for changes. */
class App : Application() {
    companion object {
        lateinit var app: App
        const val CH_MESSAGES = "messages"
        const val CH_SERVICE = "service"
    }

    /** A phone can be in several networks: one Node each ("" = the first; others in server-link-networks/). */
    val nodes = java.util.concurrent.ConcurrentHashMap<String, Node>()
    /** The network the screens show. */
    @Volatile var current = ""
    val node: Node get() = nodes[current] ?: nodeOf("")
    private val main = Handler(Looper.getMainLooper())
    private val listeners = mutableListOf<() -> Unit>()
    @Volatile var openChat: String? = null  // (the contact whose chat is on screen: no notification for it)
    @Volatile var leftWhy: String? = null
    /** A join QR code / serverlink:// link opened from outside, for the Join screen to use. */
    val pendingJoin = androidx.compose.runtime.mutableStateOf<String?>(null)

    /** How many of the app's screens are in front now (a call opens its screen by itself then). */
    @Volatile var visible = 0
        private set

    override fun onCreate() {
        super.onCreate()
        app = this
        registerActivityLifecycleCallbacks(object : ActivityLifecycleCallbacks {
            override fun onActivityStarted(a: android.app.Activity) { visible++ }
            override fun onActivityStopped(a: android.app.Activity) { visible-- }
            override fun onActivityResumed(a: android.app.Activity) { CallCenter.setUp() }  // (Do Not Disturb may be allowed since)
            override fun onActivityCreated(a: android.app.Activity, b: android.os.Bundle?) {}
            override fun onActivityPaused(a: android.app.Activity) {}
            override fun onActivitySaveInstanceState(a: android.app.Activity, b: android.os.Bundle) {}
            override fun onActivityDestroyed(a: android.app.Activity) {}
        })
        CallCenter.setUp()
        CallCenter.tidy()
        current = try { File(filesDir, "current-network").readText().trim() } catch (e: Exception) { "" }
        if (current !in slots()) current = ""
        for (slot in slots()) nodeOf(slot)
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CH_MESSAGES, "Messages and files", NotificationManager.IMPORTANCE_HIGH))
        nm.createNotificationChannel(NotificationChannel(CH_SERVICE, "Staying connected", NotificationManager.IMPORTANCE_MIN))
        if (anyNetwork()) LinkService.start(this)
    }

    fun dirOf(slot: String): File = if (slot.isEmpty()) File(filesDir, "server-link") else File(File(filesDir, "server-link-networks"), slot)

    fun slots(): List<String> = listOf("") + (File(filesDir, "server-link-networks").listFiles()
        ?.filter { it.isDirectory && !File(it, "removed").exists() }?.map { it.name }?.sorted() ?: emptyList())

    fun nodeOf(slot: String): Node = nodes.getOrPut(slot) { makeNode(slot) }

    fun anyNetwork(): Boolean = slots().any { nodeOf(it).network() != null }

    fun networkName(slot: String): String =
        nodeOf(slot).plan()["network"].asMap()["name"].asStr().ifEmpty { "Joining or making a network…" }

    private fun makeNode(slot: String): Node {
        val n = Node(dirOf(slot), object : Node.Events() {
            override fun message(m: Map<String, Any?>) {
                if (m["sent"] != true) received(slot, m)
                changed()
            }
            override fun changed() = this@App.changed()
            override fun asked(name: String, check: String) = askedToJoin(slot, name, check)
            override fun ownAsked(name: String, number: String?, via: String?) = askedToOwn(slot, name, number, via)
            override fun call(c: org.mcos.serverlink.core.Calls.Call) { main.post { CallCenter.changed(c) } }
            override fun lineDo(what: String): String? = PhoneLine.decline(this@App)
            override fun fileArrived(f: File) = android.media.MediaScannerConnection.scanFile(this@App, arrayOf(f.path), null, null)
            override fun left(why: String) {
                leftWhy = why
                if (slot.isNotEmpty()) forget(slot)
                LinkService.restart(this@App)
            }
        })
        n.own.places = { PhoneFiles.places(this) }
        n.own.closed = listOf(filesDir)
        n.calls.voice = { mic -> PhoneVoice(this, mic) }
        n.calls.canRing = { n.settings()["calls"] != false }
        n.settings().let { if (it["received"] == null) n.saveSettings(it.also { s -> s["received"] = File(getExternalFilesDir(null) ?: filesDir, "Received").path }) }
        return n
    }

    fun switchTo(slot: String) {
        current = if (slot in slots()) slot else ""
        try { File(filesDir, "current-network").writeText(current) } catch (e: Exception) {}
        changed()
    }

    /** Room for one more network on this phone (shown at once: join or make it there). */
    fun addNetwork() {
        val slot = "n" + java.lang.Long.toHexString(System.nanoTime() xor (Math.random() * 1e15).toLong()).takeLast(6)
        dirOf(slot).mkdirs()
        nodeOf(slot)
        switchTo(slot)
    }

    /** Takes a network that isn't the first off this phone (left, or never joined). */
    fun forget(slot: String) {
        if (slot.isEmpty()) return
        nodes.remove(slot)?.stop()
        dirOf(slot).deleteRecursively()
        if (current == slot) switchTo("")
    }

    /** The network this phone just joined is one it's in already? */
    fun alreadyIn(slot: String): String? {
        val id = nodeOf(slot).plan()["network"].asMap()["id"].asStr()
        if (id.isEmpty()) return null
        return slots().firstOrNull { it != slot && nodeOf(it).plan()["network"].asMap()["id"].asStr() == id }?.let { networkName(it) }
    }

    fun listen(f: () -> Unit) = synchronized(listeners) { listeners.add(f) }
    fun unlisten(f: () -> Unit) = synchronized(listeners) { listeners.remove(f) }

    /** Goes up on every change: the screens (Compose) read it, so they show the newest state. */
    val version = androidx.compose.runtime.mutableIntStateOf(0)

    fun changed() {
        val all = synchronized(listeners) { listeners.toList() }
        main.post { version.intValue++; all.forEach { it() } }
    }

    /** Who a channel's other end is. */
    fun otherOf(channel: String?): String? = node.myChannels()[channel]?.get("other").asStr().ifEmpty { null }

    fun contactName(device: String?): String =
        node.contacts()[device]?.get("name").asStr().ifEmpty { node.nameOf(device) }

    private fun received(slot: String, m: Map<String, Any?>) {
        val who = m["from"].asStr()
        val file = m["file"] as? String
        val from = nodeOf(slot).contacts()[who]?.get("name").asStr().ifEmpty { nodeOf(slot).nameOf(who) }
        if (file != null) publish(file, from)
        if (openChat == who && current == slot) return
        val text = if (file != null) "sent you ${File(file).name}" else m["text"].asStr()
        val open = Intent(this, MainActivity::class.java).putExtra("device", who).putExtra("slot", slot)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        val pi = PendingIntent.getActivity(this, who.hashCode(), open, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val n = Notification.Builder(this, CH_MESSAGES)
            .setSmallIcon(android.R.drawable.stat_notify_chat)
            .setContentTitle(if (slots().size > 1) "$from (${networkName(slot)})" else from)
            .setContentText(text)
            .setStyle(Notification.BigTextStyle().bigText(text))
            .setContentIntent(pi)
            .setAutoCancel(true)
            .build()
        try {
            getSystemService(NotificationManager::class.java).notify(who.hashCode(), n)
        } catch (e: SecurityException) {
        }
    }

    /** Another machine says it belongs to this phone's owner: a notification that opens the question. */
    private fun askedToOwn(slot: String, name: String, number: String?, via: String?) {
        val open = Intent(this, MainActivity::class.java).putExtra("slot", slot).putExtra("tab", Tab.Devices.name)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        val pi = PendingIntent.getActivity(this, ("own" + slot).hashCode(), open, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val text = if (number != null) "$name wants to be one of your devices. Tap and compare the number $number."
            else "$name was added to your devices on $via. Tap to say yes on this phone too."
        try {
            getSystemService(NotificationManager::class.java).notify(("own$slot$name").hashCode(), Notification.Builder(this, CH_MESSAGES)
                .setSmallIcon(android.R.drawable.ic_dialog_info).setContentTitle("Is this device yours?").setContentText(text)
                .setStyle(Notification.BigTextStyle().bigText(text)).setContentIntent(pi).setAutoCancel(true).build())
        } catch (e: SecurityException) {
        }
    }

    /** Someone asks to join a network this phone is an admin of: a notification that opens the question. */
    private fun askedToJoin(slot: String, name: String, check: String) {
        val open = Intent(this, MainActivity::class.java).putExtra("slot", slot)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        val pi = PendingIntent.getActivity(this, ("ask" + slot).hashCode(), open, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val text = "$name asks to join \"${networkName(slot)}\". Tap to allow it or say no (its number: $check)."
        val n = Notification.Builder(this, CH_MESSAGES)
            .setSmallIcon(android.R.drawable.ic_dialog_info)
            .setContentTitle("Someone wants to join")
            .setContentText(text)
            .setStyle(Notification.BigTextStyle().bigText(text))
            .setContentIntent(pi)
            .setAutoCancel(true)
            .build()
        try {
            getSystemService(NotificationManager::class.java).notify(("ask" + slot).hashCode(), n)
        } catch (e: SecurityException) {
        }
    }

    /** A received file also goes in Downloads/Server Link/<sender>, where the phone's apps find it. */
    private fun publish(path: String, sender: String) {
        try {
            val f = File(path)
            val values = ContentValues().apply {
                put(MediaStore.Downloads.DISPLAY_NAME, f.name)
                put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/Server Link/" + org.mcos.serverlink.core.safeName(sender, "machine"))
                put(MediaStore.Downloads.IS_PENDING, 1)
            }
            val uri = contentResolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values) ?: return
            contentResolver.openOutputStream(uri)?.use { out -> f.inputStream().use { it.copyTo(out) } }
            contentResolver.update(uri, ContentValues().apply { put(MediaStore.Downloads.IS_PENDING, 0) }, null, null)
            synchronized(this) {
                val all = uris()
                all[path] = uri.toString()
                File(filesDir, "uris.json").writeText(Json.dumps(all))
            }
        } catch (e: Exception) {
        }
    }

    fun uris(): MutableMap<String, Any?> = try { Json.obj(File(filesDir, "uris.json").readText()) } catch (e: Exception) { LinkedHashMap() }

    fun uriOf(path: String): Uri? = uris()[path].asStr().ifEmpty { null }?.let { Uri.parse(it) }

    fun background(work: () -> Unit, done: (String?) -> Unit = {}) {
        Thread {
            val error = try {
                work(); null
            } catch (e: Exception) {
                e.message ?: e.toString()
            }
            main.post { done(error) }
        }.start()
    }
}
