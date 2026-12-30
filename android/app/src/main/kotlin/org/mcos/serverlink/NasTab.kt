// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.content.ContentValues
import android.content.Intent
import android.net.Uri
import android.os.Environment
import android.provider.MediaStore
import android.provider.OpenableColumns
import android.webkit.MimeTypeMap
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.material.icons.rounded.ArrowBack
import androidx.compose.material.icons.rounded.Close
import androidx.compose.material.icons.rounded.CreateNewFolder
import androidx.compose.material.icons.rounded.Delete
import androidx.compose.material.icons.rounded.Folder
import androidx.compose.material.icons.rounded.InsertDriveFile
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.Upload
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import org.mcos.serverlink.core.asList
import org.mcos.serverlink.core.asMap
import org.mcos.serverlink.core.asStr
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

private fun ago(t: Double): String {
    if (t <= 0) return ""
    val d = System.currentTimeMillis() / 1000.0 - t
    return when {
        d < 60 -> "just now"
        d < 3600 -> "${(d / 60).toInt()} min ago"
        d < 86400 -> "${(d / 3600).toInt()} h ago"
        else -> java.text.SimpleDateFormat("d MMM yyyy", java.util.Locale.getDefault()).format(java.util.Date((t * 1000).toLong()))
    }
}

/** Files somewhere else: in the NAS, or on another device of one's own. */
class FileSource(val name: String, val nas: Boolean, val list: (String) -> Map<String, Any?>, val delete: (String) -> Unit, val mkdir: (String) -> Unit,
                 val download: (String, java.io.OutputStream) -> Unit, val upload: (String, Long, () -> java.io.InputStream) -> Unit)

/** The NAS's files: everyone in the network can look, put files in, download and delete. */
@Composable
fun NasTab() {
    val node = liveNode()
    FileBrowser(remember(node) { FileSource("NAS", true, { node.nasList(it) }, { node.nasDelete(it) }, { node.nasMkdir(it) },
        { path, out -> node.nasDownload(path, out) }, { path, size, open -> node.nasUpload(path, size, open) }) })
}

