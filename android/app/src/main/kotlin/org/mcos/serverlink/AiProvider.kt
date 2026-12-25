// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.app.Activity
import android.app.AlertDialog
import android.content.ContentProvider
import android.content.ContentValues
import android.content.Context
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.database.Cursor
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.ParcelFileDescriptor
import org.mcos.serverlink.core.Json
import org.mcos.serverlink.core.PeerError
import org.mcos.serverlink.core.asStr
import java.io.InputStream
import java.io.OutputStream
import java.security.MessageDigest

/**
 * The network's connected AI for the MCOS AI's app on this phone, with no pairing.
 *
 *   call("status")   -> "json": {"allowed", "network", "ais": [{"id", "name", "ready", "problem", "specs"}]}
 *   call("open", id) -> "stream": a socket that carries one HTTP call to that computer's AI runner,
 *                       or "error": why not, in a sentence
 *
 * An app gets nothing but {"allowed": false} until the person said yes to it once (AllowAiActivity).
 * The AI computer itself refuses every call that isn't about its AI.
 */
class AiProvider : ContentProvider() {
    override fun onCreate() = true

    override fun call(method: String, arg: String?, extras: Bundle?): Bundle {
        val out = Bundle()
        val app = callingPackage
        val allowed = app != null && AiApps.allowed(context!!, app)
        when (method) {
            "status" -> out.putString("json", Json.dumps(
                if (!allowed) linkedMapOf("allowed" to false)
                else linkedMapOf("allowed" to true, "network" to App.app.anyNetwork(), "ais" to ais())))
            "open" -> try {
                if (!allowed) throw PeerError("Server Link doesn't let this app use the AI yet.")
                out.putParcelable("stream", open(arg.asStr()))
            } catch (e: PeerError) {
                out.putString("error", e.message)
            }
        }
        return out
    }

    /** Of every network this phone is in; the id is "network's slot/computer". */
    private fun ais(): List<Map<String, Any?>> = App.app.slots().flatMap { slot ->
        val node = App.app.nodeOf(slot)
        if (node.network() == null) emptyList() else node.networkAis().map { it + ("id" to "$slot/${it["id"]}") }
    }

    private fun open(id: String): ParcelFileDescriptor {
        val slot = id.substringBefore('/')
        if (slot !in App.app.slots()) throw PeerError("This phone isn't in that network anymore.")
        val remote = App.app.nodeOf(slot).openAi(id.substringAfter('/'))
        val (mine, theirs) = ParcelFileDescriptor.createReliableSocketPair()
        val end = {
            try { remote.close() } catch (e: Exception) { }
            try { android.system.Os.shutdown(mine.fileDescriptor, android.system.OsConstants.SHUT_RDWR) } catch (e: Exception) { }
        }
        val input = ParcelFileDescriptor.AutoCloseInputStream(mine)
        // (its own copy, so each side closes once)
        val output = ParcelFileDescriptor.AutoCloseOutputStream(mine.dup())
        // when the app hangs up, the AI computer is hung up on too, so it stops writing
        Thread({ copy(input, remote.getOutputStream()); end(); input.closeQuietly() }, "ai-up").apply { isDaemon = true; start() }
        Thread({ copy(remote.getInputStream(), output); end(); output.closeQuietly() }, "ai-down").apply { isDaemon = true; start() }
        return theirs
    }

    private fun java.io.Closeable.closeQuietly() = try { close() } catch (e: Exception) { }

    private fun copy(from: InputStream, to: OutputStream) {
        val buf = ByteArray(65536)
        try {
            while (true) {
                val n = from.read(buf)
                if (n < 0) return
                to.write(buf, 0, n)
                to.flush()
            }
        } catch (e: Exception) {  // (one side hung up)
        }
    }

    override fun query(uri: Uri, projection: Array<String>?, selection: String?, args: Array<String>?, sort: String?): Cursor? = null
    override fun getType(uri: Uri): String? = null
    override fun insert(uri: Uri, values: ContentValues?): Uri? = null
    override fun delete(uri: Uri, selection: String?, args: Array<String>?) = 0
    override fun update(uri: Uri, values: ContentValues?, selection: String?, args: Array<String>?) = 0
}

/** The apps the person lets use the network's AI, remembered with their signing key. */
object AiApps {
    private fun prefs(c: Context) = c.getSharedPreferences("ai-apps", Context.MODE_PRIVATE)

    private fun key(c: Context, app: String): String? = try {
        val info = c.packageManager.getPackageInfo(app, PackageManager.GET_SIGNING_CERTIFICATES).signingInfo!!
        // (the oldest key it proves to have, so an app that moves to a new key stays allowed)
        val cert = if (info.hasMultipleSigners()) info.apkContentsSigners[0] else info.signingCertificateHistory[0]
        MessageDigest.getInstance("SHA-256").digest(cert.toByteArray()).joinToString("") { "%02x".format(it) }
    } catch (e: Exception) {
        null
    }

    fun allowed(c: Context, app: String): Boolean = key(c, app)?.let { prefs(c).getString(app, null) == it } ?: false

    fun allow(c: Context, app: String) {
        key(c, app)?.let { prefs(c).edit().putString(app, it).apply() }
    }
}

/** "Let MCOS use your home network's AI?", asked once per app (it's opened with startActivityForResult). */
class AllowAiActivity : Activity() {
    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        setResult(RESULT_CANCELED)
        // nothing may be drawn over the question
        if (Build.VERSION.SDK_INT >= 31) try {
            window.setHideOverlayWindows(true)
        } catch (e: SecurityException) {  // (a phone that refuses it still gets the question; covered touches are ignored below)
        }
        val app = callingPackage ?: return finish()
        val name = try {
            packageManager.getApplicationLabel(packageManager.getApplicationInfo(app, 0))
        } catch (e: PackageManager.NameNotFoundException) {
            return finish()
        }
        val dark = resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK == Configuration.UI_MODE_NIGHT_YES
        AlertDialog.Builder(this, if (dark) android.R.style.Theme_DeviceDefault_Dialog_Alert else android.R.style.Theme_DeviceDefault_Light_Dialog_Alert)
            .setTitle("Let $name use your home network's AI?")
            .setMessage("It can chat with the AI on your computers. It can't see your messages or files.")
            .setPositiveButton("Allow") { _, _ ->
                AiApps.allow(this, app)
                setResult(RESULT_OK)
            }
            .setNegativeButton("No", null)
            .setOnDismissListener { finish() }
            .create()
            .apply { window?.decorView?.filterTouchesWhenObscured = true }
            .show()
    }
}
