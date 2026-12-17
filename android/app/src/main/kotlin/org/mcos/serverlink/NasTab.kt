// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import androidx.compose.foundation.layout.Column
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

/** The network's NAS: one shared folder that's the same on every computer taking part. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun NasTab() {
    val node = liveNode()
    val on = node.nasOn()
    val computers = machinesOf(node).filter { it.kind != "phone" }
    Scaffold(contentWindowInsets = WindowInsets(0), topBar = { TopAppBar(title = { Text("NAS") }) }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp)) {
            InfoCard(color = MaterialTheme.colorScheme.primaryContainer) {
                Text("One shared folder for the whole home", style = MaterialTheme.typography.titleMedium)
                Spacer(Modifier.height(4.dp))
                Muted("Every computer that takes part keeps the same copy of the \"Server Link NAS\" folder, so nothing is lost " +
                    "when one of them breaks. Each computer's person turns it on (and sets how much space it may use) in " +
                    "Server Link on that computer. Phones don't keep a copy.")
                if (node.isAdmin()) Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 10.dp)) {
                    Text("NAS for this network", Modifier.weight(1f), style = MaterialTheme.typography.titleSmall)
                    Switch(checked = on, onCheckedChange = { work({ node.setNas(it) }) })
                }
            }
            SectionTitle("Computers")
            if (!on) Muted("The NAS is off for this network." + if (node.isAdmin()) "" else " The admin turns it on.")
            else if (computers.isEmpty()) Muted("No computers in the network yet.")
            else for (m in computers) {
                val st = node.peerState(m.id)
                val known = st.isNotEmpty()
                val taking = st["nas"].asBool()
                val used = st["nas_used"].asDouble(-1.0)
                val limit = st["nas_limit"].asDouble(0.0)
                InfoCard(Modifier.padding(bottom = 10.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Avatar(m.name, 40, emoji = kindEmoji(m.kind))
                        Column(Modifier.padding(start = 14.dp).weight(1f)) {
                            Text(m.name, style = MaterialTheme.typography.titleMedium)
                            Muted(when {
                                !known -> if (m.online) "Asking it…" else "Not seen lately"
                                !taking -> "Doesn't take part (turned on in Server Link on that computer)"
                                used < 0 -> "Takes part"
                                limit > 0 -> "Takes part · ${size(used)} of ${size(limit)}"
                                else -> "Takes part · ${size(used)} used, no limit"
                            })
                        }
                        Dot(m.online)
                    }
                    if (known && taking && limit > 0 && used >= 0) {
                        Spacer(Modifier.height(10.dp))
                        LinearProgressIndicator(progress = { (used / limit).toFloat().coerceIn(0f, 1f) }, modifier = Modifier.fillMaxWidth())
                    }
                }
            }
            Spacer(Modifier.height(24.dp))
        }
    }
}
