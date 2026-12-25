// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import org.mcos.serverlink.core.Node

/** The node the screens show; reading it subscribes the screen to changes. */
@Composable
fun liveNode(): Node {
    App.app.version.intValue  // (recompose on every change)
    return App.app.node
}

@Composable
fun SectionTitle(text: String, modifier: Modifier = Modifier) {
    Text(text, style = MaterialTheme.typography.titleSmall, color = MaterialTheme.colorScheme.primary,
        modifier = modifier.padding(start = 4.dp, top = 20.dp, bottom = 8.dp))
}

@Composable
fun Muted(text: String, modifier: Modifier = Modifier) {
    Text(text, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = modifier)
}

@Composable
fun InfoCard(modifier: Modifier = Modifier, color: Color = MaterialTheme.colorScheme.surfaceContainerHigh,
             content: @Composable () -> Unit) {
    Card(modifier = modifier.fillMaxWidth(), shape = RoundedCornerShape(20.dp),
        colors = CardDefaults.cardColors(containerColor = color)) {
        Column(Modifier.padding(16.dp)) { content() }
    }
}

/** A round picture with the first letter of a name. */
@Composable
fun Avatar(name: String, size: Int = 44, emoji: String? = null) {
    Box(Modifier.size(size.dp).clip(CircleShape).background(if (emoji != null) MaterialTheme.colorScheme.secondaryContainer else avatarColor(name)),
        contentAlignment = Alignment.Center) {
        Text(emoji ?: name.trim().take(1).uppercase().ifEmpty { "?" }, color = Color.White,
            fontSize = (size * (if (emoji != null) 0.5 else 0.42)).sp, fontWeight = FontWeight.SemiBold)
    }
}

/** A small coloured label, like "Admin" or "Files". */
@Composable
fun Tag(text: String, color: Color = MaterialTheme.colorScheme.secondary) {
    Surface(shape = RoundedCornerShape(8.dp), color = color.copy(alpha = 0.16f)) {
        Text(text, color = color, style = MaterialTheme.typography.labelSmall, fontWeight = FontWeight.SemiBold,
            modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp))
    }
}

@Composable
fun Dot(on: Boolean) {
    Box(Modifier.size(9.dp).clip(CircleShape).background(if (on) Color(0xFF22C55E) else MaterialTheme.colorScheme.outlineVariant))
}

@Composable
fun Tags(vararg tags: Pair<String, Color>?) {
    Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
        for (t in tags) if (t != null) Tag(t.first, t.second)
    }
}

/** "Type a name" in a dialog. */
@Composable
fun AskText(title: String, start: String, label: String, confirm: String = "OK", onDone: (String?) -> Unit) {
    var value by remember { mutableStateOf(start) }
    AlertDialog(onDismissRequest = { onDone(null) },
        title = { Text(title) },
        text = { OutlinedTextField(value, { value = it }, label = { Text(label) }, singleLine = true, modifier = Modifier.fillMaxWidth()) },
        confirmButton = { TextButton(onClick = { onDone(value) }, enabled = value.isNotBlank()) { Text(confirm) } },
        dismissButton = { TextButton(onClick = { onDone(null) }) { Text("Cancel") } })
}

/** "Are you sure?" */
@Composable
fun Confirm(text: String, yes: String, onDone: (Boolean) -> Unit) {
    AlertDialog(onDismissRequest = { onDone(false) },
        text = { Text(text) },
        confirmButton = { TextButton(onClick = { onDone(true) }) { Text(yes) } },
        dismissButton = { TextButton(onClick = { onDone(false) }) { Text("Cancel") } })
}

@Composable
fun Gap(h: Int = 12) = Spacer(Modifier.padding(top = h.dp).width(1.dp))
