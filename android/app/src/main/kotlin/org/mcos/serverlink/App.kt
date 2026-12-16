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

    lateinit var node: Node
    private val main = Handler(Looper.getMainLooper())
    private val listeners = mutableListOf<() -> Unit>()
    @Volatile var openChat: String? = null  // (the contact whose chat is on screen: no notification for it)
    @Volatile var leftWhy: String? = null

    override fun onCreate() {
        super.onCreate()
        app = this
        node = Node(File(filesDir, "server-link"), object : Node.Events() {
            override fun message(m: Map<String, Any?>) {
                if (m["sent"] != true) received(m)
                changed()
            }
            override fun changed() = this@App.changed()
            override fun left(why: String) {
                leftWhy = why
                LinkService.restart(this@App)
            }
        })
        node.settings().let { if (it["received"] == null) node.saveSettings(it.also { s -> s["received"] = File(getExternalFilesDir(null) ?: filesDir, "Received").path }) }
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CH_MESSAGES, "Messages and files", NotificationManager.IMPORTANCE_HIGH))
        nm.createNotificationChannel(NotificationChannel(CH_SERVICE, "Staying connected", NotificationManager.IMPORTANCE_MIN))
        if (node.network() != null) LinkService.start(this)
    }

    fun listen(f: () -> Unit) = synchronized(listeners) { listeners.add(f) }
    fun unlisten(f: () -> Unit) = synchronized(listeners) { listeners.remove(f) }

    fun changed() {
        val all = synchronized(listeners) { listeners.toList() }
        main.post { all.forEach { it() } }
    }

    /** Who a channel's other end is. */
    fun otherOf(channel: String?): String? = node.myChannels()[channel]?.get("other").asStr().ifEmpty { null }

    fun contactName(device: String?): String =
        node.contacts()[device]?.get("name").asStr().ifEmpty { node.nameOf(device) }

    private fun received(m: Map<String, Any?>) {
        val who = m["from"].asStr()
        val file = m["file"] as? String
        if (file != null) publish(file, contactName(who))
        if (openChat == who) return
        val text = if (file != null) "sent you ${File(file).name}" else m["text"].asStr()
        val open = Intent(this, ChatActivity::class.java).putExtra("device", who)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        val pi = PendingIntent.getActivity(this, who.hashCode(), open, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val n = Notification.Builder(this, CH_MESSAGES)
            .setSmallIcon(android.R.drawable.stat_notify_chat)
            .setContentTitle(contactName(who))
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
