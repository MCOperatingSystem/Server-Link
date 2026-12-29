// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.content.Intent
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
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
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.AdminPanelSettings
import androidx.compose.material.icons.rounded.Call
import androidx.compose.material.icons.rounded.ChevronRight
import androidx.compose.material.icons.rounded.ContentCopy
import androidx.compose.material.icons.rounded.Edit
import androidx.compose.material.icons.rounded.Forum
import androidx.compose.material.icons.rounded.PersonRemove
import androidx.compose.material.icons.rounded.QrCode2
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.Share
import androidx.compose.material.icons.rounded.SmartToy
import androidx.compose.material.icons.rounded.Storage
import androidx.compose.material.icons.rounded.Usb
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import org.mcos.serverlink.core.Node
import org.mcos.serverlink.core.Spares
import org.mcos.serverlink.core.Ways
import org.mcos.serverlink.core.asBool
import org.mcos.serverlink.core.asMap
import org.mcos.serverlink.core.asStr

/** A machine of the network, as the screens show it. nas/connectedAi: what it does for the network. */
data class Machine(val id: String, val name: String, val kind: String, val admin: Boolean, val creator: Boolean,
                   val me: Boolean, val online: Boolean, val ai: Boolean, val nas: Boolean = false,
                   val connectedAi: Boolean = false, val serverAi: Boolean = false)

fun machinesOf(node: Node): List<Machine> {
    val plan = node.plan()
    val admins = node.admins(plan)
    return plan["members"].asMap().mapNotNull { (d, v) ->
        val m = v.asMap()
        val claimed = Spares.claimedName(node, d)
        if (m["spare"].asBool() && claimed == null) return@mapNotNull null  // (a free place nobody took)
        val st = node.peerState(d)
        val nasOn = plan["network"].asMap()["nas"] != false
        Machine(d, claimed ?: m["name"].asStr("?"), m["kind"].asStr("pc"), d in admins, d == plan["admin"], d == node.device,
            node.online(d), m["ai_contact"].asBool(), nasOn && st["nas"].asBool() && m["kind"] != "phone",
            st["ai"].asMap()["on"].asBool(), m["roles"].asMap()["ai"].asBool())
    }.sortedWith(compareBy({ !it.me }, { it.kind == "phone" }, { it.name.lowercase() }))
}

/** This phone's address on the Wi-Fi (others can join with it). */
fun lanAddress(): String? = try {
    java.net.NetworkInterface.getNetworkInterfaces().toList().filter { it.isUp && !it.isLoopback }
        .flatMap { it.inetAddresses.toList() }.firstOrNull { it is java.net.Inet4Address && it.isSiteLocalAddress }?.hostAddress
} catch (e: Exception) {
    null
}

