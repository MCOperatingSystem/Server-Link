// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink.core

import java.io.ByteArrayOutputStream
import java.io.InputStream
import java.io.OutputStream

/*
 * Live video and sound go through channels the way the computers send them: MPEG-TS with
 * H.264 video and Opus sound (ffmpeg's "-f mpegts"). These two classes write and read that,
 * so the phone can send its camera and microphone and show and play what arrives.
 */

private const val PMT_PID = 0x1000
private const val VIDEO_PID = 0x100
private const val AUDIO_PID = 0x101

/** MPEG-2's CRC-32 (the one PAT and PMT carry). */
internal fun crc32Mpeg(b: ByteArray, from: Int, to: Int): Int {
    var crc = -1
    for (i in from until to) {
        crc = crc xor ((b[i].toInt() and 0xFF) shl 24)
        repeat(8) { crc = if (crc and Int.MIN_VALUE != 0) (crc shl 1) xor 0x04C11DB7 else crc shl 1 }
    }
    return crc
}

/** The H.264 NAL unit types in an Annex-B access unit (5 = a key frame, 7 = SPS, 8 = PPS). */
fun nalTypes(au: ByteArray): List<Int> {
    val out = mutableListOf<Int>()
    var i = 0
    while (i + 3 < au.size) {
        if (au[i].toInt() == 0 && au[i + 1].toInt() == 0 && au[i + 2].toInt() == 1) {
            out.add(au[i + 3].toInt() and 0x1F)
            i += 3
        } else i++
    }
    return out
}

/** Writes MPEG-TS with one H.264 stream, one Opus stream, or both. */
class TsMuxer(private val out: OutputStream, private val video: Boolean, private val audioChannels: Int) {
    private val cc = IntArray(0x2000)
    private var lastTables = Long.MIN_VALUE
    private val pcrPid = if (video) VIDEO_PID else AUDIO_PID

    /** SPS and PPS (Annex-B), put before every key frame that doesn't carry them. */
    var videoConfig: ByteArray? = null

    @Synchronized
    fun video(au: ByteArray, ptsUs: Long, key: Boolean) {
        val types = nalTypes(au)
        val data = if (key && 7 !in types && videoConfig != null) videoConfig!! + au else au
        tables(ptsUs, key)
        write(VIDEO_PID, pes(0xE0, data, ptsUs, bounded = false), ptsUs, key)
    }

    @Synchronized
    fun opus(packet: ByteArray, ptsUs: Long) {
        val b = ByteArrayOutputStream()
        b.write(0x7F)
        b.write(0xE0)  // (Opus control header, no trimming)
        var n = packet.size
        while (n >= 255) { b.write(255); n -= 255 }
        b.write(n)
        b.write(packet)
        tables(ptsUs, false)
        write(AUDIO_PID, pes(0xBD, b.toByteArray(), ptsUs, bounded = true), ptsUs, !video)
    }

    private fun tables(ptsUs: Long, key: Boolean) {
        if (!key && ptsUs - lastTables < 400_000 && lastTables != Long.MIN_VALUE) return
        lastTables = ptsUs
        section(0, byteArrayOf(0x00, 0x00, 0x00, 0x00, 0x01, 0xC1.toByte(), 0x00, 0x00, 0x00, 0x01,
            (0xE0 or (PMT_PID shr 8)).toByte(), (PMT_PID and 0xFF).toByte()))
        val s = ByteArrayOutputStream()
        s.write(byteArrayOf(0x02, 0x00, 0x00, 0x00, 0x01, 0xC1.toByte(), 0x00, 0x00,
            (0xE0 or (pcrPid shr 8)).toByte(), (pcrPid and 0xFF).toByte(), 0xF0.toByte(), 0x00))
        if (video) s.write(byteArrayOf(0x1B, (0xE0 or (VIDEO_PID shr 8)).toByte(), (VIDEO_PID and 0xFF).toByte(), 0xF0.toByte(), 0x00))
        if (audioChannels > 0) {
            val desc = byteArrayOf(0x05, 4, 'O'.code.toByte(), 'p'.code.toByte(), 'u'.code.toByte(), 's'.code.toByte(),
                0x7F, 2, 0x80.toByte(), audioChannels.toByte())
            s.write(byteArrayOf(0x06, (0xE0 or (AUDIO_PID shr 8)).toByte(), (AUDIO_PID and 0xFF).toByte(), 0xF0.toByte(), desc.size.toByte()))
            s.write(desc)
        }
        section(PMT_PID, s.toByteArray())
    }

    /** One PSI section (table bytes from table_id on, without length and CRC filled in). */
    private fun section(pid: Int, body: ByteArray) {
        val len = body.size - 3 + 4  // (after the length field, CRC included)
        body[1] = (0xB0 or (len shr 8)).toByte()
        body[2] = (len and 0xFF).toByte()
        val crc = crc32Mpeg(body, 0, body.size)
        val p = ByteArray(188) { 0xFF.toByte() }
        p[0] = 0x47
        p[1] = (0x40 or (pid shr 8)).toByte()
        p[2] = (pid and 0xFF).toByte()
        p[3] = (0x10 or next(pid)).toByte()
        p[4] = 0  // (pointer field)
        System.arraycopy(body, 0, p, 5, body.size)
        val at = 5 + body.size
        p[at] = (crc ushr 24).toByte(); p[at + 1] = (crc ushr 16).toByte(); p[at + 2] = (crc ushr 8).toByte(); p[at + 3] = crc.toByte()
        out.write(p)
    }

