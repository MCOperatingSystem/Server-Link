// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Computer
import androidx.compose.material.icons.rounded.Dns
import androidx.compose.material.icons.rounded.PhoneAndroid
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp

/** Server Link's own look: deep night blue with a mint accent (dark), or soft grey-white (light). */
private val Dark = darkColorScheme(
    primary = Color(0xFF3DDC97), onPrimary = Color(0xFF00281A),
    primaryContainer = Color(0xFF0F3A2A), onPrimaryContainer = Color(0xFFB6F5D8),
    secondary = Color(0xFF7CB7FF), onSecondary = Color(0xFF002A52),
    secondaryContainer = Color(0xFF15304F), onSecondaryContainer = Color(0xFFD3E6FF),
    tertiary = Color(0xFFC4A7FF), onTertiary = Color(0xFF2A1260),
    tertiaryContainer = Color(0xFF2E2350), onTertiaryContainer = Color(0xFFEBDDFF),
    background = Color(0xFF0B0F14), onBackground = Color(0xFFE7ECF2),
    surface = Color(0xFF0B0F14), onSurface = Color(0xFFE7ECF2),
    surfaceVariant = Color(0xFF1A212B), onSurfaceVariant = Color(0xFF8C97A5),
    surfaceContainerLowest = Color(0xFF080B0F), surfaceContainerLow = Color(0xFF11161D),
    surfaceContainer = Color(0xFF151B23), surfaceContainerHigh = Color(0xFF1A212B),
    surfaceContainerHighest = Color(0xFF222A35),
    outline = Color(0xFF34404F), outlineVariant = Color(0xFF232B36),
    error = Color(0xFFFF6B6B), onError = Color(0xFF3B0000),
    errorContainer = Color(0xFF3D1518), onErrorContainer = Color(0xFFFFDAD6),
)

private val Light = lightColorScheme(
    primary = Color(0xFF0E9F6E), onPrimary = Color.White,
    primaryContainer = Color(0xFFD5F5E7), onPrimaryContainer = Color(0xFF003825),
    secondary = Color(0xFF2563EB), onSecondary = Color.White,
    secondaryContainer = Color(0xFFDCE7FF), onSecondaryContainer = Color(0xFF0B2A66),
    tertiary = Color(0xFF7C3AED), onTertiary = Color.White,
    tertiaryContainer = Color(0xFFEDE4FF), onTertiaryContainer = Color(0xFF2E1065),
    background = Color(0xFFF3F5F8), onBackground = Color(0xFF0F172A),
    surface = Color(0xFFF3F5F8), onSurface = Color(0xFF0F172A),
    surfaceVariant = Color(0xFFE6EBF1), onSurfaceVariant = Color(0xFF5B6675),
    surfaceContainerLowest = Color.White, surfaceContainerLow = Color.White,
    surfaceContainer = Color.White, surfaceContainerHigh = Color(0xFFECF0F4),
    surfaceContainerHighest = Color(0xFFE2E8EE),
    outline = Color(0xFFC9D1DB), outlineVariant = Color(0xFFE3E8EE),
    error = Color(0xFFDC2626), errorContainer = Color(0xFFFDE2E2), onErrorContainer = Color(0xFF5F0B0B),
)

private val Type = Typography().let { t ->
    t.copy(
        displaySmall = t.displaySmall.copy(fontWeight = FontWeight.Bold, letterSpacing = (-0.5).sp),
        headlineLarge = t.headlineLarge.copy(fontWeight = FontWeight.Bold, letterSpacing = (-0.5).sp),
        headlineMedium = t.headlineMedium.copy(fontWeight = FontWeight.Bold, letterSpacing = (-0.3).sp),
        headlineSmall = t.headlineSmall.copy(fontWeight = FontWeight.SemiBold),
        titleLarge = t.titleLarge.copy(fontWeight = FontWeight.SemiBold),
        titleMedium = t.titleMedium.copy(fontWeight = FontWeight.SemiBold),
        titleSmall = t.titleSmall.copy(fontWeight = FontWeight.SemiBold),
        labelLarge = t.labelLarge.copy(fontWeight = FontWeight.SemiBold),
        labelSmall = TextStyle(fontSize = 11.sp, fontWeight = FontWeight.SemiBold, letterSpacing = 0.6.sp),
    )
}

@Composable
fun ServerLinkTheme(dark: Boolean = isSystemInDarkTheme(), content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = if (dark) Dark else Light, typography = Type, content = content)
}

/** Each kind of channel has its colour (older networks' channels still show up in a few places). */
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

/** The picture for a kind of machine. */
fun kindIcon(kind: String): ImageVector = when (kind) {
    "phone" -> Icons.Rounded.PhoneAndroid
    "server" -> Icons.Rounded.Dns
    else -> Icons.Rounded.Computer
}

/** A colour for a round picture, from a name. */
fun avatarColor(seed: String): Color {
    val palette = listOf(0xFF4F8EF7, 0xFF22B07D, 0xFFF0A23B, 0xFFE5658F, 0xFF9B72E8, 0xFF20A9B4, 0xFFE8684A, 0xFF6C7A92)
    return Color(palette[Math.floorMod(seed.hashCode(), palette.size)])
}
