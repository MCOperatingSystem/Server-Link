// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink.core

import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.Socket

/** Just enough HTTP/1.1 for Server Link: one request per connection, JSON bodies. */
object Http {
    class Head(val method: String, val path: String, val status: Int, val headers: Map<String, String>)
    class Response(val status: Int, val body: ByteArray)

    private fun line(inp: InputStream): String {
        val b = ByteArrayOutputStream()
        while (true) {
            val c = inp.read()
            if (c < 0) { if (b.size() == 0) throw IOException("closed"); break }
            if (c == '\n'.code) break
            if (c != '\r'.code) b.write(c)
            if (b.size() > 16384) throw IOException("line too long")
        }
        return b.toString("ISO-8859-1")
    }

    /** A request's or a response's first line and headers. */
    fun readHead(inp: InputStream): Head {
        val first = line(inp)
        val headers = HashMap<String, String>()
        while (true) {
            val l = line(inp)
            if (l.isEmpty()) break
            val i = l.indexOf(':')
            if (i > 0) headers[l.substring(0, i).trim().lowercase()] = l.substring(i + 1).trim()
            if (headers.size > 100) throw IOException("too many headers")
        }
        val parts = first.split(" ")
        return if (first.startsWith("HTTP/")) Head("", "", parts.getOrNull(1)?.toIntOrNull() ?: 0, headers)
        else Head(parts.getOrElse(0) { "" }, parts.getOrElse(1) { "/" }, 0, headers)
    }

    fun readBody(inp: InputStream, head: Head, limit: Int = 1 shl 20): ByteArray {
        val n = head.headers["content-length"]?.toIntOrNull()
        val out = ByteArrayOutputStream()
        val buf = ByteArray(65536)
        if (n != null) {
            if (n > limit) throw IOException("too big")
            var left = n
            while (left > 0) {
                val r = inp.read(buf, 0, minOf(buf.size, left))
                if (r < 0) break
                out.write(buf, 0, r)
                left -= r
            }
        } else if (head.status != 0) {  // (an answer without a length: until the connection ends)
            while (true) {
                val r = inp.read(buf)
                if (r < 0) break
                out.write(buf, 0, r)
                if (out.size() > limit) throw IOException("too big")
            }
        }
        return out.toByteArray()
    }

    fun request(s: Socket, method: String, path: String, body: ByteArray?, headers: Map<String, String> = emptyMap()): Response {
        val out = s.getOutputStream()
        val sb = StringBuilder("$method $path HTTP/1.1\r\nHost: server-link\r\nConnection: close\r\n")
        for ((k, v) in headers) sb.append("$k: $v\r\n")
        if (body != null) sb.append("Content-Type: application/json\r\nContent-Length: ${body.size}\r\n")
        else if (method == "POST") sb.append("Content-Length: 0\r\n")
        sb.append("\r\n")
        out.write(sb.toString().toByteArray())
        if (body != null) out.write(body)
        out.flush()
        val inp = java.io.BufferedInputStream(s.getInputStream())
        val head = readHead(inp)
        return Response(head.status, readBody(inp, head, 8 shl 20))
    }

    fun respond(out: OutputStream, status: Int, data: Any?) {
        val body = Json.dumps(data).toByteArray()
        val text = when (status) { 200 -> "OK"; 400 -> "Bad Request"; 401 -> "Unauthorized"; 403 -> "Forbidden"
            404 -> "Not Found"; 409 -> "Conflict"; else -> "Error" }
        out.write(("HTTP/1.1 $status $text\r\nContent-Type: application/json\r\nContent-Length: ${body.size}\r\n" +
            "Connection: close\r\n\r\n").toByteArray())
        out.write(body)
        out.flush()
    }
}
