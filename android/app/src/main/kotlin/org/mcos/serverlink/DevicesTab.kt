// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.Manifest
import android.app.NotificationManager
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Add
import androidx.compose.material.icons.rounded.Call
import androidx.compose.material.icons.rounded.CheckCircle
import androidx.compose.material.icons.rounded.Close
import androidx.compose.material.icons.rounded.Devices
import androidx.compose.material.icons.rounded.DoNotDisturbOn
import androidx.compose.material.icons.rounded.Folder
import androidx.compose.material.icons.rounded.Fullscreen
import androidx.compose.material.icons.rounded.PhoneInTalk
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import org.mcos.serverlink.core.Own
import org.mcos.serverlink.core.PeerError
import org.mcos.serverlink.core.asStr

/** My devices: this person's own computers and phones, their files, and what this phone allows them. */
@Composable
fun DevicesTab(open: (String) -> Unit) {
    val node = liveNode()
    val own = node.own
    val context = LocalContext.current
    val c = MaterialTheme.colorScheme
    val all = machinesOf(node).associateBy { it.id }
    val asks = own.asks()
    val mine = own.devices()
    val waiting = own.waiting()
    var picking by remember { mutableStateOf(false) }
    var naming by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf<String?>(null) }
    var compare by remember { mutableStateOf<Own.Asking?>(null) }
    var removing by remember { mutableStateOf<String?>(null) }

    fun ask(device: String, owner: String?) {
        busy = "Asking ${node.nameOf(device)}…"
        var got: Own.Asking? = null
        App.app.background({ got = own.ask(device, owner) }) { e ->
            busy = null
            if (e != null) Toast.makeText(context, e, Toast.LENGTH_LONG).show() else compare = got
        }
    }

    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState())) {
        val owner = own.owner
        ScreenHeader("My devices", if (owner.isEmpty()) "Your own computers and phones" else "$owner's computers and phones")
        Column(Modifier.padding(horizontal = 16.dp)) {
            for ((d, a) in asks) {
                InfoCard(color = c.tertiaryContainer) {
                    Text("Is ${node.nameOf(d)} yours?", style = MaterialTheme.typography.titleMedium)
                    Spacer(Modifier.height(4.dp))
                    val number = a["number"].asStr()
                    if (number.isNotEmpty()) {
                        Muted("It wants to be one of your devices. Say yes only if it shows this number right now:")
                        Text(number, style = MaterialTheme.typography.displaySmall, fontFamily = FontFamily.Monospace)
                    } else Muted("It was added to your devices on ${node.nameOf(a["via"].asStr())}.")
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 10.dp)) {
                        Button(onClick = { work({ own.answer(d, true) }) }, shape = RoundedCornerShape(14.dp)) { Text("Yes, it's mine") }
                        OutlinedButton(onClick = { work({ own.answer(d, false) }) }, shape = RoundedCornerShape(14.dp)) { Text("No") }
                    }
                }
                Spacer(Modifier.height(12.dp))
            }
            Group {
                if (mine.isEmpty() && waiting.isEmpty()) Item("No other devices yet", "Your devices reach each other's files, and your phone's calls " +
                    "ring on your computers.", icon = Icons.Rounded.Devices, tint = c.onSurfaceVariant)
                // (no "continue" in here: skipping part of a drawn block breaks Compose)
                for (m in mine.mapNotNull { all[it] }) {
                    val d = m.id
                    Item(m.name, if (m.online) "Tap to see its files" else "Not seen lately", lead = {
                        Box {
                            Avatar(m.name, 44, icon = kindIcon(m.kind))
                            Box(Modifier.align(Alignment.BottomEnd)) { Dot(m.online, 14) }
                        }
                    }, onClick = { open("files:$d") }) {
                        Row {
                            if (m.kind != "server") IconButton(onClick = { CallActivity.call(context, d) }) {
                                Icon(Icons.Rounded.Call, "Call ${m.name}", tint = c.primary) }
                            IconButton(onClick = { removing = d }) { Icon(Icons.Rounded.Close, "Not my device any more", tint = c.outline) }
                        }
                    }
                }
                for (d in waiting) Item(node.nameOf(d), "Say yes to this phone there too (Server Link, My devices)",
                    icon = kindIcon(all[d]?.kind ?: "pc"), tint = c.onSurfaceVariant) {
                    IconButton(onClick = { removing = d }) { Icon(Icons.Rounded.Close, "Take it back", tint = c.outline) }
                }
                Item(busy ?: "Add a device of mine", icon = Icons.Rounded.Add, tint = c.primary, onClick = { if (busy == null) picking = true })
            }
            SectionTitle("What this phone allows")
            Allowances(context)
            Spacer(Modifier.height(24.dp))
        }
    }

    if (picking) {
        val left = all.values.filter { !it.me && it.id !in mine }
        AlertDialog(onDismissRequest = { picking = false }, title = { Text("Which one is yours, too?") },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState())) {
                    if (left.isEmpty()) Muted("Every machine of the network is in your group already. Other devices have to join the network first.")
                    for (m in left) TextButton(onClick = {
                        picking = false
                        if (own.owner.isEmpty()) naming = m.id else ask(m.id, null)
                    }, modifier = Modifier.fillMaxWidth()) {
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                            Icon(kindIcon(m.kind), null, Modifier.size(22.dp))
                            Text("  " + m.name)
                        }
                    }
                }
            }, confirmButton = { TextButton(onClick = { picking = false }) { Text("Cancel") } })
    }
    naming?.let { d -> AskText("Your name", "", "Your devices show it") { n -> naming = null; if (n != null) ask(d, n) } }
    compare?.let { a ->
        AlertDialog(onDismissRequest = { compare = null }, title = { Text("Same number?") },
            text = {
                Column {
                    Muted("${node.nameOf(a.device)} shows a number now. Is it this one?")
                    Text(a.number, style = MaterialTheme.typography.displaySmall, fontFamily = FontFamily.Monospace, modifier = Modifier.padding(top = 8.dp))
                }
            },
            confirmButton = { Button(onClick = { compare = null; work({ own.confirm(a) }) }) { Text("Yes, the same") } },
            dismissButton = { TextButton(onClick = { compare = null }) { Text("No") } })
    }
    removing?.let { d ->
        Confirm("Take ${node.nameOf(d)} out of your devices? None of them reaches its files any more, and it doesn't reach theirs.", "Take it out") {
            removing = null
            if (it) work({ own.remove(d) })
        }
    }
}

