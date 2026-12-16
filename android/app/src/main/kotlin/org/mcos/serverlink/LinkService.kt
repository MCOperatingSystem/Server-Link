// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.app.Notification
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder

/**
 * Keeps the phone reachable while it's in a network: answers the computers, keeps the
 * plan up to date, finds the machines on the Wi-Fi. A small "Staying connected"
 * notification shows it's on (Android needs one).
 */
class LinkService : Service() {
    companion object {
        fun start(context: Context) {
            try {
                context.startForegroundService(Intent(context, LinkService::class.java))
            } catch (e: Exception) {  // (Android doesn't allow it from the background right now: next time)
            }
        }

        fun restart(context: Context) {
            context.stopService(Intent(context, LinkService::class.java))
            if (App.app.node.network() != null) start(context)
        }
    }

    private var discovery: Discovery? = null
    private var multicast: WifiManager.MulticastLock? = null
    @Volatile private var running = false
    private var netCallback: ConnectivityManager.NetworkCallback? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        val n = Notification.Builder(this, App.CH_SERVICE)
            .setSmallIcon(android.R.drawable.stat_sys_data_bluetooth)
            .setContentTitle("Server Link")
            .setContentText("Connected to your home network: messages and files can reach this phone.")
            .setContentIntent(open)
            .setOngoing(true)
            .build()
        if (Build.VERSION.SDK_INT >= 34) startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        else startForeground(1, n)
        if (!running) begin()
        return START_STICKY
    }

    private fun begin() {
        val node = App.app.node
        if (node.network() == null) {
            stopSelf()
            return
        }
        running = true
        multicast = (applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager)
            .createMulticastLock("server-link").apply { setReferenceCounted(false); acquire() }
        App.app.background({
            node.stop()
            node.serve()
        }) { error ->
            if (error != null) App.app.changed()
            discovery = Discovery(this, node).also { it.start() }
        }
        Thread {
            var n = 0
            var admin = node.hasCode()
            while (running) {
                try {
                    if (node.network() == null) break
                    node.syncPlans()
                    if (node.hasCode() != admin) {  // (became an admin, or not any more: tell the Wi-Fi)
                        admin = !admin
                        android.os.Handler(mainLooper).post { discovery?.restart() }
                    }
                } catch (e: Exception) {
                }
                n++
                try { Thread.sleep(if (n < 20) 2000 else 5000) } catch (e: InterruptedException) { break }
            }
        }.start()
        // a new Wi-Fi: announce again where this phone is
        val cm = getSystemService(ConnectivityManager::class.java)
        netCallback = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) { discovery?.restart() }
        }.also { cm.registerDefaultNetworkCallback(it) }
    }

    override fun onDestroy() {
        running = false
        discovery?.stop()
        App.app.node.stop()
        try { multicast?.release() } catch (e: Exception) {}
        netCallback?.let { try { getSystemService(ConnectivityManager::class.java).unregisterNetworkCallback(it) } catch (e: Exception) {} }
        super.onDestroy()
    }
}