private val Mint = Color(0xFF3DDC97)
private val Sky = Color(0xFF6AA8FF)
private val Violet = Color(0xFFB28CFF)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun NetworkTab(open: (String) -> Unit) {
    val app = App.app
    val node = liveNode()
    val admin = node.isAdmin()
    val machines = machinesOf(node)
    var machineSheet by remember { mutableStateOf<String?>(null) }
    var pickNet by remember { mutableStateOf(false) }
    var addDevice by remember { mutableStateOf(false) }
    val netName = node.plan()["network"].asMap()["name"].asStr("Your network")
    val messengerOn = node.plan()["network"].asMap()["messenger"] != false
    val nas = machines.filter { it.nas }
    val ai = machines.firstOrNull { it.connectedAi }

    LazyColumn(Modifier.fillMaxSize()) {
        item {
            Box {
                ScreenHeader(netName, onTitle = { pickNet = true })
                DropdownMenu(expanded = pickNet, onDismissRequest = { pickNet = false }) {
                    for (slot in app.slots()) DropdownMenuItem(text = { Text(app.networkName(slot)) },
                        onClick = { pickNet = false; app.switchTo(slot) })
                    HorizontalDivider()
                    DropdownMenuItem(text = { Text("Join or make another network") }, onClick = { pickNet = false; app.addNetwork() })
                }
            }
        }
        item { Hero(machines, admin) { addDevice = true } }
        item { Box(Modifier.padding(horizontal = 16.dp)) { AsksCard(node) } }
        item { Column(Modifier.padding(horizontal = 16.dp)) { CableCard() } }
        item {
            SectionTitle("What it does", Modifier.padding(start = 16.dp))
            Column(Modifier.padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    RoleTile(Icons.Rounded.Forum, Sky, "Messenger", if (messengerOn) "Everyone" else "Off", messengerOn,
                        Modifier.weight(1f)) { open("messenger") }
                    RoleTile(Icons.Rounded.Storage, Mint, "NAS", when (nas.size) {
                        0 -> "No computer yet"
                        1 -> "1 copy"
                        else -> "${nas.size} copies"
                    }, nas.isNotEmpty(), Modifier.weight(1f)) { open("nas") }
                }
                RoleTile(Icons.Rounded.SmartToy, Violet, "Connected AI",
                    ai?.let { "${it.name} runs the AI for every computer" }
                        ?: "Turn it on in Server Link on the computer with the best graphics card",
                    ai != null, Modifier.fillMaxWidth(), wide = true, onClick = null)
            }
        }
        item { SectionTitle("Devices · ${machines.size}", Modifier.padding(start = 16.dp)) }
        item {
            Group(Modifier.padding(horizontal = 16.dp)) {
                for (m in machines) Item(m.name + if (m.me) " (this phone)" else "",
                    subtitle = listOfNotNull(
                        if (m.online) "Online" else "Not seen lately",
                        if (m.nas) "NAS" else null,
                        if (m.connectedAi) "AI" else null,
                        if (m.creator) "made the network" else if (m.admin) "admin" else null).joinToString(" · "),
                    lead = {
                        Box {
                            Avatar(m.name, 44, icon = kindIcon(m.kind))
                            Box(Modifier.align(Alignment.BottomEnd)) { Dot(m.online, 14) }
                        }
                    },
                    onClick = { machineSheet = m.id }) {
                    Icon(Icons.Rounded.ChevronRight, contentDescription = null, tint = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }
        item { ThisPhoneCard(node, open) }
        item { Spacer(Modifier.height(32.dp)) }
    }
    machineSheet?.let { id -> machines.firstOrNull { it.id == id }?.let { MachineSheet(node, it) { machineSheet = null } } ?: run { machineSheet = null } }
    if (addDevice) AddDeviceSheet(node) { addDevice = false }
}

/** The network at a glance: how many devices are on, and the button to add one. */
@Composable
private fun Hero(machines: List<Machine>, admin: Boolean, add: () -> Unit) {
    val on = machines.count { it.online }
    val c = MaterialTheme.colorScheme
    Box(Modifier.padding(horizontal = 16.dp).fillMaxWidth().clip(RoundedCornerShape(28.dp))
        .background(Brush.linearGradient(listOf(c.primaryContainer, c.secondaryContainer)))
        .padding(22.dp)) {
        Column {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Dot(on > 1, 12)
                Text("  " + if (on > 1) "Connected" else "Waiting for the others", style = MaterialTheme.typography.labelLarge,
                    color = c.onPrimaryContainer)
            }
            Spacer(Modifier.height(10.dp))
            Text("$on of ${machines.size} online", style = MaterialTheme.typography.headlineLarge, color = c.onPrimaryContainer)
            Text("End-to-end encrypted (AES-256), also at home", style = MaterialTheme.typography.bodyMedium,
                color = c.onPrimaryContainer.copy(alpha = 0.75f))
            if (admin) {
                Spacer(Modifier.height(16.dp))
                Button(onClick = add, shape = RoundedCornerShape(16.dp), modifier = Modifier.height(48.dp)) {
                    Icon(Icons.Rounded.QrCode2, contentDescription = null, modifier = Modifier.size(20.dp))
                    Text("  Add a device")
                }
            }
        }
    }
}

/** One thing the network does: a tile with its icon, and whether it's on. */
@Composable
private fun RoleTile(icon: ImageVector, color: Color, title: String, text: String, on: Boolean, modifier: Modifier,
                     wide: Boolean = false, onClick: (() -> Unit)?) {
    val c = MaterialTheme.colorScheme
    Column(modifier.clip(RoundedCornerShape(24.dp)).background(c.surfaceContainerLow)
        .then(if (onClick != null) Modifier.clickable(onClick = onClick) else Modifier).padding(16.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            IconBadge(icon, if (on) color else c.onSurfaceVariant, 44)
            Spacer(Modifier.weight(1f))
            Tag(if (on) "ON" else "OFF", if (on) color else c.onSurfaceVariant)
        }
        Spacer(Modifier.height(14.dp))
        Text(title, style = MaterialTheme.typography.titleMedium)
        Text(text, style = MaterialTheme.typography.bodyMedium, color = c.onSurfaceVariant,
            maxLines = if (wide) 3 else 1, overflow = TextOverflow.Ellipsis)
    }
}

/** On a computer's USB cable: Android only lets data for apps through it with USB tethering on. */
fun cableUnused(context: android.content.Context): Boolean {
    val usb = context.registerReceiver(null, android.content.IntentFilter("android.hardware.usb.action.USB_STATE"))
    return usb?.getBooleanExtra("connected", false) == true && Ways.adapters().none { it.kind == "cable" }
}

@Composable
private fun CableCard() {
    val context = LocalContext.current
    App.app.version.intValue  // (looked at again on every change)
    if (!cableUnused(context)) return
    Spacer(Modifier.height(12.dp))
    InfoCard {
        Text("Use the USB cable too", style = MaterialTheme.typography.titleMedium)
        Spacer(Modifier.height(4.dp))
        Muted("Files then go over the cable and Wi-Fi at the same time. Turn on USB tethering on the next screen, and leave Wi-Fi on.")
        Button(onClick = {
            try { context.startActivity(Intent("android.settings.TETHER_SETTINGS")) }
            catch (e: Exception) { context.startActivity(Intent(android.provider.Settings.ACTION_WIRELESS_SETTINGS)) }
        }, shape = RoundedCornerShape(14.dp), modifier = Modifier.padding(top = 10.dp)) { Text("Open the setting") }
    }
}

/** Someone asks to join without the code: the admin allows it or not. */
@Composable
private fun AsksCard(node: Node) {
    if (!node.isAdmin()) return
    for ((rid, a) in node.waitingAsks()) {
        Spacer(Modifier.height(12.dp))
        InfoCard(color = MaterialTheme.colorScheme.tertiaryContainer) {
            Text("${a["name"].asStr("A device")} wants to join", style = MaterialTheme.typography.titleMedium)
            Spacer(Modifier.height(4.dp))
            Muted("Allow it only if its screen shows this number:")
            Text(a["check"].asStr(), style = MaterialTheme.typography.displaySmall, fontFamily = FontFamily.Monospace)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 10.dp)) {
                Button(onClick = { work({ node.answerAsk(rid, true) }) }, shape = RoundedCornerShape(14.dp)) { Text("Allow") }
                OutlinedButton(onClick = { work({ node.answerAsk(rid, false) }) }, shape = RoundedCornerShape(14.dp)) { Text("Say no") }
            }
        }
    }
}

