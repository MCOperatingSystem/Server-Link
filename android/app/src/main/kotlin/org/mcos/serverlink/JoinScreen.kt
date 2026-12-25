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
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.material.icons.automirrored.rounded.ArrowBack
import androidx.compose.material.icons.rounded.AddCircle
import androidx.compose.material.icons.rounded.CheckCircle
import androidx.compose.material.icons.rounded.Edit
import androidx.compose.material.icons.rounded.Hub
import androidx.compose.material.icons.rounded.Keyboard
import androidx.compose.material.icons.rounded.Lan
import androidx.compose.material.icons.rounded.PhoneAndroid
import androidx.compose.material.icons.rounded.QrCodeScanner
import androidx.compose.material.icons.rounded.Wifi
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions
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
    var typingAddress by remember { mutableStateOf(false) }
    app.leftWhy = null

    fun targets(): List<Triple<String, Int, Boolean>>? {
        val typed = address.trim()
        if (typed.isNotEmpty()) return listOf(Triple(typed.substringBefore(':'), typed.substringAfter(':', "").toIntOrNull() ?: Node.PORT, true))
        return (picked?.let { found[it]?.targets } ?: found.values.flatMap { it.targets }).ifEmpty { null }
    }

    fun join(link: JoinLink? = null) {
        val t = link?.targets?.ifEmpty { null } ?: targets()
            ?: run { message = "No network found on this Wi-Fi yet. Is one of its computers on? Or type the admin's address."; return }
        val c = link?.code ?: code
        if (c.isBlank()) { message = "Type the network's code first."; return }
        busy = true
        message = "Joining${link?.network?.ifEmpty { null }?.let { " \"$it\"" } ?: ""}…"
        app.node.name = name
        val slot = app.current
        app.background({
            app.node.joinOrTake(t, c)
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

    fun scanned(text: String?) {
        if (text == null) return
        val link = parseJoinLink(text) ?: run { message = "That QR code isn't a Server Link one. Show \"Add a device\" on the computer and scan that."; return }
        code = link.code
        join(link)
    }
    val scanner = rememberLauncherForActivityResult(ScanContract()) { r -> scanned(r.contents) }
    val pending = app.pendingJoin.value
    LaunchedEffect(pending) {
        if (pending != null) { app.pendingJoin.value = null; scanned(pending) }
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

    var typing by remember { mutableStateOf(false) }
    var naming by remember { mutableStateOf(false) }
    val c = MaterialTheme.colorScheme
    Surface(Modifier.fillMaxSize(), color = c.surface) {
        Column(Modifier.windowInsetsPadding(WindowInsets.safeDrawing).imePadding().verticalScroll(rememberScrollState())
            .padding(horizontal = 20.dp, vertical = 12.dp)) {
            if (another) IconButton(onClick = { app.forget(app.current) }) {
                Icon(Icons.AutoMirrored.Rounded.ArrowBack, contentDescription = "Back")
            }
            Spacer(Modifier.height(if (another) 8.dp else 36.dp))
            Box(Modifier.size(72.dp).clip(RoundedCornerShape(22.dp))
                .background(Brush.linearGradient(listOf(c.primary, c.secondary))), contentAlignment = Alignment.Center) {
                Icon(Icons.Rounded.Hub, contentDescription = null, tint = c.onPrimary, modifier = Modifier.size(40.dp))
            }
            Spacer(Modifier.height(20.dp))
            Text(if (another) "Another network" else "Server Link", style = MaterialTheme.typography.displaySmall)
            Spacer(Modifier.height(6.dp))
            Text("Your home's computers and phones, together. Messages, files, a shared NAS and one AI for everyone.",
                style = MaterialTheme.typography.bodyLarge, color = c.onSurfaceVariant)
            Spacer(Modifier.height(28.dp))
            Button(onClick = {
                scanner.launch(ScanOptions().setDesiredBarcodeFormats(ScanOptions.QR_CODE).setBeepEnabled(false)
                    .setOrientationLocked(true).setPrompt("Scan the QR code from \"Add a device\" in Server Link"))
            }, enabled = !busy, modifier = Modifier.fillMaxWidth().height(60.dp), shape = RoundedCornerShape(20.dp)) {
                Icon(Icons.Rounded.QrCodeScanner, contentDescription = null, modifier = Modifier.size(24.dp))
                Text("   Scan QR code", style = MaterialTheme.typography.titleMedium)
            }
            Spacer(Modifier.height(6.dp))
            Muted("On a computer: Server Link → Add a device. On an admin's phone: Network → Add a device.",
                Modifier.padding(horizontal = 4.dp))

            SectionTitle("Networks on this Wi-Fi")
            Group {
                if (found.isEmpty()) Item("Looking…", "A computer of the network has to be on, on this Wi-Fi.",
                    lead = { Box(Modifier.size(42.dp), contentAlignment = Alignment.Center) {
                        CircularProgressIndicator(Modifier.size(22.dp), strokeWidth = 2.5.dp) } })
                for ((id, n) in found.entries.sortedBy { it.value.name.lowercase() }) {
                    val on = picked == id || (picked == null && found.size == 1)
                    Item(n.name, if (n.adminOn) "Admin: ${n.via}" else "Admin is off · ${n.via} lets you in with the code",
                        icon = Icons.Rounded.Wifi, tint = if (on) c.primary else c.onSurfaceVariant,
                        onClick = { picked = id; typing = true }) {
                        if (on) Icon(Icons.Rounded.CheckCircle, contentDescription = null, tint = c.primary)
                    }
                }
            }
            if (typing || found.isNotEmpty()) {
                Spacer(Modifier.height(14.dp))
                OutlinedTextField(code, { code = it.uppercase() }, label = { Text("Network code") }, placeholder = { Text("K7QM2-XPA9D") },
                    singleLine = true, modifier = Modifier.fillMaxWidth(), shape = RoundedCornerShape(16.dp),
                    keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.Characters, autoCorrectEnabled = false))
                Spacer(Modifier.height(10.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    FilledTonalButton(onClick = { join() }, enabled = !busy && code.isNotBlank(), modifier = Modifier.weight(1f).height(52.dp),
                        shape = RoundedCornerShape(16.dp)) { Text("Join") }
                    OutlinedButton(onClick = { ask() }, enabled = !busy, modifier = Modifier.weight(1f).height(52.dp),
                        shape = RoundedCornerShape(16.dp)) { Text("No code? Ask") }
                }
            }
            asking?.let { a ->
                Spacer(Modifier.height(14.dp))
                InfoCard(color = c.tertiaryContainer) {
                    Text("Asked ${a["admin"]?.ifEmpty { null } ?: "the admin"}", style = MaterialTheme.typography.titleMedium)
                    Spacer(Modifier.height(6.dp))
                    Muted("Their screen shows a number. Let them in only if it's this one:")
                    Text(a["check"] ?: "", style = MaterialTheme.typography.displaySmall)
                    Muted("Waiting for their answer… (keep this open, up to 15 minutes)")
                }
            }
            if (message.isNotEmpty()) {
                Spacer(Modifier.height(14.dp))
                InfoCard(color = if (busy) c.surfaceContainerHigh else c.errorContainer) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        if (busy) CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp)
                        Text((if (busy) "   " else "") + message, style = MaterialTheme.typography.bodyMedium,
                            color = if (busy) c.onSurface else c.onErrorContainer)
                    }
                }
            }
            SectionTitle("More")
            Group {
                Item("This phone's name", name.ifBlank { "Not set" }, icon = Icons.Rounded.PhoneAndroid, tint = c.secondary,
                    onClick = { naming = true }) { Icon(Icons.Rounded.Edit, contentDescription = "Change", tint = c.onSurfaceVariant) }
                Item("Type the code", "When there's no QR code at hand", icon = Icons.Rounded.Keyboard, tint = c.secondary,
                    onClick = { typing = true })
                Item("Can't find the network?", if (address.isBlank()) "Type a computer's address" else address,
                    icon = Icons.Rounded.Lan, tint = c.secondary, onClick = { typingAddress = true })
                Item("Make a new network", "This phone becomes its admin", icon = Icons.Rounded.AddCircle, tint = c.primary,
                    onClick = { making = true })
            }
            Spacer(Modifier.height(32.dp))
        }
    }
    if (naming) AskText("This phone's name", name, "Name") { n -> naming = false; if (n != null) name = n.trim() }
    if (typingAddress) AskText("A computer's address", address, "Like 192.168.1.20") { n ->
        typingAddress = false
        if (n != null) { address = n.trim(); typing = true }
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
