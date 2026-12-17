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

/** A machine of the network, as the screens show it. */
data class Machine(val id: String, val name: String, val kind: String, val admin: Boolean, val creator: Boolean,
                   val me: Boolean, val online: Boolean, val ai: Boolean)

/** A channel between two machines (an end may be "" = not connected yet). */
data class Chan(val id: String, val name: String, val type: String, val a: String, val b: String, val both: Boolean,
                val auto: Boolean) {
    val label get() = name.ifEmpty { kindName(type) }
}

fun machinesOf(node: Node): List<Machine> {
    val plan = node.plan()
    val admins = node.admins(plan)
    return plan["members"].asMap().mapNotNull { (d, v) ->
        val m = v.asMap()
        val claimed = Spares.claimedName(node, d)
        if (m["spare"].asBool() && claimed == null) return@mapNotNull null  // (a free place nobody took)
        Machine(d, claimed ?: m["name"].asStr("?"), m["kind"].asStr("pc"), d in admins, d == plan["admin"], d == node.device,
            node.online(d), m["ai_contact"].asBool())
    }.sortedWith(compareBy({ !it.me }, { it.name.lowercase() }))
}

fun chansOf(node: Node, auto: Boolean): List<Chan> = node.plan()["channels"].asMap().map { (cid, v) ->
    val c = v.asMap()
    Chan(cid, c["name"].asStr(), c["type"].asStr("text"), c["a"].asStr(), c["b"].asStr(), c["both"].asBool(),
        c["messenger"].asBool() || c["nas"].asBool())
}.filter { auto || !it.auto }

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
    var showAuto by remember { mutableStateOf(false) }
    val chans = chansOf(node, showAuto)
    var machineSheet by remember { mutableStateOf<String?>(null) }
    var chanSheet by remember { mutableStateOf<String?>(null) }
    var newChannel by remember { mutableStateOf(false) }
    var pickNet by remember { mutableStateOf(false) }
    val netName = node.plan()["network"].asMap()["name"].asStr("Your network")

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
        },
        floatingActionButton = {
            if (admin) ExtendedFloatingActionButton(onClick = { newChannel = true },
                icon = { Icon(Icons.Filled.Add, contentDescription = null) }, text = { Text("New channel") })
        }) { pad ->
        LazyColumn(Modifier.padding(pad).fillMaxSize().padding(horizontal = 16.dp)) {
            item { AsksCard(node) }
            if (admin) item { CodeCard(node) }
            item {
                SectionTitle("Map")
                InfoCard(color = MaterialTheme.colorScheme.surfaceContainerLow) {
                    NetworkMap(machines, chans) { machineSheet = it }
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        FilterChip(selected = showAuto, onClick = { showAuto = !showAuto },
                            label = { Text("Messenger & NAS channels too") })
                    }
                    Legend()
                }
            }
            item { SectionTitle("Machines") }
            items(machines.size) { i ->
                val m = machines[i]
                MachineRow(m) { machineSheet = m.id }
            }
            item { SectionTitle("Channels") }
            val shown = chans.filter { !it.auto || showAuto }
            if (shown.isEmpty()) item {
                Muted(if (admin) "No channels yet. Make one with \"New channel\": text, files, live video or sound between two machines."
                else "No channels yet. The network's admin makes them.", Modifier.padding(4.dp))
            }
            items(shown.size) { i -> ChanRow(node, shown[i], machines) { chanSheet = shown[i].id } }
            item { ThisPhoneCard(node, open) }
            item { Spacer(Modifier.height(96.dp)) }
        }
    }
    machineSheet?.let { id -> machines.firstOrNull { it.id == id }?.let { MachineSheet(node, it, chansOf(node, true)) { machineSheet = null } } ?: run { machineSheet = null } }
    chanSheet?.let { id -> chansOf(node, true).firstOrNull { it.id == id }?.let { ChanSheet(node, it, machines, open) { chanSheet = null } } ?: run { chanSheet = null } }
    if (newChannel) NewChannelDialog(node, machines) { newChannel = false }
}

