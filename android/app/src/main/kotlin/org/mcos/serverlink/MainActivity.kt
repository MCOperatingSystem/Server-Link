// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Email
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Share
import androidx.compose.material3.Icon
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import kotlinx.coroutines.delay

/** The tabs, like Server Link on a computer: Network first, then Messenger, NAS and Settings. */
enum class Tab(val label: String) { Network("Network"), Messenger("Messenger"), Nas("NAS"), Settings("Settings") }

class MainActivity : ComponentActivity() {
    private val app get() = App.app
    /** A chat to open (from a notification): device or channel id. */
    private val openChat = mutableStateOf<String?>(null)

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        take(intent)
        setContent { ServerLinkTheme { Root(openChat) } }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        take(intent)
    }

    private fun take(intent: Intent?) {
        intent?.getStringExtra("slot")?.let { if (it != app.current) app.switchTo(it); intent.removeExtra("slot") }
        intent?.getStringExtra("device")?.let { openChat.value = "device:$it"; intent.removeExtra("device") }
    }

    override fun onResume() {
        super.onResume()
        if (app.anyNetwork()) LinkService.start(this)
        app.changed()
    }
}

/** Something running in the background; a problem shows as a short message. */
fun work(job: () -> Unit, done: () -> Unit = {}) {
    App.app.background(job) { error ->
        if (error != null) Toast.makeText(App.app, error, Toast.LENGTH_LONG).show()
        done()
    }
}

@Composable
fun Root(openChat: androidx.compose.runtime.MutableState<String?>, start: Tab = Tab.Network) {
    val node = liveNode()
    // the "online" dots and the waiting messages change without a file changing: look again now and then
    LaunchedEffect(Unit) {
        while (true) {
            delay(4000)
            App.app.version.intValue++
        }
    }
    if (node.network() == null) {
        JoinScreen()
        return
    }
    var tab by rememberSaveable { mutableStateOf(start) }
    var chat by rememberSaveable { mutableStateOf<String?>(null) }
    openChat.value?.let { chat = it; tab = Tab.Messenger; openChat.value = null }
    val shown = chat
    if (shown != null) {
        BackHandler { chat = null }
        ChatScreen(device = shown.removePrefix("device:").takeIf { shown.startsWith("device:") },
            channel = shown.removePrefix("channel:").takeIf { shown.startsWith("channel:") }) { chat = null }
        return
    }
    BackHandler(enabled = tab != Tab.Network) { tab = Tab.Network }
    val waiting = node.messages().count { it["waiting"] == true }
    Scaffold(bottomBar = {
        NavigationBar {
            for (t in Tab.entries) NavigationBarItem(selected = tab == t, onClick = { tab = t },
                icon = {
                    Icon(when (t) {
                        Tab.Network -> Icons.Filled.Share
                        Tab.Messenger -> Icons.Filled.Email
                        Tab.Nas -> Icons.Filled.Home
                        Tab.Settings -> Icons.Filled.Settings
                    }, contentDescription = null)
                },
                label = { Text(if (t == Tab.Messenger && waiting > 0) "Messenger ($waiting)" else t.label) })
        }
    }) { pad ->
        Box(Modifier.padding(pad)) {
            when (tab) {
                Tab.Network -> NetworkTab(open = {
                    when (it) {
                        "messenger" -> tab = Tab.Messenger
                        "nas" -> tab = Tab.Nas
                        else -> chat = it
                    }
                })
                Tab.Messenger -> MessengerTab(open = { chat = it })
                Tab.Nas -> NasTab()
                Tab.Settings -> SettingsTab()
            }
        }
    }
}