    private fun next(pid: Int): Int {
        val c = cc[pid]
        cc[pid] = (c + 1) and 0x0F
        return c
    }

    private fun pes(streamId: Int, data: ByteArray, ptsUs: Long, bounded: Boolean): ByteArray {
        val pts = 90_000L + ptsUs * 9 / 100
        val len = data.size + 8
        val h = byteArrayOf(0, 0, 1, streamId.toByte(),
            (if (bounded && len < 65536) len shr 8 else 0).toByte(), (if (bounded && len < 65536) len and 0xFF else 0).toByte(),
            0x80.toByte(), 0x80.toByte(), 5,
            (0x21 or ((pts shr 29) and 0x0E).toInt()).toByte(), (pts shr 22).toByte(),
            (((pts shr 14) and 0xFE) or 1).toByte(), (pts shr 7).toByte(), (((pts shl 1) and 0xFE) or 1).toByte())
        return h + data
    }

    private fun write(pid: Int, pes: ByteArray, ptsUs: Long, key: Boolean) {
        var off = 0
        var first = true
        while (off < pes.size) {
            val af = ByteArrayOutputStream()
            if (first && (pid == pcrPid || key)) {
                val pcr = 90_000L + ptsUs * 9 / 100 - 9000  // (a tenth of a second ahead of the picture)
                var flags = 0
                if (key) flags = flags or 0x40
                if (pid == pcrPid) flags = flags or 0x10
                af.write(flags)
                if (pid == pcrPid) {
                    af.write((pcr shr 25).toInt()); af.write((pcr shr 17).toInt()); af.write((pcr shr 9).toInt())
                    af.write((pcr shr 1).toInt()); af.write((((pcr and 1) shl 7) or 0x7E).toInt()); af.write(0)
                }
            }
            var afBytes = af.toByteArray()
            var afTotal = if (afBytes.isEmpty()) 0 else afBytes.size + 1
            val left = pes.size - off
            if (left < 184 - afTotal) {  // (the last bit: filled up with stuffing)
                val want = 184 - left
                afBytes = if (want == 1) ByteArray(0) else (if (afBytes.isEmpty()) byteArrayOf(0) else afBytes) +
                    ByteArray(want - 1 - maxOf(afBytes.size, 1)) { 0xFF.toByte() }
                afTotal = want
            }
            val p = ByteArray(188)
            p[0] = 0x47
            p[1] = ((if (first) 0x40 else 0) or (pid shr 8)).toByte()
            p[2] = (pid and 0xFF).toByte()
            p[3] = ((if (afTotal > 0) 0x30 else 0x10) or next(pid)).toByte()
            var at = 4
            if (afTotal > 0) {
                p[at++] = (afTotal - 1).toByte()
                System.arraycopy(afBytes, 0, p, at, afBytes.size)
                at += afBytes.size
            }
            val n = 188 - at
            System.arraycopy(pes, off, p, at, n)
            off += n
            out.write(p)
            first = false
        }
        out.flush()
    }
}

/** Reads MPEG-TS: H.264 access units and Opus packets, as they arrive. */
class TsDemuxer(private val onVideo: (ByteArray, Long) -> Unit, private val onOpus: (ByteArray, Long) -> Unit) {
    private var pmtPid = -1
    private val kinds = HashMap<Int, String>()  // pid -> "video" | "opus"
    private val bufs = HashMap<Int, ByteArrayOutputStream>()

    /** Opus channels the stream says it has (2 until it says). */
    var opusChannels = 2
        private set

    fun run(inp: InputStream) {
        val p = ByteArray(188)
        while (true) {
            var got = 0
            while (got < 188) {
                val n = inp.read(p, got, 188 - got)
                if (n < 0) { flushAll(); return }
                got += n
            }
            if (p[0].toInt() != 0x47) {  // (lost step: find the next packet start)
                val i = p.indexOfFirst { it.toInt() == 0x47 }
                if (i > 0) {
                    System.arraycopy(p, i, p, 0, 188 - i)
                    var more = 188 - i
                    while (more < 188) {
                        val n = inp.read(p, more, 188 - more)
                        if (n < 0) return
                        more += n
                    }
                } else continue
            }
            packet(p)
        }
    }

