// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.net.Uri
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp
import com.google.zxing.BarcodeFormat
import com.google.zxing.EncodeHintType
import com.google.zxing.qrcode.QRCodeWriter
import org.mcos.serverlink.core.Node

/**
 * Joining by QR code: a computer or an admin phone shows
 *   serverlink://join?c=CODE&n=NETWORK&a=ADDRESS,ADDRESS&p=PORT
 * and a phone scans it (in Server Link, or with its camera app, which opens Server Link).
 * The code is what lets it in; the addresses only say where to ask first.
 */
fun joinLink(code: String, network: String, addresses: List<String>, port: Int): String =
    Uri.Builder().scheme("serverlink").authority("join")
        .appendQueryParameter("c", code).appendQueryParameter("n", network)
        .appendQueryParameter("a", addresses.joinToString(",")).appendQueryParameter("p", port.toString())
        .build().toString()

data class JoinLink(val code: String, val network: String, val targets: List<Triple<String, Int, Boolean>>)

/** What a scanned QR code says, or null when it isn't a Server Link one. */
fun parseJoinLink(text: String?): JoinLink? {
    val t = text?.trim() ?: return null
    val u = try { Uri.parse(t) } catch (e: Exception) { return null }
    if (u.scheme != "serverlink" || u.host != "join") {
        // (a bare code like K7QM2-XPA9D works too)
        return if (Regex("[A-Z0-9]{5}-?[A-Z0-9]{5}").matches(t.uppercase())) JoinLink(t.uppercase(), "", emptyList()) else null
    }
    val code = u.getQueryParameter("c")?.takeIf { it.isNotBlank() } ?: return null
    val port = u.getQueryParameter("p")?.toIntOrNull() ?: Node.PORT
    val addrs = (u.getQueryParameter("a") ?: "").split(",").map { it.trim() }.filter { it.isNotEmpty() }
    return JoinLink(code, u.getQueryParameter("n") ?: "", addrs.map { Triple(it, port, true) })
}

/** A QR code, drawn square by square (always black on white, so every camera reads it). */
@Composable
fun QrImage(text: String, sizeDp: Int) {
    val matrix = remember(text) {
        QRCodeWriter().encode(text, BarcodeFormat.QR_CODE, 0, 0, mapOf(EncodeHintType.MARGIN to 0))
    }
    Canvas(Modifier.size(sizeDp.dp)) {
        val n = matrix.width
        val cell = size.width / n
        drawRect(Color.White)
        for (y in 0 until n) for (x in 0 until n) if (matrix.get(x, y))
            drawRect(Color.Black, Offset(x * cell, y * cell), Size(cell + 0.5f, cell + 0.5f))
    }
}