/** The switches Android wants the person to flip, each with the screen it's on. */
@Composable
fun Allowances(context: Context) {
    val c = MaterialTheme.colorScheme
    val nm = context.getSystemService(NotificationManager::class.java)
    val storage = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { App.app.changed() }
    val line = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { got ->
        if (got.values.any { !it }) openAppSettings(context)
        App.app.changed()
    }
    fun go(vararg intents: Intent) {
        for (i in intents) try { context.startActivity(i); return } catch (e: Exception) { }
    }
    val pkg = Uri.parse("package:${context.packageName}")

    Group {
        Allow("All files on this phone", PhoneFiles.allowed(context), "Your own devices can open them", "Your other devices can't open them yet",
            Icons.Rounded.Folder, Color(0xFFF0A23B)) {
            if (Build.VERSION.SDK_INT >= 30) go(Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, pkg), Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION))
            else storage.launch(Manifest.permission.WRITE_EXTERNAL_STORAGE)
        }
        Allow("Phone calls on my computers", PhoneLine.PERMISSIONS.all { PhoneLine.allowed(context, it) },
            "They show who calls. To talk there, connect this phone with the computer over Bluetooth", "Your computers don't ring when someone calls this phone",
            Icons.Rounded.PhoneInTalk, c.secondary) { line.launch(PhoneLine.PERMISSIONS) }
        Allow("Ring in Do Not Disturb", nm.isNotificationPolicyAccessGranted, "Server Link calls always ring", "Calls ring like an alarm; allow this so they also show up",
            Icons.Rounded.DoNotDisturbOn, c.tertiary) { go(Intent(Settings.ACTION_NOTIFICATION_POLICY_ACCESS_SETTINGS)) }
        if (Build.VERSION.SDK_INT >= 34) Allow("Calls on the lock screen", nm.canUseFullScreenIntent(), "A call fills the screen", "A call is only a small notification",
            Icons.Rounded.Fullscreen, c.primary) { go(Intent(Settings.ACTION_MANAGE_APP_USE_FULL_SCREEN_INTENT, pkg)) }
    }
}

@Composable
private fun GroupScope.Allow(title: String, on: Boolean, yes: String, no: String, icon: androidx.compose.ui.graphics.vector.ImageVector, tint: Color, turnOn: () -> Unit) {
    Item(title, if (on) yes else no, icon = icon, tint = tint, onClick = if (on) null else turnOn) {
        if (on) Icon(Icons.Rounded.CheckCircle, contentDescription = "Allowed", tint = MaterialTheme.colorScheme.primary)
        else TextButton(onClick = turnOn) { Text("Allow") }
    }
}

private fun openAppSettings(context: Context) {
    try { context.startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:${context.packageName}"))) } catch (e: Exception) { }
}

/** Another own device's files, for FileBrowser. */
fun filesOf(node: org.mcos.serverlink.core.Node, device: String): FileSource {
    val own = node.own
    val name = node.nameOf(device)
    return FileSource(name, nas = false,
        list = { own.list(device, it) }, delete = { own.delete(device, it) }, mkdir = { own.mkdir(device, it) },
        download = { path, out -> own.download(device, path, out) },
        upload = { path, size, open -> if ("/" !in path) throw PeerError("Open a folder first.") else own.upload(device, path, size, open) })
}