/** Add a device: a QR code to scan with its camera, or the code to type. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun AddDeviceSheet(node: Node, close: () -> Unit) {
    val context = LocalContext.current
    val clip = LocalClipboardManager.current
    var confirm by remember { mutableStateOf(false) }
    val code = node.code()
    val netName = node.plan()["network"].asMap()["name"].asStr()
    val addr = lanAddress()
    ModalBottomSheet(onDismissRequest = close, containerColor = MaterialTheme.colorScheme.surfaceContainerLow) {
        Column(Modifier.fillMaxWidth().padding(horizontal = 24.dp).padding(bottom = 32.dp),
            horizontalAlignment = Alignment.CenterHorizontally) {
            Text("Add a device", style = MaterialTheme.typography.headlineSmall)
            Spacer(Modifier.height(4.dp))
            Muted("On the other phone, open Server Link and tap Scan QR code.", Modifier.padding(bottom = 18.dp))
            if (code == null) Muted("Getting the code from another admin…")
            else {
                Box(Modifier.clip(RoundedCornerShape(24.dp)).background(Color.White).padding(16.dp)) {
                    QrImage(joinLink(code, netName, listOfNotNull(addr), node.port), 220)
                }
                Spacer(Modifier.height(18.dp))
                Muted("Or type this code:")
                Text(code, style = MaterialTheme.typography.headlineMedium, fontFamily = FontFamily.Monospace,
                    textAlign = TextAlign.Center)
                Spacer(Modifier.height(14.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    FilledTonalButton(onClick = { clip.setText(AnnotatedString(code)) }) {
                        Icon(Icons.Rounded.ContentCopy, null, Modifier.size(18.dp)); Text("  Copy")
                    }
                    FilledTonalButton(onClick = {
                        context.startActivity(Intent.createChooser(Intent(Intent.ACTION_SEND).setType("text/plain")
                            .putExtra(Intent.EXTRA_TEXT, "Join \"$netName\" in Server Link with the code $code"), "Share the code"))
                    }) { Icon(Icons.Rounded.Share, null, Modifier.size(18.dp)); Text("  Share") }
                    FilledTonalButton(onClick = { confirm = true }) {
                        Icon(Icons.Rounded.Refresh, null, Modifier.size(18.dp)); Text("  New")
                    }
                }
                if (addr != null) Muted("Can't find the network? This phone's address: $addr:${node.port}", Modifier.padding(top = 14.dp))
            }
        }
    }
    if (confirm) Confirm("Make a new code? The old one and its QR code stop working. Devices already in the network stay in.", "New code") {
        confirm = false
        if (it) work({ node.newCode() })
    }
}

/** Older networks' channels to this phone (besides Messenger's), if there are any. */
@Composable
private fun ThisPhoneCard(node: Node, open: (String) -> Unit) {
    val context = LocalContext.current
    val mine = node.myChannels().filter { it.value["messenger"] != true && it.value["nas"] != true }
    if (mine.isEmpty()) return
    SectionTitle("Also on this phone", Modifier.padding(start = 16.dp))
    Group(Modifier.padding(horizontal = 16.dp)) {
        for ((cid, ch) in mine) {
            val type = ch["type"].asStr()
            val other = ch["other"].asStr()
            Item(ch["name"].asStr().ifEmpty { kindName(type) },
                subtitle = if (other.isEmpty()) "Not connected yet" else "${kindName(type)} · ${node.nameOf(other)}",
                lead = { Tag(kindName(type), kindColor(type)) },
                onClick = if (other.isEmpty() || type == "input") null else ({
                    when (type) {
                        "video", "audio" -> context.startActivity(Intent(context, LiveActivity::class.java).putExtra("channel", cid))
                        else -> open("channel:$cid")
                    }
                }))
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun MachineSheet(node: Node, m: Machine, close: () -> Unit) {
    val admin = node.isAdmin()
    val creator = node.isCreator()
    var renaming by remember { mutableStateOf(false) }
    var removing by remember { mutableStateOf(false) }
    val state = node.peerState(m.id)
    val context = LocalContext.current
    val c = MaterialTheme.colorScheme
    ModalBottomSheet(onDismissRequest = close, containerColor = c.surfaceContainerLow) {
        Column(Modifier.padding(horizontal = 20.dp).padding(bottom = 32.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Avatar(m.name, 60, icon = kindIcon(m.kind))
                Column(Modifier.padding(start = 16.dp)) {
                    Text(m.name, style = MaterialTheme.typography.headlineSmall)
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Dot(m.online, 12)
                        Text("  " + when (m.kind) { "phone" -> "Phone"; "server" -> "Server"; else -> "Computer" } +
                            (if (m.online) " · online" else " · not seen lately") +
                            (state["app_version"].asStr().takeIf { it.isNotEmpty() }?.let { " · v$it" } ?: ""),
                            style = MaterialTheme.typography.bodyMedium, color = c.onSurfaceVariant)
                    }
                }
            }
            Spacer(Modifier.height(18.dp))
            Group {
                val over = if (m.me || !m.online) "" else node.waysText(m.id)
                if (over.isNotEmpty()) Item("Files go over", over + if ("+" in over) ", at the same time" else "", icon = Icons.Rounded.Usb, tint = Mint)
                if (!m.me && m.kind != "server") Item("Call", "Rings there, also in Do Not Disturb on a phone", icon = Icons.Rounded.Call, tint = Mint,
                    onClick = { close(); CallActivity.call(context, m.id) })
                Item("Messenger", "Can message everyone", icon = Icons.Rounded.Forum, tint = Sky)
                if (m.kind != "phone") Item("NAS", if (m.nas) "Keeps a copy of the shared folder" else "Off (turned on in Server Link there)",
                    icon = Icons.Rounded.Storage, tint = if (m.nas) Mint else c.onSurfaceVariant)
                if (m.kind != "phone") Item("Connected AI",
                    if (m.connectedAi) state["ai"].asMap()["problem"].asStr().ifEmpty { "Runs the AI for every computer" } else "Off",
                    icon = Icons.Rounded.SmartToy, tint = if (m.connectedAi) Violet else c.onSurfaceVariant)
            }
            if (admin) {
                SectionTitle("Admin")
                Group {
                    Item("Rename", icon = Icons.Rounded.Edit, tint = c.secondary, onClick = { renaming = true })
                    if (m.kind == "server") Item(if (m.serverAi) "Stop being the network's AI" else "Make it the network's AI",
                        icon = Icons.Rounded.SmartToy, tint = Violet, onClick = { work({ node.setRole(m.id, "ai", !m.serverAi) }) })
                    if (creator && !m.creator) Item(if (m.admin) "Not an admin any more" else "Make it an admin too",
                        icon = Icons.Rounded.AdminPanelSettings, tint = c.secondary, onClick = { work({ node.setAdmin(m.id, !m.admin) }) })
                    if (!m.me && (creator || !m.admin)) Item("Take it out of the network", icon = Icons.Rounded.PersonRemove,
                        tint = c.error, titleColor = c.error, onClick = { removing = true })
                }
            }
        }
    }
    if (renaming) AskText("Rename", m.name, "Name") { n -> renaming = false; if (n != null) work({ node.renameMember(m.id, n) }) }
    if (removing) Confirm("Take ${m.name} out of the network? It needs the code to come back.", "Take it out") {
        removing = false
        if (it) { work({ node.removeMember(m.id) }); close() }
    }
}
