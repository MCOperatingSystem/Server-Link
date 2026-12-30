// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.Manifest
import android.annotation.SuppressLint
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.os.storage.StorageManager
import android.provider.ContactsContract
import android.telecom.TelecomManager
import android.telephony.TelephonyManager
import java.io.File

/**
 * The phone's own calls: this person's computers hear that it rings and who it is (Own.line), and can
 * decline it. The talking itself goes over Bluetooth, from the phone to a computer it's paired with: Android
 * doesn't let any app hear a phone call.
 */
class PhoneLine : BroadcastReceiver() {
    companion object {
        val PERMISSIONS = arrayOf(Manifest.permission.READ_PHONE_STATE, Manifest.permission.READ_CALL_LOG,
            Manifest.permission.READ_CONTACTS, Manifest.permission.ANSWER_PHONE_CALLS)
        private var id = ""
        private var number = ""
        private var last = ""

        fun allowed(context: Context, permission: String) = context.checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED

        /** Declines the call that rings now. null when done, else why not. */
        @SuppressLint("MissingPermission")
        fun decline(context: Context): String? {
            if (!allowed(context, Manifest.permission.ANSWER_PHONE_CALLS))
                return "The phone doesn't let Server Link decline calls: allow it on the phone (Server Link, My devices)."
            return try {
                @Suppress("DEPRECATION")
                if (context.getSystemService(TelecomManager::class.java).endCall()) null else "The phone didn't decline it."
            } catch (e: Exception) { "The phone didn't decline it: ${e.message}" }
        }

        private fun nameOf(context: Context, number: String): String {
            if (number.isEmpty() || !allowed(context, Manifest.permission.READ_CONTACTS)) return ""
            return try {
                context.contentResolver.query(Uri.withAppendedPath(ContactsContract.PhoneLookup.CONTENT_FILTER_URI, Uri.encode(number)),
                    arrayOf(ContactsContract.PhoneLookup.DISPLAY_NAME), null, null, null)?.use { if (it.moveToFirst()) it.getString(0) else null } ?: ""
            } catch (e: Exception) { "" }
        }
    }

    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != TelephonyManager.ACTION_PHONE_STATE_CHANGED) return
        val state = when (intent.getStringExtra(TelephonyManager.EXTRA_STATE)) {
            TelephonyManager.EXTRA_STATE_RINGING -> "ringing"
            TelephonyManager.EXTRA_STATE_OFFHOOK -> "active"
            TelephonyManager.EXTRA_STATE_IDLE -> "idle"
            else -> return
        }
        @Suppress("DEPRECATION")
        val from = intent.getStringExtra(TelephonyManager.EXTRA_INCOMING_NUMBER).orEmpty()
        // (Android says it twice: without the number first)
        if (state == last && (from.isEmpty() || from == number)) return
        if (state == "ringing" && last != "ringing") { id = java.lang.Long.toHexString(System.currentTimeMillis()); number = "" }
        last = state
        if (from.isNotEmpty()) number = from
        val (i, n) = id to number
        val wait = goAsync()
        Thread {
            try {
                val name = nameOf(context, n)
                for (node in App.app.nodes.values) if (node.network() != null) node.own.line(state, i, name, n)
                Thread.sleep(1500)
            } catch (e: Exception) {
            } finally {
                wait.finish()
            }
        }.start()
    }
}

/** What this phone shows its owner's other devices, once that's allowed: its storage and memory cards. */
object PhoneFiles {
    fun allowed(context: Context): Boolean =
        if (Build.VERSION.SDK_INT >= 30) try { Environment.isExternalStorageManager() } catch (e: RuntimeException) { false }  // (no storage there)
        else context.checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED

    @Suppress("DEPRECATION")
    fun places(context: Context): Map<String, File> {
        if (!allowed(context)) return emptyMap()
        val out = linkedMapOf("Phone storage" to Environment.getExternalStorageDirectory())
        if (Build.VERSION.SDK_INT >= 30) for (v in context.getSystemService(StorageManager::class.java).storageVolumes)
            v.directory?.takeIf { !v.isPrimary }?.let { out[(v.getDescription(context) ?: "Memory card").replace('/', ' ')] = it }
        return out
    }
}
