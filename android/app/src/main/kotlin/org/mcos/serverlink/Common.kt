// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.KeyboardArrowDown
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.style.TextOverflow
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
    Text(text.uppercase(), style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = modifier.padding(start = 8.dp, top = 24.dp, bottom = 10.dp))
}

@Composable
fun Muted(text: String, modifier: Modifier = Modifier) {
    Text(text, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = modifier)
}

/** A screen's big title (instead of a plain app bar), with room for buttons on the right. */
@Composable
fun ScreenHeader(title: String, subtitle: String? = null, onTitle: (() -> Unit)? = null,
                 trailing: @Composable () -> Unit = {}) {
    Row(Modifier.fillMaxWidth().statusBarsPadding().padding(start = 20.dp, end = 12.dp, top = 18.dp, bottom = 10.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f).then(if (onTitle != null) Modifier.clip(RoundedCornerShape(12.dp)).clickable(onClick = onTitle) else Modifier)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(title, style = MaterialTheme.typography.headlineMedium, maxLines = 1, overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f, fill = false))
                if (onTitle != null) Icon(Icons.Rounded.KeyboardArrowDown, contentDescription = null,
                    tint = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            if (subtitle != null) Muted(subtitle)
        }
        trailing()
    }
}

@Composable
fun InfoCard(modifier: Modifier = Modifier, color: Color = MaterialTheme.colorScheme.surfaceContainerLow,
             content: @Composable () -> Unit) {
    Card(modifier = modifier.fillMaxWidth(), shape = RoundedCornerShape(24.dp),
        colors = CardDefaults.cardColors(containerColor = color)) {
        Column(Modifier.padding(18.dp)) { content() }
    }
}

/** Rows that belong together, in one rounded card with thin lines between them. */
@Composable
fun Group(modifier: Modifier = Modifier, content: @Composable GroupScope.() -> Unit) {
    Card(modifier = modifier.fillMaxWidth(), shape = RoundedCornerShape(24.dp),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceContainerLow)) {
        Column(Modifier.padding(vertical = 6.dp)) { GroupScope().content() }
    }
}

class GroupScope {
    private var first = true

    /** One row: a round icon, a title and a line under it, and something on the right. */
    @Composable
    fun Item(title: String, subtitle: String? = null, icon: ImageVector? = null, tint: Color = MaterialTheme.colorScheme.primary,
             lead: (@Composable () -> Unit)? = null, titleColor: Color = MaterialTheme.colorScheme.onSurface,
             onClick: (() -> Unit)? = null, trailing: @Composable () -> Unit = {}) {
        if (!first) HorizontalDivider(Modifier.padding(start = if (icon != null || lead != null) 72.dp else 18.dp),
            color = MaterialTheme.colorScheme.outlineVariant)
        first = false
        Row(Modifier.fillMaxWidth().then(if (onClick != null) Modifier.clickable(onClick = onClick) else Modifier)
            .padding(horizontal = 16.dp, vertical = 12.dp), verticalAlignment = Alignment.CenterVertically) {
            when {
                lead != null -> lead()
                icon != null -> IconBadge(icon, tint)
            }
            Column(Modifier.weight(1f).padding(start = if (icon != null || lead != null) 14.dp else 2.dp)) {
                Text(title, style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.Medium, color = titleColor,
                    maxLines = 1, overflow = TextOverflow.Ellipsis)
                if (!subtitle.isNullOrEmpty()) Text(subtitle, style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Box(Modifier.padding(start = 8.dp)) { trailing() }
        }
    }

    @Composable
    fun Note(text: String) {
        Muted(text, Modifier.padding(horizontal = 18.dp, vertical = 8.dp))
    }
}

/** An icon on a soft round patch of its colour. */
@Composable
fun IconBadge(icon: ImageVector, tint: Color, size: Int = 42) {
    Box(Modifier.size(size.dp).clip(CircleShape).background(tint.copy(alpha = 0.16f)), contentAlignment = Alignment.Center) {
        Icon(icon, contentDescription = null, tint = tint, modifier = Modifier.size((size * 0.52).dp))
    }
}

/** A round picture: the first letter of a name, or an icon for a kind of machine. */
@Composable
fun Avatar(name: String, size: Int = 44, icon: ImageVector? = null) {
    val c = avatarColor(name)
    Box(Modifier.size(size.dp).clip(CircleShape).background(if (icon != null) c.copy(alpha = 0.18f) else c),
        contentAlignment = Alignment.Center) {
        if (icon != null) Icon(icon, contentDescription = null, tint = c, modifier = Modifier.size((size * 0.5).dp))
        else Text(name.trim().take(1).uppercase().ifEmpty { "?" }, color = Color.White,
            fontSize = (size * 0.42).sp, fontWeight = FontWeight.SemiBold)
    }
}

/** A small coloured label, like "Admin" or "Files". */
@Composable
fun Tag(text: String, color: Color = MaterialTheme.colorScheme.secondary) {
    Surface(shape = RoundedCornerShape(50), color = color.copy(alpha = 0.16f)) {
        Text(text, color = color, style = MaterialTheme.typography.labelSmall,
            modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp))
    }
}

@Composable
fun Dot(on: Boolean, size: Int = 10) {
    Box(Modifier.size(size.dp).clip(CircleShape).background(MaterialTheme.colorScheme.surface).padding(2.dp)
        .clip(CircleShape).background(if (on) Color(0xFF22C55E) else MaterialTheme.colorScheme.outline))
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