@Composable
private fun Legend() {
    @OptIn(ExperimentalLayoutApi::class)
    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp),
        modifier = Modifier.padding(top = 4.dp)) {
        for (t in listOf("text", "files", "video", "audio", "input")) Tag(kindName(t), kindColor(t))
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
            Tags(if (m.creator) "Made it" to MaterialTheme.colorScheme.primary else if (m.admin) "Admin" to MaterialTheme.colorScheme.primary else null,
                if (m.ai) "AI" to MaterialTheme.colorScheme.tertiary else null)
        })
}

@Composable
private fun ChanRow(node: Node, c: Chan, machines: List<Machine>, onClick: () -> Unit) {
    fun nameOf(d: String) = if (d.isEmpty()) "not connected yet" else machines.firstOrNull { it.id == d }?.name ?: node.nameOf(d)
    ListItem(modifier = Modifier.clickable(onClick = onClick),
        colors = ListItemDefaults.colors(containerColor = Color.Transparent),
        leadingContent = { Tag(kindName(c.type), kindColor(c.type)) },
        headlineContent = { Text(c.label, maxLines = 1, overflow = TextOverflow.Ellipsis) },
        supportingContent = { Text("${nameOf(c.a)} ${if (c.both) "⇄" else "→"} ${nameOf(c.b)}", maxLines = 1, overflow = TextOverflow.Ellipsis) })
}

/** The machines around a circle (this phone at the bottom) and the channels as coloured lines between them. */
@Composable
fun NetworkMap(machines: List<Machine>, chans: List<Chan>, onMachine: (String) -> Unit) {
    val measurer = rememberTextMeasurer()
    val density = LocalDensity.current
    val r = with(density) { 24.dp.toPx() }
    val labelStyle = TextStyle(fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurface, fontWeight = FontWeight.Medium)
    val ring = MaterialTheme.colorScheme.secondaryContainer
    val meRing = MaterialTheme.colorScheme.primary
    val online = Color(0xFF22C55E)
    var spots by remember { mutableStateOf(emptyMap<String, Offset>()) }
    Canvas(Modifier.fillMaxWidth().height(if (machines.size > 4) 320.dp else 260.dp).pointerTap { at ->
        spots.entries.minByOrNull { hypot(it.value.x - at.x, it.value.y - at.y) }
            ?.takeIf { hypot(it.value.x - at.x, it.value.y - at.y) < r * 2 }?.let { onMachine(it.key) }
    }) {
        val n = machines.size
        val cx = size.width / 2
        val cy = size.height / 2 - r * 0.3f
        val radius = min(size.width, size.height) / 2 - r * 2.2f
        val pos = HashMap<String, Offset>()
        machines.forEachIndexed { i, m ->
            pos[m.id] = if (n == 1) Offset(cx, cy) else {
                val a = Math.PI / 2 + 2 * Math.PI * i / n  // (the first, this phone, at the bottom)
                Offset(cx + (radius * cos(a)).toFloat(), cy + (radius * sin(a)).toFloat())
            }
        }
        spots = pos
        // channels: several between the same two machines bend apart
        val pairs = chans.filter { it.a in pos && it.b in pos }.groupBy { listOf(it.a, it.b).sorted() }
        for ((_, list) in pairs) list.forEachIndexed { k, c ->
            val p = pos.getValue(c.a)
            val q = pos.getValue(c.b)
            val dx = q.x - p.x
            val dy = q.y - p.y
            val len = hypot(dx, dy).coerceAtLeast(1f)
            val sign = if (listOf(c.a, c.b).sorted()[0] == c.a) 1 else -1
            val bend = (k - (list.size - 1) / 2f) * r * 1.1f * sign
            val ctrl = Offset((p.x + q.x) / 2 - dy / len * bend, (p.y + q.y) / 2 + dx / len * bend)
            fun edge(from: Offset, to: Offset): Offset {
                val ex = to.x - from.x
                val ey = to.y - from.y
                val l = hypot(ex, ey).coerceAtLeast(1f)
                return Offset(from.x + ex / l * (r + 4), from.y + ey / l * (r + 4))
            }
            val start = edge(p, ctrl)
            val end = edge(q, ctrl)
            val color = kindColor(c.type)
            val path = Path().apply { moveTo(start.x, start.y); quadraticBezierTo(ctrl.x, ctrl.y, end.x, end.y) }
            drawPath(path, color, style = Stroke(width = 5f))
            fun arrow(tip: Offset, from: Offset) {
                val ang = atan2(tip.y - from.y, tip.x - from.x)
                val s = 16f
                val head = Path().apply {
                    moveTo(tip.x, tip.y)
                    lineTo(tip.x - s * cos(ang - 0.45f), tip.y - s * sin(ang - 0.45f))
                    lineTo(tip.x - s * cos(ang + 0.45f), tip.y - s * sin(ang + 0.45f))
                    close()
                }
                drawPath(head, color)
            }
            arrow(end, ctrl)
            if (c.both) arrow(start, ctrl)
        }
        // machines
        for (m in machines) {
            val o = pos.getValue(m.id)
            drawCircle(ring, r, o)
            if (m.me) drawCircle(meRing, r, o, style = Stroke(width = 5f))
            val emoji = measurer.measure(AnnotatedString(kindEmoji(m.kind)), TextStyle(fontSize = 20.sp))
            drawText(emoji, topLeft = Offset(o.x - emoji.size.width / 2, o.y - emoji.size.height / 2))
            if (m.online) drawCircle(online, r * 0.22f, Offset(o.x + r * 0.72f, o.y - r * 0.72f))
            val label = measurer.measure(AnnotatedString(if (m.name.length > 14) m.name.take(13) + "…" else m.name), labelStyle)
            drawText(label, topLeft = Offset(o.x - label.size.width / 2, o.y + r + 4))
        }
    }
}

