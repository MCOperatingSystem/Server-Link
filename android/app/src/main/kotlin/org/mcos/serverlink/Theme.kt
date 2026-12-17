// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.os.Build
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.dynamicDarkColorScheme
import androidx.compose.material3.dynamicLightColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext

/** Material 3: the phone's own colours (Android 12+), else Server Link's blue. */
@Composable
fun ServerLinkTheme(content: @Composable () -> Unit) {
    val dark = isSystemInDarkTheme()
    val context = LocalContext.current
    val colors = when {
        Build.VERSION.SDK_INT >= 31 -> if (dark) dynamicDarkColorScheme(context) else dynamicLightColorScheme(context)
        dark -> darkColorScheme(primary = Color(0xFF9CC2FF), secondary = Color(0xFFB7C6E4), tertiary = Color(0xFFD7BDE4))
        else -> lightColorScheme(primary = Color(0xFF2F64B8), secondary = Color(0xFF555F71), tertiary = Color(0xFF6E5676))
    }
    MaterialTheme(colorScheme = colors, content = content)
}

/** Each kind of channel has its colour (the same in the map, the lists and the chips). */
fun kindColor(type: String): Color = when (type) {
    "text" -> Color(0xFF3B82F6)
    "files" -> Color(0xFF10B981)
    "video" -> Color(0xFFF59E0B)
    "audio" -> Color(0xFFEC4899)
    else -> Color(0xFF8B5CF6)
}

fun kindName(type: String): String = when (type) {
    "text" -> "Text"
    "files" -> "Files"
    "video" -> "Live video"
    "audio" -> "Live sound"
    else -> "Mouse & keyboard"
}

fun kindEmoji(kind: String): String = when (kind) {
    "phone" -> "📱"
    "server" -> "🗄️"
    else -> "💻"
}

/** A colour for a person's round picture, from their name. */
fun avatarColor(seed: String): Color {
    val palette = listOf(0xFF5B8DEF, 0xFF34A853, 0xFFF29D38, 0xFFE8618C, 0xFF9C6ADE, 0xFF26A69A, 0xFFEF5350, 0xFF7E8C9A)
    return Color(palette[Math.floorMod(seed.hashCode(), palette.size)])
}
