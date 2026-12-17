// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.os.Build
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import org.mcos.serverlink.core.Node

/** One network seen on the Wi-Fi: its name, who answers for it, every address to try. */
private data class SeenNetwork(val name: String, val via: String, val adminOn: Boolean, val targets: List<Triple<String, Int, Boolean>>)

/** Every address a found machine has, the one it named first first, and whether it's an admin. */
private fun targetsOf(e: Triple<String, Int, Map<String, String>>): List<Triple<String, Int, Boolean>> =
    (listOf(e.first) + (e.third["addrs"] ?: "").split(",")).map { it.trim() }.filter { it.isNotEmpty() }.distinct()
        .map { Triple(it, e.second, e.third["admin"] == "1") }

/** Not in a network yet: join one found on the Wi-Fi (with its code, or by asking the admin), or make one. */
@Composable
fun JoinScreen() {
    val app = App.app
    val context = LocalContext.current
    val node = liveNode()
    val another = app.current.isNotEmpty()
    val found = remember { mutableStateMapOf<String, SeenNetwork>() }
    DisposableEffect(app.current) {
        val d = try { Discovery(context, null) } catch (e: Exception) { null }  // (no mDNS on this phone: addresses typed in still work)
        d?.onChange = {
            val byNet = d!!.seen.values.filter { !it.third["net"].isNullOrEmpty() }.groupBy { it.third["net"]!! }
            val now = byNet.mapValues { (_, all) ->
                val entry = all.firstOrNull { it.third["admin"] == "1" } ?: all.first()
                val props = entry.third
                SeenNetwork(props["netname"] ?: "A network", props["name"] ?: entry.first, props["admin"] == "1",
                    all.flatMap { targetsOf(it) })
            }
            android.os.Handler(android.os.Looper.getMainLooper()).post { found.clear(); found.putAll(now) }
        }
        try { d?.start() } catch (e: Exception) { }
        onDispose { try { d?.stop() } catch (e: Exception) { } }
    }
    var name by remember {
        mutableStateOf(node.name.takeIf { it != "Phone" }
            ?: android.provider.Settings.Global.getString(context.contentResolver, "device_name")?.takeIf { it.isNotBlank() }
            ?: Build.MODEL ?: "")
    }
    var code by remember { mutableStateOf("") }
    var address by remember { mutableStateOf("") }
    var picked by remember { mutableStateOf<String?>(null) }
    var message by remember { mutableStateOf(app.leftWhy ?: "") }
    var busy by remember { mutableStateOf(false) }
    var asking by remember { mutableStateOf<Map<String, String>?>(null) }
    var making by remember { mutableStateOf(false) }
    app.leftWhy = null

    fun targets(): List<Triple<String, Int, Boolean>>? {
        val typed = address.trim()
        if (typed.isNotEmpty()) return listOf(Triple(typed.substringBefore(':'), typed.substringAfter(':', "").toIntOrNull() ?: Node.PORT, true))
        return (picked?.let { found[it]?.targets } ?: found.values.flatMap { it.targets }).ifEmpty { null }
    }

    fun join() {
        val t = targets() ?: run { message = "No network found on this Wi-Fi yet. Is one of its computers on? Or type the admin's address."; return }
        if (code.isBlank()) { message = "Type the network's code first."; return }
        busy = true
        message = "Joining…"
        app.node.name = name
        val slot = app.current
        app.background({
            app.node.joinOrTake(t, code)
            app.alreadyIn(slot)?.let { other ->
                try { app.nodeOf(slot).leave() } catch (e: Exception) {}
                throw Exception("This phone is already in \"$other\".")
            }
        }) { error ->
            busy = false
            if (error != null) message = error else { message = ""; LinkService.start(context) }
            app.changed()
        }
    }

    fun ask() {
        val t = targets()?.filter { it.third }?.map { it.first to it.second }?.ifEmpty { null }
            ?: run { message = "Asking needs the admin's computer (or phone) to be on. With the code, any computer of the network lets you in."; return }
        busy = true
        message = "Asking…"
        val slot = app.current
        val nameNow = name
        Thread {
            val main = android.os.Handler(android.os.Looper.getMainLooper())
            try {
                val a = app.nodeOf(slot).askAny(t, nameNow)
                main.post { asking = a; message = "" }
                val end = System.currentTimeMillis() + 15 * 60_000L
                while (System.currentTimeMillis() < end) {
                    if (app.nodeOf(slot).askResult(a) != null) {
                        app.alreadyIn(slot)?.let { other ->
                            try { app.nodeOf(slot).leave() } catch (e: Exception) {}
                            throw Exception("This phone is already in \"$other\".")
                        }
                        main.post { asking = null; busy = false; LinkService.start(context); app.changed() }
                        return@Thread
                    }
                    Thread.sleep(2000)
                }
                main.post { asking = null; busy = false; message = "Nobody answered. Ask again." }
            } catch (e: Exception) {
                main.post { asking = null; busy = false; message = e.message ?: e.toString() }
            }
        }.start()
    }

    Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.surface) {
        Column(Modifier.windowInsetsPadding(WindowInsets.safeDrawing).imePadding().verticalScroll(rememberScrollState())
            .padding(horizontal = 20.dp, vertical = 12.dp)) {
            if (another) IconButton(onClick = { app.forget(app.current) }) {
                Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
            }
            Spacer(Modifier.height(16.dp))
            Text(if (another) "Another network" else "Welcome to Server Link", style = MaterialTheme.typography.headlineMedium,
                fontWeight = FontWeight.SemiBold)
            Spacer(Modifier.height(6.dp))
            Muted("Join your home network. Its code is in Server Link on the admin's computer or phone.")
            Spacer(Modifier.height(20.dp))
            OutlinedTextField(name, { name = it }, label = { Text("This phone's name") }, singleLine = true,
                keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.Words), modifier = Modifier.fillMaxWidth())

            SectionTitle("Networks on this Wi-Fi")
            if (found.isEmpty()) InfoCard {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp)
                    Spacer(Modifier.padding(start = 12.dp))
                    Muted("Looking… One of the network's computers has to be on, on the same Wi-Fi.")
                }
            }
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                for ((id, n) in found.entries.sortedBy { it.value.name.lowercase() }) {
                    val on = picked == id || (picked == null && found.size == 1)
                    InfoCard(Modifier.clickable { picked = id },
                        color = if (on) MaterialTheme.colorScheme.primaryContainer else MaterialTheme.colorScheme.surfaceContainerHigh) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Avatar(n.name, 40)
                            Column(Modifier.padding(start = 14.dp).weight(1f)) {
                                Text(n.name, style = MaterialTheme.typography.titleMedium)
                                Muted(if (n.adminOn) "Admin: ${n.via}" else "The admin's computer is off. ${n.via} lets you in with the code.")
                            }
                            if (on) Icon(Icons.Filled.CheckCircle, contentDescription = null, tint = MaterialTheme.colorScheme.primary)
                        }
                    }
                }
            }
            Spacer(Modifier.height(16.dp))
            OutlinedTextField(code, { code = it.uppercase() }, label = { Text("Network code") }, placeholder = { Text("K7QM2-XPA9D") },
                singleLine = true, modifier = Modifier.fillMaxWidth(),
                keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.Characters, autoCorrectEnabled = false))
            Spacer(Modifier.height(12.dp))
            Button(onClick = { join() }, enabled = !busy, modifier = Modifier.fillMaxWidth().height(52.dp),
                shape = RoundedCornerShape(16.dp)) { Text("Join") }
            Spacer(Modifier.height(8.dp))
            OutlinedButton(onClick = { ask() }, enabled = !busy, modifier = Modifier.fillMaxWidth().height(52.dp),
                shape = RoundedCornerShape(16.dp)) { Text("No code? Ask the admin to let me in") }
            asking?.let { a ->
                Spacer(Modifier.height(12.dp))
                InfoCard(color = MaterialTheme.colorScheme.tertiaryContainer) {
                    Text("Asked ${a["admin"]?.ifEmpty { null } ?: "the admin"}", style = MaterialTheme.typography.titleMedium)
                    Spacer(Modifier.height(6.dp))
                    Muted("Their screen shows a number. Let them in only if it's this one:")
                    Text(a["check"] ?: "", style = MaterialTheme.typography.displaySmall, fontWeight = FontWeight.Bold)
                    Muted("Waiting for their answer… (keep this open, up to 15 minutes)")
                }
            }
            if (message.isNotEmpty()) {
                Spacer(Modifier.height(12.dp))
                InfoCard(color = MaterialTheme.colorScheme.errorContainer.takeIf { !busy } ?: MaterialTheme.colorScheme.surfaceContainerHigh) {
                    Text(message, style = MaterialTheme.typography.bodyMedium)
                }
            }
            SectionTitle("Can't find it?")
            OutlinedTextField(address, { address = it }, label = { Text("The admin's address (like 192.168.1.20)") }, singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri), modifier = Modifier.fillMaxWidth())
            SectionTitle("No network yet?")
            FilledTonalButton(onClick = { making = true }, enabled = !busy, modifier = Modifier.fillMaxWidth().height(52.dp),
                shape = RoundedCornerShape(16.dp)) { Text("Make a new network on this phone") }
            Spacer(Modifier.height(4.dp))
            Muted("This phone becomes its admin: it shows the code the others type, and decides the channels.")
            Spacer(Modifier.height(32.dp))
        }
    }
    if (making) AskText("New network", "Home", "Network name", "Make it") { netName ->
        making = false
        if (netName != null) {
            busy = true
            message = "Making the network…"
            app.node.name = name
            app.background({ app.node.create(netName) }) { error ->
                busy = false
                message = error ?: ""
                if (error == null) LinkService.start(context)
                app.changed()
            }
        }
    }
}