private fun Modifier.pointerTap(onTap: (Offset) -> Unit): Modifier =
    this.then(Modifier.pointerInput(Unit) { detectTapGestures(onTap = onTap) })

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
    SectionTitle("This phone")
    InfoCard {
        if (mine.isEmpty()) Muted("No channels to this phone yet (besides Messenger's).")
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
private fun MachineSheet(node: Node, m: Machine, chans: List<Chan>, close: () -> Unit) {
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
            val with = chans.filter { it.a == m.id || it.b == m.id }
            SectionTitle("Channels (${with.size})")
            if (with.isEmpty()) Muted("None.")
            for (c in with.take(12)) {
                val other = if (c.a == m.id) c.b else c.a
                Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(vertical = 3.dp)) {
                    Tag(kindName(c.type), kindColor(c.type))
                    Text("  ${c.label} ${if (c.both) "⇄" else if (c.a == m.id) "→" else "←"} ${if (other.isEmpty()) "not connected yet" else node.nameOf(other)}",
                        style = MaterialTheme.typography.bodyMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
            }
            if (with.size > 12) Muted("and ${with.size - 12} more")
            if (admin) {
                SectionTitle("Admin")
                TextButton(onClick = { renaming = true }) { Text("Rename") }
                if (creator && !m.creator) TextButton(onClick = { work({ node.setAdmin(m.id, !m.admin) }) }) {
                    Text(if (m.admin) "Not an admin any more" else "Make it an admin too")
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

/** Pick a machine (or "not connected yet"). */
@Composable
fun MachinePicker(label: String, machines: List<Machine>, value: String, onPick: (String) -> Unit) {
    var open by remember { mutableStateOf(false) }
    Column {
        Text(label, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
        Box {
            OutlinedButton(onClick = { open = true }, modifier = Modifier.fillMaxWidth(), shape = RoundedCornerShape(12.dp)) {
                Text(if (value.isEmpty()) "Not connected yet" else machines.firstOrNull { it.id == value }?.let { "${kindEmoji(it.kind)} ${it.name}" } ?: "?",
                    modifier = Modifier.weight(1f))
                Icon(Icons.Filled.KeyboardArrowDown, contentDescription = null)
            }
            DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
                DropdownMenuItem(text = { Text("Not connected yet") }, onClick = { open = false; onPick("") })
                for (m in machines) DropdownMenuItem(text = { Text("${kindEmoji(m.kind)} ${m.name}") }, onClick = { open = false; onPick(m.id) })
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun ChanSheet(node: Node, c: Chan, machines: List<Machine>, open: (String) -> Unit, close: () -> Unit) {
    val context = LocalContext.current
    val admin = node.isAdmin()
    var renaming by remember { mutableStateOf(false) }
    var removing by remember { mutableStateOf(false) }
    var ends by remember { mutableStateOf(false) }
    val mine = c.a == node.device || c.b == node.device
    fun nameOf(d: String) = if (d.isEmpty()) "not connected yet" else machines.firstOrNull { it.id == d }?.name ?: node.nameOf(d)
    ModalBottomSheet(onDismissRequest = close) {
        Column(Modifier.padding(horizontal = 24.dp).padding(bottom = 32.dp)) {
            Tag(kindName(c.type), kindColor(c.type))
            Spacer(Modifier.height(8.dp))
            Text(c.label, style = MaterialTheme.typography.headlineSmall)
            Text("${nameOf(c.a)} ${if (c.both) "⇄" else "→"} ${nameOf(c.b)}", style = MaterialTheme.typography.bodyLarge)
            if (c.auto) Muted("Made by ${if (c.type == "text" || node.plan()["channels"].asMap()[c.id].asMap()["messenger"].asBool()) "Messenger" else "the NAS"} for everyone.")
            Spacer(Modifier.height(12.dp))
            if (mine && c.type != "input") Button(onClick = {
                close()
                if (c.type == "video" || c.type == "audio") context.startActivity(Intent(context, LiveActivity::class.java).putExtra("channel", c.id))
                else open("channel:${c.id}")
            }) { Text(if (c.type == "video" || c.type == "audio") "Open the live screen" else "Open") }
            if (admin && !c.auto) {
                SectionTitle("Admin")
                Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
                    Text("Both ways", Modifier.weight(1f))
                    Switch(checked = c.both, onCheckedChange = { work({ node.setChannel(c.id, both = it) }) })
                }
                TextButton(onClick = { renaming = true }) { Text("Rename") }
                TextButton(onClick = { work({ node.setChannel(c.id, flip = true) }) }) { Text("Turn it around") }
                TextButton(onClick = { ends = true }) { Text("Change where it goes") }
                TextButton(onClick = { removing = true }) { Text("Remove", color = MaterialTheme.colorScheme.error) }
            }
        }
    }
    if (renaming) AskText("Channel name", c.name, "Name") { n -> renaming = false; if (n != null) work({ node.setChannel(c.id, chName = n) }) }
    if (removing) Confirm("Remove the channel \"${c.label}\"?", "Remove") { removing = false; if (it) { work({ node.removeChannel(c.id) }); close() } }
    if (ends) {
        var a by remember { mutableStateOf(c.a) }
        var b by remember { mutableStateOf(c.b) }
        AlertDialog(onDismissRequest = { ends = false }, title = { Text("Where it goes") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    MachinePicker("From", machines, a) { a = it }
                    MachinePicker("To", machines, b) { b = it }
                }
            },
            confirmButton = { TextButton(onClick = { ends = false; work({ node.setChannel(c.id, a = a, b = b) }) }) { Text("OK") } },
            dismissButton = { TextButton(onClick = { ends = false }) { Text("Cancel") } })
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun NewChannelDialog(node: Node, machines: List<Machine>, close: () -> Unit) {
    var kind by remember { mutableStateOf("text") }
    var a by remember { mutableStateOf(node.device) }
    var b by remember { mutableStateOf(machines.firstOrNull { !it.me }?.id ?: "") }
    var both by remember { mutableStateOf(true) }
    var name by remember { mutableStateOf("") }
    AlertDialog(onDismissRequest = close, title = { Text("New channel") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    for (k in node.channelKinds.keys) FilterChip(selected = kind == k, onClick = { kind = k }, label = { Text(kindName(k)) })
                }
                MachinePicker("From", machines, a) { a = it }
                MachinePicker("To", machines, b) { b = it }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("Both ways", Modifier.weight(1f))
                    Switch(checked = both, onCheckedChange = { both = it })
                }
                OutlinedTextField(name, { name = it }, label = { Text("Name (optional)") }, singleLine = true, modifier = Modifier.fillMaxWidth())
            }
        },
        confirmButton = { TextButton(onClick = { close(); work({ node.addChannel(kind, a, b, both, name) }) }) { Text("Make it") } },
        dismissButton = { TextButton(onClick = close) { Text("Cancel") } })
}

