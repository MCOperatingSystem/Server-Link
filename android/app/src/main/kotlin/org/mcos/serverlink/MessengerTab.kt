// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.content.Intent
import android.net.Uri
import android.provider.OpenableColumns
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.ListItem
import androidx.compose.material3.ListItemDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.rounded.Call
import androidx.compose.material.icons.rounded.Description
import androidx.compose.material.icons.rounded.Forum
import androidx.compose.material.icons.rounded.Schedule
import org.mcos.serverlink.core.asMap
import org.mcos.serverlink.core.asStr
import java.io.File
import java.text.DateFormat
import java.util.Date

private fun timeOf(m: Map<String, Any?>): String =
    (m["time"] as? Number)?.toDouble()?.let {
        val d = Date((it * 1000).toLong())
        if (System.currentTimeMillis() - d.time < 20 * 3600_000L) DateFormat.getTimeInstance(DateFormat.SHORT).format(d)
        else DateFormat.getDateInstance(DateFormat.SHORT).format(d)
    } ?: ""

/** MCOS Messenger: everyone in the network, like a phone messenger. Other chats below. */
@Composable
fun MessengerTab(open: (String) -> Unit) {
    val node = liveNode()
    val contacts = node.contacts()
    val msgs = node.messages()
    val others = node.myChannels().filter { it.value["messenger"] != true && it.value["nas"] != true && it.value["type"] in listOf("text", "files") }
    val c = MaterialTheme.colorScheme
    LazyColumn(Modifier.fillMaxSize()) {
        item { ScreenHeader("Messenger", "${contacts.size} contact${if (contacts.size == 1) "" else "s"} · ${contacts.keys.count { node.online(it) }} online") }
        if (!node.messengerOn()) item {
            Column(Modifier.padding(16.dp)) {
                InfoCard {
                    Text("Messenger is off in this network", style = MaterialTheme.typography.titleMedium)
                    Muted("When it's on, every device can message every other one.")
                    if (node.isAdmin()) Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 8.dp)) {
                        Text("Messenger for everyone", Modifier.weight(1f))
                        Switch(checked = false, onCheckedChange = { work({ node.setMessenger(true) }) })
                    }
                }
            }
        }
        if (node.messengerOn() && contacts.isEmpty()) item {
            Column(Modifier.fillMaxWidth().padding(top = 80.dp, start = 32.dp, end = 32.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                IconBadge(Icons.Rounded.Forum, c.secondary, 72)
                Spacer(Modifier.height(16.dp))
                Text("No one here yet", style = MaterialTheme.typography.titleMedium)
                Muted("Contacts show up once the other devices are on.")
            }
        }
        val sorted = contacts.entries.sortedByDescending { (_, ct) ->
            val ids = setOf(ct["text"], ct["files"])
            (msgs.lastOrNull { it["channel"] in ids }?.get("time") as? Number)?.toDouble() ?: 0.0
        }
        items(sorted.size) { i ->
            val (device, ct) = sorted[i]
            val ids = setOf(ct["text"], ct["files"])
            val last = msgs.lastOrNull { it["channel"] in ids }
            val name = ct["name"].asStr("?")
            val waiting = msgs.any { it["channel"] in ids && it["waiting"] == true }
            Row(Modifier.fillMaxWidth().clickable { open("device:$device") }.padding(horizontal = 20.dp, vertical = 12.dp),
                verticalAlignment = Alignment.CenterVertically) {
                Box {
                    Avatar(name, 54)
                    if (node.online(device)) Box(Modifier.align(Alignment.BottomEnd)) { Dot(true, 16) }
                }
                Column(Modifier.weight(1f).padding(start = 14.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(name, style = MaterialTheme.typography.titleMedium, maxLines = 1, overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f, fill = false))
                        if (ct["ai"] == true) Box(Modifier.padding(start = 8.dp)) { Tag("AI", c.tertiary) }
                        Spacer(Modifier.weight(1f))
                        if (last != null) Text(timeOf(last), style = MaterialTheme.typography.labelMedium, color = c.onSurfaceVariant)
                    }
                    Spacer(Modifier.height(2.dp))
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        if (waiting) Icon(Icons.Rounded.Schedule, contentDescription = "Not sent yet", tint = c.onSurfaceVariant,
                            modifier = Modifier.size(16.dp).padding(end = 4.dp))
                        Text(last?.let { (if (it["sent"] == true) "You: " else "") + it["text"].asStr() }
                            ?: if (ct["ai"] == true) "Ask it anything" else "Say hi",
                            style = MaterialTheme.typography.bodyMedium, color = c.onSurfaceVariant,
                            maxLines = 1, overflow = TextOverflow.Ellipsis)
                    }
                }
            }
        }
        if (others.isNotEmpty()) {
            item { SectionTitle("Other chats", Modifier.padding(start = 12.dp)) }
            item {
                Group(Modifier.padding(horizontal = 16.dp)) {
                    for ((cid, ch) in others) {
                        val type = ch["type"].asStr()
                        val other = ch["other"].asStr()
                        Item(ch["name"].asStr().ifEmpty { kindName(type) },
                            if (other.isEmpty()) "Not connected yet" else "With ${node.nameOf(other)}",
                            lead = { Tag(kindName(type), kindColor(type)) },
                            onClick = if (other.isEmpty()) null else ({ open("channel:$cid") }))
                    }
                }
            }
        }
        item { Spacer(Modifier.height(24.dp)) }
    }
}

