// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.content.Intent
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.ArrowDropDown
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExtendedFloatingActionButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.ListItem
import androidx.compose.material3.ListItemDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.drawText
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import org.mcos.serverlink.core.Node
import org.mcos.serverlink.core.Spares
import org.mcos.serverlink.core.asBool
import org.mcos.serverlink.core.asMap
import org.mcos.serverlink.core.asStr
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.min
import kotlin.math.sin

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
    }.sortedWith(compareBy({ !it.me }, { it.name.lowercase() }))
}

/** This phone's address on the Wi-Fi (others can join with it). */
fun lanAddress(): String? = try {
    java.net.NetworkInterface.getNetworkInterfaces().toList().filter { it.isUp && !it.isLoopback }
        .flatMap { it.inetAddresses.toList() }.firstOrNull { it is java.net.Inet4Address && it.isSiteLocalAddress }?.hostAddress
} catch (e: Exception) {
    null
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun NetworkTab(open: (String) -> Unit) {
    val app = App.app
    val node = liveNode()
    val admin = node.isAdmin()
    val machines = machinesOf(node)
    var machineSheet by remember { mutableStateOf<String?>(null) }
    var pickNet by remember { mutableStateOf(false) }
    val netName = node.plan()["network"].asMap()["name"].asStr("Your network")
    val messengerOn = node.plan()["network"].asMap()["messenger"] != false

    Scaffold(contentWindowInsets = WindowInsets(0),
        topBar = {
            TopAppBar(title = {
                Row(Modifier.clickable { pickNet = true }, verticalAlignment = Alignment.CenterVertically) {
                    Column {
                        Text(netName, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        Text("${machines.size} machine${if (machines.size == 1) "" else "s"} · ${machines.count { it.online }} on",
                            style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    Icon(Icons.Filled.ArrowDropDown, contentDescription = "Networks on this phone")
                }
                DropdownMenu(expanded = pickNet, onDismissRequest = { pickNet = false }) {
                    for (slot in app.slots()) DropdownMenuItem(text = { Text(app.networkName(slot)) },
                        onClick = { pickNet = false; app.switchTo(slot) })
                    HorizontalDivider()
                    DropdownMenuItem(text = { Text("Join or make another network") }, onClick = { pickNet = false; app.addNetwork() })
                }
            })
        }) { pad ->
        LazyColumn(Modifier.padding(pad).fillMaxSize().padding(horizontal = 16.dp)) {
            item { AsksCard(node) }
            if (admin) item { CodeCard(node) }
            item {
                SectionTitle("What the network does")
                RoleCard("💬", "Messenger", if (messengerOn) "Everyone here can message each other and send files." else "An admin turned it off.",
                    on = messengerOn) { open("messenger") }
                RoleCard("💾", "NAS", machines.filter { it.nas }.let { n ->
                    if (n.isEmpty()) "No computer is a NAS yet. Turn it on in Server Link on a computer."
                    else "${n.joinToString { it.name }} keep${if (n.size == 1) "s" else ""} the shared folder" +
                        (if (n.size > 1) ", each with a copy of it." else ". Make a second one for a backup.") }, on = machines.any { it.nas }) { open("nas") }
                RoleCard("🤖", "Connected AI", machines.firstOrNull { it.connectedAi }?.let {
                    "${it.name} is the network's AI. The computers' MCOS assistant uses it by itself."
                } ?: "No computer is the network's AI yet. Turn it on in Server Link on the computer with the best graphics card.",
                    on = machines.any { it.connectedAi }, onClick = null)
            }
            item { SectionTitle("Machines") }
            items(machines.size) { i ->
                val m = machines[i]
                MachineRow(m) { machineSheet = m.id }
            }
            item { ThisPhoneCard(node, open) }
            item { Spacer(Modifier.height(32.dp)) }
        }
    }
    machineSheet?.let { id -> machines.firstOrNull { it.id == id }?.let { MachineSheet(node, it) { machineSheet = null } } ?: run { machineSheet = null } }
}

/** One thing the network does, and whether it's on. */
@Composable
private fun RoleCard(emoji: String, title: String, text: String, on: Boolean, onClick: (() -> Unit)?) {
    Spacer(Modifier.height(8.dp))
    InfoCard(color = if (on) MaterialTheme.colorScheme.secondaryContainer else MaterialTheme.colorScheme.surfaceContainerLow,
        modifier = if (onClick != null) Modifier.clickable(onClick = onClick) else Modifier) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(emoji, fontSize = 28.sp)
            Column(Modifier.padding(start = 14.dp).weight(1f)) {
                Text(title, style = MaterialTheme.typography.titleMedium)
                Text(text, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            if (on) Text("On", style = MaterialTheme.typography.labelLarge, color = MaterialTheme.colorScheme.primary)
        }
    }
}

@Composable
private fun MachineRow(m: Machine, onClick: () -> Unit) {
    ListItem(modifier = Modifier.clickable(onClick = onClick),
        colors = ListItemDefaults.colors(containerColor = Color.Transparent),
        leadingContent = { Avatar(m.name, 44, emoji = kindEmoji(m.kind)) },
        headlineContent = { Text(m.name + if (m.me) " (this phone)" else "", maxLines = 1, overflow = TextOverflow.Ellipsis) },
        supportingContent = {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Dot(m.online)
                Text(if (m.online) "  On" else "  Not seen lately", style = MaterialTheme.typography.bodySmall)
            }
        },
        trailingContent = {
            Tags(if (m.nas) "NAS" to MaterialTheme.colorScheme.secondary else null,
                if (m.connectedAi) "AI" to MaterialTheme.colorScheme.tertiary else null,
                if (m.creator) "Made it" to MaterialTheme.colorScheme.primary else if (m.admin) "Admin" to MaterialTheme.colorScheme.primary else null)
        })
}

/** Someone asks to join without the code: the admin allows it or not. */
@Composable
private fun AsksCard(node: Node) {
    if (!node.isAdmin()) return
    val asks = node.waitingAsks()
    for ((rid, a) in asks) {
        Spacer(Modifier.height(12.dp))
        InfoCard(color = MaterialTheme.colorScheme.tertiaryContainer) {
            Text("${a["name"].asStr("A machine")} wants to join", style = MaterialTheme.typography.titleMedium)
            Spacer(Modifier.height(4.dp))
            Muted("Allow it only if its screen shows this number:")
            Text(a["check"].asStr(), style = MaterialTheme.typography.headlineMedium, fontWeight = FontWeight.Bold)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 8.dp)) {
                Button(onClick = { work({ node.answerAsk(rid, true) }) }) { Text("Allow") }
                OutlinedButton(onClick = { work({ node.answerAsk(rid, false) }) }) { Text("Say no") }
            }
        }
    }
}

/** The network code, to copy or share, and a new one. */
@Composable
private fun CodeCard(node: Node) {
    val context = LocalContext.current
    val clip = LocalClipboardManager.current
    var confirm by remember { mutableStateOf(false) }
    val code = node.code()
    val alone = node.plan()["members"].asMap().size < 2
    Spacer(Modifier.height(12.dp))
    InfoCard(color = MaterialTheme.colorScheme.primaryContainer) {
        Text("Network code", style = MaterialTheme.typography.labelLarge)
        Text(code ?: "Getting it from another admin…", style = MaterialTheme.typography.headlineMedium,
            fontFamily = FontFamily.Monospace, fontWeight = FontWeight.Bold)
        Muted(if (alone) "On the other computers and phones, install Server Link and join with this code."
        else "Others type it in Server Link to join." + (lanAddress()?.let { " Can't find the network? This phone's address: $it:${node.port}" } ?: ""))
        if (code != null) Row(horizontalArrangement = Arrangement.spacedBy(4.dp), modifier = Modifier.padding(top = 6.dp)) {
            TextButton(onClick = { clip.setText(AnnotatedString(code)) }) { Text("Copy") }
            TextButton(onClick = {
                context.startActivity(Intent.createChooser(Intent(Intent.ACTION_SEND).setType("text/plain")
                    .putExtra(Intent.EXTRA_TEXT, "Join \"${node.plan()["network"].asMap()["name"].asStr()}\" in Server Link with the code $code"), "Share the code"))
            }) { Text("Share") }
            TextButton(onClick = { confirm = true }) { Text("New code") }
        }
    }
    if (confirm) Confirm("Make a new code? The old one stops working. Machines already in the network stay in.", "New code") {
        confirm = false
        if (it) work({ node.newCode() })
    }
}

/** What this phone does with its channels. */
@Composable
private fun ThisPhoneCard(node: Node, open: (String) -> Unit) {
    val context = LocalContext.current
    val mine = node.myChannels().filter { it.value["messenger"] != true && it.value["nas"] != true }
    if (mine.isEmpty()) return
    SectionTitle("Also on this phone")
    InfoCard {
        for ((cid, ch) in mine) {
            val type = ch["type"].asStr()
            val other = ch["other"].asStr()
            val what = when (type) {
                "text" -> "Shown as a chat"
                "files" -> "Saved in Downloads/Server Link"
                "video" -> "Shown on the live screen (camera when it sends)"
                "audio" -> "Played on the live screen (microphone when it sends)"
                else -> "Mouse & keyboard don't work on phones"
            }
            ListItem(modifier = Modifier.clickable(enabled = other.isNotEmpty() && type != "input") {
                when (type) {
                    "video", "audio" -> context.startActivity(Intent(context, LiveActivity::class.java).putExtra("channel", cid))
                    else -> open("channel:$cid")
                }
            }, colors = ListItemDefaults.colors(containerColor = Color.Transparent),
                leadingContent = { Tag(kindName(type), kindColor(type)) },
                headlineContent = { Text(ch["name"].asStr().ifEmpty { kindName(type) } + "  " + (if (other.isEmpty()) "(not connected yet)" else "· ${node.nameOf(other)}")) },
                supportingContent = { Text(what) })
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
    ModalBottomSheet(onDismissRequest = close) {
        Column(Modifier.padding(horizontal = 24.dp).padding(bottom = 32.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Avatar(m.name, 56, emoji = kindEmoji(m.kind))
                Column(Modifier.padding(start = 16.dp)) {
                    Text(m.name, style = MaterialTheme.typography.headlineSmall)
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Dot(m.online)
                        Text("  " + when (m.kind) { "phone" -> "Phone"; "server" -> "Server"; else -> "Computer" } +
                            (if (m.online) " · on" else " · not seen lately") +
                            (state["app_version"].asStr().takeIf { it.isNotEmpty() }?.let { " · Server Link $it" } ?: ""),
                            style = MaterialTheme.typography.bodyMedium)
                    }
                }
            }
            Spacer(Modifier.height(8.dp))
            Tags(if (m.creator) "Made the network" to MaterialTheme.colorScheme.primary else if (m.admin) "Admin" to MaterialTheme.colorScheme.primary else null,
                if (m.ai) "AI contact" to MaterialTheme.colorScheme.tertiary else null,
                if (m.me) "This phone" to MaterialTheme.colorScheme.secondary else null)
            Spacer(Modifier.height(4.dp))
            Tags(if (m.nas) "NAS: keeps the shared folder" to MaterialTheme.colorScheme.secondary else null,
                if (m.connectedAi) "The network's AI" to MaterialTheme.colorScheme.tertiary else null)
            val problem = state["ai"].asMap()["problem"].asStr()
            if (m.connectedAi && problem.isNotEmpty()) Muted(problem)
            if (admin) {
                SectionTitle("Admin")
                TextButton(onClick = { renaming = true }) { Text("Rename") }
                if (creator && !m.creator) TextButton(onClick = { work({ node.setAdmin(m.id, !m.admin) }) }) {
                    Text(if (m.admin) "Not an admin any more" else "Make it an admin too")
                }
                if (m.kind == "server") TextButton(onClick = { work({ node.setRole(m.id, "ai", !m.serverAi) }) }) {
                    Text(if (m.serverAi) "Stop being the network's AI" else "Make it the network's AI")
                }
                if (m.kind != "phone") TextButton(onClick = { work({ node.setAiContact(m.id, !m.ai) }) }) {
                    Text(if (m.ai) "Stop answering Messenger with AI" else "Answer Messenger with its AI")
                }
                if (!m.me && (creator || !m.admin)) TextButton(onClick = { removing = true }) {
                    Text("Take it out of the network", color = MaterialTheme.colorScheme.error)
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
