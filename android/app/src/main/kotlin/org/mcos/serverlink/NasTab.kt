// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.CheckCircle
import androidx.compose.material.icons.rounded.Storage
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import org.mcos.serverlink.core.asBool
import org.mcos.serverlink.core.asDouble

private fun size(bytes: Double): String = when {
    bytes >= 1e12 -> "%.1f TB".format(bytes / 1e12)
    bytes >= 1e9 -> "%.1f GB".format(bytes / 1e9)
    bytes >= 1e6 -> "%.0f MB".format(bytes / 1e6)
    else -> "%.0f KB".format(bytes / 1e3)
}

/** The network's NAS: one shared folder, a full copy on every computer that takes part. */
@Composable
fun NasTab() {
    val node = liveNode()
    val on = node.nasOn()
    val computers = machinesOf(node).filter { it.kind != "phone" }
    val copies = computers.filter { node.peerState(it.id)["nas"].asBool() }
    val c = MaterialTheme.colorScheme
    val mint = Color(0xFF3DDC97)
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState())) {
        ScreenHeader("NAS", "One shared folder for the whole home")
        Column(Modifier.padding(horizontal = 16.dp)) {
            Box(Modifier.fillMaxWidth().clip(RoundedCornerShape(28.dp))
                .background(Brush.linearGradient(listOf(c.primaryContainer, c.surfaceContainerLow))).padding(22.dp)) {
                Column {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        IconBadge(Icons.Rounded.Storage, mint, 48)
                        Spacer(Modifier.weight(1f))
                        Tag(when {
                            !on -> "OFF"
                            copies.size >= 2 -> "BACKED UP"
                            copies.size == 1 -> "NO BACKUP YET"
                            else -> "NOT SET UP"
                        }, if (on && copies.size >= 2) mint else Color(0xFFF0A23B))
                    }
                    Spacer(Modifier.height(16.dp))
                    Text(if (!on) "Off" else "${copies.size} cop${if (copies.size == 1) "y" else "ies"}",
                        style = MaterialTheme.typography.headlineLarge, color = c.onPrimaryContainer)
                    Text(when {
                        !on -> "The NAS is off for this network."
                        copies.size >= 2 -> "Every file is on ${copies.size} computers: one can break and nothing is lost."
                        copies.size == 1 -> "Turn it on on a second computer, and that one keeps a full copy."
                        else -> "Turn it on in Server Link on a computer (NAS → Turn on)."
                    }, style = MaterialTheme.typography.bodyMedium, color = c.onPrimaryContainer.copy(alpha = 0.8f))
                }
            }
            SectionTitle("Computers")
            if (computers.isEmpty()) Muted("No computers in the network yet.", Modifier.padding(start = 8.dp))
            else Group {
                for (m in computers) {
                    val st = node.peerState(m.id)
                    val known = st.isNotEmpty()
                    val taking = st["nas"].asBool()
                    val used = st["nas_used"].asDouble(-1.0)
                    val limit = st["nas_limit"].asDouble(0.0)
                    Item(m.name, when {
                        !known -> if (m.online) "Asking it…" else "Not seen lately"
                        !taking -> "Not a NAS"
                        used < 0 -> "Keeps a copy"
                        limit > 0 -> "${size(used)} of ${size(limit)}"
                        else -> "${size(used)} · no limit"
                    }, lead = {
                        Box {
                            Avatar(m.name, 44, icon = kindIcon(m.kind))
                            Box(Modifier.align(Alignment.BottomEnd)) { Dot(m.online, 14) }
                        }
                    }) {
                        if (known && taking) {
                            if (limit > 0 && used >= 0) CircularProgressIndicator(progress = { (used / limit).toFloat().coerceIn(0f, 1f) },
                                modifier = Modifier.size(30.dp), strokeWidth = 4.dp, color = mint, trackColor = c.surfaceContainerHighest)
                            else Icon(Icons.Rounded.CheckCircle, contentDescription = "Keeps a copy", tint = mint)
                        }
                    }
                }
            }
            if (node.isAdmin()) {
                SectionTitle("Admin")
                Group {
                    Item("NAS for this network", "Off: no computer keeps the shared folder", icon = Icons.Rounded.Storage, tint = mint) {
                        Switch(checked = on, onCheckedChange = { work({ node.setNas(it) }) })
                    }
                }
            }
            Spacer(Modifier.height(24.dp))
        }
    }
}
