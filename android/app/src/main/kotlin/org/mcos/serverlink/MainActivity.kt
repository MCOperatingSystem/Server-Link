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
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Devices
import androidx.compose.material.icons.rounded.Forum
import androidx.compose.material.icons.rounded.Hub
import androidx.compose.material.icons.rounded.Settings
import androidx.compose.material.icons.rounded.Storage
import androidx.compose.material3.Badge
import androidx.compose.material3.BadgedBox
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBarItemDefaults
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
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay

/** The tabs, like Server Link on a computer: Network first, then Messenger, NAS, My devices and Settings. */
enum class Tab(val label: String) { Network("Network"), Messenger("Messenger"), Nas("NAS"), Devices("My devices"), Settings("Settings") }

class MainActivity : ComponentActivity() {
    private val app get() = App.app
    /** A chat to open (from a notification): device or channel id. */
    private val openChat = mutableStateOf<String?>(null)
    private val openTab = mutableStateOf<Tab?>(null)

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        take(intent)
        setContent { ServerLinkTheme { Root(openChat, openTab = openTab) } }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        take(intent)
    }

    private fun take(intent: Intent?) {
        intent?.getStringExtra("tab")?.let { t -> openTab.value = Tab.entries.firstOrNull { it.name == t }; intent.removeExtra("tab") }
        intent?.getStringExtra("slot")?.let { if (it != app.current) app.switchTo(it); intent.removeExtra("slot") }
        intent?.getStringExtra("device")?.let { openChat.value = "device:$it"; intent.removeExtra("device") }
        intent?.data?.takeIf { it.scheme == "serverlink" }?.let { uri ->  // (a join QR code read by the camera app)
            intent.data = null
            if (app.node.network() == null) app.pendingJoin.value = uri.toString()
            else { app.addNetwork(); app.pendingJoin.value = uri.toString() }
        }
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
fun Root(openChat: androidx.compose.runtime.MutableState<String?>, start: Tab = Tab.Network, openTab: androidx.compose.runtime.MutableState<Tab?>? = null) {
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
    openTab?.value?.let { tab = it; chat = null; openTab.value = null }
    openChat.value?.let { chat = it; tab = Tab.Messenger; openChat.value = null }
    val shown = chat
    if (shown != null && shown.startsWith("files:")) {
        val d = shown.removePrefix("files:")
        val src = androidx.compose.runtime.remember(d, node) { filesOf(node, d) }
        androidx.compose.material3.Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.surface) { FileBrowser(src) { chat = null } }
        return
    }
    if (shown != null) {
        BackHandler { chat = null }
        ChatScreen(device = shown.removePrefix("device:").takeIf { shown.startsWith("device:") },
            channel = shown.removePrefix("channel:").takeIf { shown.startsWith("channel:") }) { chat = null }
        return
    }
    BackHandler(enabled = tab != Tab.Network) { tab = Tab.Network }
    val questions = node.own.asks().size
    val waiting = node.messages().count { it["waiting"] == true }
    Scaffold(containerColor = MaterialTheme.colorScheme.surface, bottomBar = {
        NavigationBar(containerColor = MaterialTheme.colorScheme.surfaceContainerLow, tonalElevation = 0.dp) {
            for (t in Tab.entries) NavigationBarItem(selected = tab == t, onClick = { tab = t },
                colors = NavigationBarItemDefaults.colors(indicatorColor = MaterialTheme.colorScheme.primaryContainer,
                    selectedIconColor = MaterialTheme.colorScheme.onPrimaryContainer),
                icon = {
                    BadgedBox(badge = { if (t == Tab.Messenger && waiting > 0) Badge { Text("$waiting") }
                        else if (t == Tab.Devices && questions > 0) Badge { Text("$questions") } }) {
                        Icon(when (t) {
                            Tab.Network -> Icons.Rounded.Hub
                            Tab.Messenger -> Icons.Rounded.Forum
                            Tab.Nas -> Icons.Rounded.Storage
                            Tab.Devices -> Icons.Rounded.Devices
                            Tab.Settings -> Icons.Rounded.Settings
                        }, contentDescription = null)
                    }
                },
                label = { Text(t.label, maxLines = 1, softWrap = false) })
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
                Tab.Devices -> DevicesTab(open = { chat = it })
                Tab.Settings -> SettingsTab()
            }
        }
    }
}