@Composable
fun FileBrowser(src: FileSource, leave: (() -> Unit)? = null) {
    val node = liveNode()
    val context = LocalContext.current
    var path by remember { mutableStateOf("") }
    var entries by remember { mutableStateOf<List<Map<String, Any?>>?>(null) }
    var problem by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf<String?>(null) }
    var reload by remember { mutableIntStateOf(0) }
    var ask by remember { mutableStateOf<Map<String, Any?>?>(null) }
    var newFolder by remember { mutableStateOf<String?>(null) }
    var showInfo by remember { mutableStateOf(false) }
    if (leave != null) androidx.activity.compose.BackHandler { if (path.isEmpty()) leave() else path = path.substringBeforeLast('/', "") }
    fun rel(name: String) = if (path.isEmpty()) name else "$path/$name"
    LaunchedEffect(src, path, reload) {
        var got: List<Map<String, Any?>> = emptyList()
        App.app.background({
            got = src.list(path)["entries"].asList().map { it.asMap() }
        }) { e -> if (e != null) { problem = e; entries = null } else { entries = got; problem = null } }
    }
    val pick = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris: List<Uri> ->
        if (uris.isEmpty()) return@rememberLauncherForActivityResult
        val here = path
        busy = "Putting ${uris.size} file${if (uris.size == 1) "" else "s"} ${if (src.nas) "in the NAS" else "on ${src.name}"}…"
        App.app.background({
            for (uri in uris) {
                var name = "file"
                var size = -1L
                context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE), null, null, null)?.use { c ->
                    if (c.moveToFirst()) {
                        name = c.getString(0) ?: "file"
                        if (!c.isNull(1)) size = c.getLong(1)
                    }
                }
                if (size < 0) size = context.contentResolver.openInputStream(uri)?.use { var n = 0L; val b = ByteArray(65536); while (true) { val r = it.read(b); if (r < 0) break; n += r }; n } ?: 0L
                src.upload(if (here.isEmpty()) name else "$here/$name", size) {
                    context.contentResolver.openInputStream(uri) ?: throw java.io.IOException("Can't read $name.")
                }
            }
        }) { e ->
            busy = null
            Toast.makeText(context, e ?: if (src.nas) "In the NAS. Everyone in the network can get it now." else "It's on ${src.name} now.", Toast.LENGTH_LONG).show()
            reload++
        }
    }
    fun download(name: String) {
        val from = rel(name)
        busy = "Downloading $name…"
        var uri: Uri? = null
        App.app.background({
            val values = ContentValues().apply {
                put(MediaStore.Downloads.DISPLAY_NAME, name)
                put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/Server Link/" + org.mcos.serverlink.core.safeName(src.name, "machine"))
                put(MediaStore.Downloads.IS_PENDING, 1)
            }
            val r = context.contentResolver
            val u = r.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values) ?: throw java.io.IOException("The phone has no room in Downloads.")
            try {
                r.openOutputStream(u)!!.use { out -> src.download(from, out) }
            } catch (e: Exception) {
                r.delete(u, null, null); throw e
            }
            r.update(u, ContentValues().apply { put(MediaStore.Downloads.IS_PENDING, 0) }, null, null)
            uri = u
        }) { e ->
            busy = null
            if (e != null) Toast.makeText(context, e, Toast.LENGTH_LONG).show()
            else try {
                val type = MimeTypeMap.getSingleton().getMimeTypeFromExtension(name.substringAfterLast('.', "").lowercase()) ?: "*/*"
                context.startActivity(Intent(Intent.ACTION_VIEW).setDataAndType(uri, type).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION))
            } catch (x: Exception) {
                Toast.makeText(context, "Saved in Downloads/Server Link/${src.name}.", Toast.LENGTH_LONG).show()
            }
        }
    }
    ask?.let { e ->
        val name = e["name"].asStr()
        AlertDialog(onDismissRequest = { ask = null }, title = { Text(name) },
            text = { Text(if (e["dir"] == true) if (src.nas) "A folder in the NAS." else "A folder." else "${size(e["size"].asDouble(0.0))} · ${ago(e["time"].asDouble(0.0))}") },
            confirmButton = { if (e["dir"] != true) Button(onClick = { ask = null; download(name) }) { Text("Download & open") } },
            dismissButton = {
                TextButton(onClick = {
                    ask = null
                    busy = "Deleting $name…"
                    App.app.background({ src.delete(rel(name)) }) { err ->
                        busy = null
                        Toast.makeText(context, err ?: if (src.nas) "Deleted for everyone. The NAS keeps it in .server-link-deleted for 30 days." else "Deleted on ${src.name}.", Toast.LENGTH_LONG).show()
                        reload++
                    }
                }) { Icon(Icons.Rounded.Delete, null); Spacer(Modifier.size(6.dp)); Text("Delete") }
            })
    }
    newFolder?.let { text ->
        AlertDialog(onDismissRequest = { newFolder = null }, title = { Text("New folder") },
            text = { OutlinedTextField(text, { newFolder = it }, singleLine = true, label = { Text("Name") }) },
            confirmButton = {
                Button(enabled = text.isNotBlank(), onClick = {
                    val n = text.trim()
                    newFolder = null
                    work({ src.mkdir(rel(n)) }) { reload++ }
                }) { Text("Make it") }
            }, dismissButton = { TextButton(onClick = { newFolder = null }) { Text("Cancel") } })
    }
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState())) {
        ScreenHeader(src.name, if (path.isNotEmpty()) "${src.name} › " + path.replace("/", " › ") else if (src.nas) "Files everyone in the network can get" else "All its files") {
            if (leave != null) IconButton(onClick = leave) { Icon(Icons.Rounded.Close, "Close") }
            IconButton(onClick = { newFolder = "" }) { Icon(Icons.Rounded.CreateNewFolder, "New folder") }
            IconButton(onClick = { reload++ }) { Icon(Icons.Rounded.Refresh, "Look again") }
        }
        Column(Modifier.padding(horizontal = 16.dp)) {
            Button(onClick = { pick.launch(arrayOf("*/*")) }, enabled = busy == null && problem == null && (src.nas || path.isNotEmpty()),
                modifier = Modifier.fillMaxWidth().height(56.dp), shape = RoundedCornerShape(18.dp)) {
                Icon(Icons.Rounded.Upload, null); Spacer(Modifier.size(8.dp)); Text(if (src.nas) "Put files in the NAS" else "Put files here")
            }
            busy?.let {
                Spacer(Modifier.height(10.dp))
                LinearProgressIndicator(Modifier.fillMaxWidth())
                Muted(it, Modifier.padding(top = 4.dp, start = 4.dp))
            }
            Spacer(Modifier.height(12.dp))
            val list = entries
            when {
                problem != null -> Group { Item(if (src.nas) "Can't open the NAS" else "Can't open ${src.name}", problem, icon = Icons.Rounded.Storage, tint = Color(0xFFF0A23B)) }
                list == null -> Box(Modifier.fillMaxWidth().padding(24.dp), contentAlignment = Alignment.Center) { CircularProgressIndicator() }
                else -> Group {
                    if (path.isNotEmpty()) Item("Back", null, icon = Icons.Rounded.ArrowBack, onClick = {
                        path = path.substringBeforeLast('/', "")
                    })
                    if (list.isEmpty()) Item("Empty", if (src.nas) "Put files in, and everyone in the network can get them." else null, icon = Icons.Rounded.Folder,
                        tint = MaterialTheme.colorScheme.outline)
                    for (e in list) {
                        val dir = e["dir"] == true
                        val name = e["name"].asStr()
                        Item(name, if (dir) "Folder" else "${size(e["size"].asDouble(0.0))} · ${ago(e["time"].asDouble(0.0))}",
                            icon = if (dir) Icons.Rounded.Folder else Icons.Rounded.InsertDriveFile,
                            tint = if (dir) Color(0xFFF0A23B) else Color(0xFF5B9BF0),
                            onClick = { if (dir) path = rel(name) else ask = e }) {
                            if (!dir) IconButton(onClick = { ask = e }) { Icon(Icons.Rounded.Delete, "Delete or download",
                                tint = MaterialTheme.colorScheme.outline) }
                        }
                    }
                }
            }
            Spacer(Modifier.height(16.dp))
            if (src.nas) TextButton(onClick = { showInfo = !showInfo }) { Text(if (showInfo) "Hide NAS computers ▾" else "NAS computers ▸") }
        }
        if (showInfo) NasInfo(node)
    }
}

@Composable
private fun NasInfo(node: org.mcos.serverlink.core.Node) {
    val on = node.nasOn()
    val computers = machinesOf(node).filter { it.kind != "phone" }
    val copies = computers.filter { node.peerState(it.id)["nas"].asBool() }
    val c = MaterialTheme.colorScheme
    val mint = Color(0xFF3DDC97)
    Column {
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