/** One chat: a Messenger contact (its text and files channels) or one channel. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ChatScreen(device: String?, channel: String?, back: () -> Unit) {
    val app = App.app
    val context = LocalContext.current
    val node = liveNode()
    val chans = node.myChannels()
    val contact = device?.let { node.contacts()[it] }
    val textCh = channel?.takeIf { chans[it]?.get("type") == "text" } ?: contact?.get("text") as? String
    val filesCh = channel?.takeIf { chans[it]?.get("type") == "files" } ?: contact?.get("files") as? String
    val ids = setOfNotNull(textCh, filesCh, channel)
    val other = device ?: chans[channel]?.get("other").asStr()
    val title = if (device != null) app.contactName(device) else chans[channel]?.let { it["name"].asStr().ifEmpty { kindName(it["type"].asStr()) } } ?: "Gone"
    val shown = node.messages().filter { it["channel"] in ids }
    var text by remember { mutableStateOf("") }
    var renaming by remember { mutableStateOf(false) }
    val canWrite = textCh != null && chans[textCh]?.get("send") == true
    val list = rememberLazyListState()
    LaunchedEffect(shown.size) { if (shown.isNotEmpty()) list.animateScrollToItem(shown.size - 1) }
    DisposableEffect(other) {
        app.openChat = other
        onDispose { app.openChat = null }
    }
    val pick = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris: List<Uri> ->
        val cid = filesCh ?: return@rememberLauncherForActivityResult
        if (uris.isEmpty()) return@rememberLauncherForActivityResult
        val files = uris.map { uri ->
            var name = "file"
            var size = -1L
            context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE), null, null, null)?.use { c ->
                if (c.moveToFirst()) {
                    name = c.getString(0) ?: "file"
                    if (!c.isNull(1)) size = c.getLong(1)
                }
            }
            Triple(name, size, uri)
        }
        Toast.makeText(context, "Sending ${files.size} file${if (files.size == 1) "" else "s"}…", Toast.LENGTH_SHORT).show()
        work({
            val ready = files.map { (name, size, uri) ->
                val n = if (size >= 0) size else context.contentResolver.openInputStream(uri)!!.use { s -> s.skip(Long.MAX_VALUE) }
                Triple(name, n) { context.contentResolver.openInputStream(uri)!! }
            }
            app.node.sendFiles(cid, ready)
        })
    }
    Scaffold(topBar = {
        TopAppBar(navigationIcon = { IconButton(onClick = back) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back") } },
            title = {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Avatar(title, 36)
                    Column(Modifier.padding(start = 12.dp)) {
                        Text(title, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        Text(if (node.online(other)) "on" else "not seen lately", style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
            },
            actions = {
                if (device != null && node.plan()["members"].asMap()[device].asMap()["kind"] != "server")
                    IconButton(onClick = { CallActivity.call(App.app, device) }) { Icon(Icons.Rounded.Call, contentDescription = "Call") }
                if (device != null) IconButton(onClick = { renaming = true }) { Icon(Icons.Filled.Edit, contentDescription = "Rename (only on this phone)") } })
    }, bottomBar = {
        Surface(tonalElevation = 3.dp) {
            Row(Modifier.fillMaxWidth().navigationBarsPadding().imePadding().padding(8.dp), verticalAlignment = Alignment.CenterVertically) {
                IconButton(onClick = {
                    if (filesCh == null) Toast.makeText(context, "There's no files channel here.", Toast.LENGTH_LONG).show()
                    else pick.launch(arrayOf("*/*"))
                }) { Icon(Icons.Filled.Add, contentDescription = "Send files") }
                OutlinedTextField(text, { text = it }, enabled = canWrite, modifier = Modifier.weight(1f), maxLines = 5,
                    shape = RoundedCornerShape(24.dp),
                    placeholder = {
                        Text(when {
                            canWrite -> "Message"
                            textCh == null -> "Files only: tap +"
                            else -> "Only comes in (the admin made it one way)"
                        })
                    },
                    keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.Sentences))
                Spacer(Modifier.padding(start = 6.dp))
                FilledIconButton(enabled = canWrite && text.isNotBlank(), onClick = {
                    val t = text
                    val cid = textCh ?: return@FilledIconButton
                    text = ""
                    app.background({ app.node.sendText(cid, t) }) { error ->
                        if (error != null) { text = t; Toast.makeText(context, error, Toast.LENGTH_LONG).show() }
                        app.changed()
                    }
                }) { Icon(Icons.AutoMirrored.Filled.Send, contentDescription = "Send") }
            }
        }
    }) { pad ->
        if (ids.isEmpty()) {
            Box(Modifier.padding(pad).fillMaxSize(), contentAlignment = Alignment.Center) {
                Muted("This chat isn't there any more (the admin changed the network).")
            }
            return@Scaffold
        }
        LazyColumn(Modifier.padding(pad).fillMaxSize().padding(horizontal = 12.dp), state = list,
            verticalArrangement = Arrangement.spacedBy(6.dp)) {
            item { Spacer(Modifier.height(8.dp)) }
            if (shown.isEmpty()) item { Muted("No messages yet. Say hi!", Modifier.padding(16.dp)) }
            items(shown.size) { i -> Bubble(shown[i], showWho = device == null) }
            item { Spacer(Modifier.height(8.dp)) }
        }
    }
    if (renaming && device != null) AskText("Rename (only on this phone)", app.contactName(device), "Name") { n ->
        renaming = false
        if (n != null) { node.rename(device, n); app.changed() }
    }
}