    fun packet(p: ByteArray) {
        val pusi = p[1].toInt() and 0x40 != 0
        val pid = ((p[1].toInt() and 0x1F) shl 8) or (p[2].toInt() and 0xFF)
        val afc = (p[3].toInt() shr 4) and 3
        var at = 4
        if (afc == 2 || afc == 0) return
        if (afc == 3) at += 1 + (p[4].toInt() and 0xFF)
        if (at >= 188) return
        when {
            pid == 0 && pusi -> pat(p, at + 1 + (p[at].toInt() and 0xFF))
            pid == pmtPid && pusi -> pmt(p, at + 1 + (p[at].toInt() and 0xFF))
            kinds.containsKey(pid) -> {
                if (pusi) flush(pid)
                val b = bufs.getOrPut(pid) { ByteArrayOutputStream() }
                if (pusi || b.size() > 0) b.write(p, at, 188 - at)
                val bytes = b.size()
                if (bytes >= 6) {  // (a PES that says its length is done when it's all there)
                    val arr = b.toByteArray()
                    val len = ((arr[4].toInt() and 0xFF) shl 8) or (arr[5].toInt() and 0xFF)
                    if (len > 0 && bytes >= len + 6) flush(pid)
                }
            }
        }
    }

    private fun pat(p: ByteArray, at: Int) {
        if (at + 12 > 188 || p[at].toInt() != 0) return
        val len = ((p[at + 1].toInt() and 0x0F) shl 8) or (p[at + 2].toInt() and 0xFF)
        var i = at + 8
        while (i + 4 <= minOf(at + 3 + len - 4, 188)) {
            val prog = ((p[i].toInt() and 0xFF) shl 8) or (p[i + 1].toInt() and 0xFF)
            if (prog != 0) { pmtPid = ((p[i + 2].toInt() and 0x1F) shl 8) or (p[i + 3].toInt() and 0xFF); return }
            i += 4
        }
    }

    private fun pmt(p: ByteArray, at: Int) {
        if (at + 12 > 188 || p[at].toInt() != 2) return
        val len = ((p[at + 1].toInt() and 0x0F) shl 8) or (p[at + 2].toInt() and 0xFF)
        val end = minOf(at + 3 + len - 4, 188)
        val info = ((p[at + 10].toInt() and 0x0F) shl 8) or (p[at + 11].toInt() and 0xFF)
        var i = at + 12 + info
        while (i + 5 <= end) {
            val type = p[i].toInt() and 0xFF
            val pid = ((p[i + 1].toInt() and 0x1F) shl 8) or (p[i + 2].toInt() and 0xFF)
            val esLen = ((p[i + 3].toInt() and 0x0F) shl 8) or (p[i + 4].toInt() and 0xFF)
            var opus = false
            var d = i + 5
            while (d + 2 <= minOf(i + 5 + esLen, end)) {
                val tag = p[d].toInt() and 0xFF
                val dl = p[d + 1].toInt() and 0xFF
                if (tag == 0x05 && dl >= 4 && String(p, d + 2, 4, Charsets.US_ASCII) == "Opus") opus = true
                if (tag == 0x7F && dl >= 2 && (p[d + 2].toInt() and 0xFF) == 0x80) {
                    val c = p[d + 3].toInt() and 0xFF
                    if (c in 1..2) opusChannels = c
                }
                d += 2 + dl
            }
            if (type == 0x1B) kinds[pid] = "video"
            else if (type == 0x06 && opus) kinds[pid] = "opus"
            i += 5 + esLen
        }
    }

    private fun flushAll() = kinds.keys.toList().forEach { flush(it) }

    private fun flush(pid: Int) {
        val b = bufs[pid] ?: return
        val pes = b.toByteArray()
        b.reset()
        if (pes.size < 9 || pes[0].toInt() != 0 || pes[1].toInt() != 0 || pes[2].toInt() != 1) return
        val flags = pes[7].toInt() and 0xFF
        val hl = pes[8].toInt() and 0xFF
        var pts = -1L
        if (flags and 0x80 != 0 && pes.size >= 14) {
            pts = (((pes[9].toLong() shr 1) and 7) shl 30) or ((pes[10].toLong() and 0xFF) shl 22) or
                (((pes[11].toLong() and 0xFF) shr 1) shl 15) or ((pes[12].toLong() and 0xFF) shl 7) or ((pes[13].toLong() and 0xFF) shr 1)
        }
        val ptsUs = if (pts < 0) -1 else pts * 100 / 9
        val start = 9 + hl
        if (start > pes.size) return
        val data = pes.copyOfRange(start, pes.size)
        if (kinds[pid] == "video") onVideo(data, ptsUs) else opusPackets(data, ptsUs)
    }

    private fun opusPackets(d: ByteArray, ptsUs: Long) {
        var i = 0
        var t = ptsUs
        while (i + 2 <= d.size && (d[i].toInt() and 0xFF) == 0x7F && (d[i + 1].toInt() and 0xE0) == 0xE0) {
            val flags = d[i + 1].toInt() and 0xFF
            i += 2
            var size = 0
            while (i < d.size) {
                val b = d[i++].toInt() and 0xFF
                size += b
                if (b != 255) break
            }
            if (flags and 0x10 != 0) i += 2
            if (flags and 0x08 != 0) i += 2
            if (flags and 0x04 != 0 && i < d.size) i += 1 + (d[i].toInt() and 0xFF)
            if (size <= 0 || i + size > d.size) return
            onOpus(d.copyOfRange(i, i + size), t)
            i += size
            if (t >= 0) t += 20_000
        }
    }
}