@Composable
private fun Bubble(m: Map<String, Any?>, showWho: Boolean) {
    val app = App.app
    val context = LocalContext.current
    val sent = m["sent"] == true
    val file = m["file"] as? String
    val isFile = file != null || m["channel"].let { c -> app.node.myChannels()[c]?.get("type") == "files" }
    Row(Modifier.fillMaxWidth(), horizontalArrangement = if (sent) Arrangement.End else Arrangement.Start) {
        Column(Modifier.widthIn(max = 300.dp)
            .background(if (sent) MaterialTheme.colorScheme.primaryContainer else MaterialTheme.colorScheme.surfaceContainerHigh,
                RoundedCornerShape(topStart = 20.dp, topEnd = 20.dp, bottomStart = if (sent) 20.dp else 6.dp, bottomEnd = if (sent) 6.dp else 20.dp))
            .clickable(enabled = file != null) {
                val uri = app.uriOf(file!!)
                if (uri == null) Toast.makeText(context, "It's in Downloads/Server Link.", Toast.LENGTH_LONG).show()
                else try {
                    context.startActivity(Intent(Intent.ACTION_VIEW).setDataAndType(uri, context.contentResolver.getType(uri) ?: "*/*")
                        .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION))
                } catch (e: Exception) {
                    Toast.makeText(context, "No app here opens ${File(file).name}. It's in Downloads/Server Link.", Toast.LENGTH_LONG).show()
                }
            }
            .padding(horizontal = 14.dp, vertical = 9.dp)) {
            if (showWho && !sent) Text(app.node.nameOf(m["from"].asStr()), style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.primary)
            Row(verticalAlignment = Alignment.CenterVertically) {
                if (isFile) Icon(Icons.Rounded.Description, contentDescription = null, modifier = Modifier.size(20.dp).padding(end = 6.dp))
                Text(m["text"].asStr(), style = MaterialTheme.typography.bodyLarge)
            }
            val status = when {
                m["waiting"] == true -> " · " + (m["why"].asStr().ifEmpty { "waiting for them" }.let { if (m["why"] != null) "not sent yet: $it" else it })
                m["failed"] == true -> " · not sent: the chat was taken away"
                else -> ""
            }
            Text(timeOf(m) + status, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.align(Alignment.End))
        }
    }
}
