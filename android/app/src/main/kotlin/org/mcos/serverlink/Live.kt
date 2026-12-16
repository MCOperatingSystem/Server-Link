// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.annotation.SuppressLint
import android.content.Context
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CaptureRequest
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.media.MediaRecorder
import android.os.Bundle
import android.os.Handler
import android.os.HandlerThread
import android.util.Range
import android.view.Surface
import org.mcos.serverlink.core.TsDemuxer
import org.mcos.serverlink.core.TsMuxer
import org.mcos.serverlink.core.nalTypes
import java.io.InputStream
import java.io.OutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder

/*
 * Live video and sound on the phone, in the same form the computers use (MPEG-TS with
 * H.264 and Opus): players for what arrives, and the camera and microphone for sending.
 */

/** Shows the H.264 video that arrives on a surface. size(w, h) is told when the picture's size is known. */
class VideoPlayer(private val surface: Surface, private val size: (Int, Int) -> Unit) {
    @Volatile private var stopped = false

    fun stop() { stopped = true }

    /** Runs until the stream ends (or stop()). */
    fun run(inp: InputStream) {
        var codec: MediaCodec? = null
        val info = MediaCodec.BufferInfo()
        try {
            TsDemuxer({ au, ptsUs ->
                if (stopped) throw InterruptedException()
                if (codec == null) {
                    val types = nalTypes(au)
                    if (7 !in types || 8 !in types) return@TsDemuxer  // (wait for a key frame with its SPS/PPS)
                    val f = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, 1920, 1080)
                    nal(au, 7)?.let { f.setByteBuffer("csd-0", ByteBuffer.wrap(it)) }
                    nal(au, 8)?.let { f.setByteBuffer("csd-1", ByteBuffer.wrap(it)) }
                    f.setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 4 shl 20)
                    if (android.os.Build.VERSION.SDK_INT >= 30) f.setInteger(MediaFormat.KEY_LOW_LATENCY, 1)
                    codec = MediaCodec.createDecoderByType(MediaFormat.MIMETYPE_VIDEO_AVC).apply {
                        configure(f, surface, null, 0)
                        start()
                    }
                }
                val c = codec!!
                val i = c.dequeueInputBuffer(50_000)
                if (i >= 0) {
                    val b = c.getInputBuffer(i)!!
                    b.clear()
                    if (au.size <= b.capacity()) {
                        b.put(au)
                        c.queueInputBuffer(i, 0, au.size, maxOf(ptsUs, 0), 0)
                    } else c.queueInputBuffer(i, 0, 0, 0, 0)
                }
                while (true) {
                    val o = c.dequeueOutputBuffer(info, 0)
                    if (o >= 0) c.releaseOutputBuffer(o, true)
                    else if (o == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                        val of = c.outputFormat
                        val w = of.getInteger(MediaFormat.KEY_WIDTH)
                        val h = of.getInteger(MediaFormat.KEY_HEIGHT)
                        val cw = if (of.containsKey("crop-right")) of.getInteger("crop-right") - of.getInteger("crop-left") + 1 else w
                        val ch = if (of.containsKey("crop-bottom")) of.getInteger("crop-bottom") - of.getInteger("crop-top") + 1 else h
                        size(cw, ch)
                    } else if (o != MediaCodec.INFO_OUTPUT_BUFFERS_CHANGED) break
                }
            }, { _, _ -> }).run(inp)
        } catch (e: InterruptedException) {
        } finally {
            try { codec?.stop() } catch (e: Exception) { }
            try { codec?.release() } catch (e: Exception) { }
        }
    }

    /** One NAL unit of the given type, with its start code. */
    private fun nal(au: ByteArray, type: Int): ByteArray? {
        val starts = mutableListOf<Int>()
        var i = 0
        while (i + 3 < au.size) {
            if (au[i].toInt() == 0 && au[i + 1].toInt() == 0 && au[i + 2].toInt() == 1) { starts.add(i); i += 3 } else i++
        }
        for ((k, s) in starts.withIndex()) {
            if (au[s + 3].toInt() and 0x1F != type) continue
            var end = if (k + 1 < starts.size) starts[k + 1] else au.size
            if (end > s && end < au.size && au[end - 1].toInt() == 0) end--  // (a 4-byte start code's first zero)
            return byteArrayOf(0, 0, 0, 1) + au.copyOfRange(s + 3, end)
        }
        return null
    }
}

/** Plays the Opus sound that arrives. */
class AudioPlayer {
    @Volatile private var stopped = false
    @Volatile var muted = false

    fun stop() { stopped = true }

    fun run(inp: InputStream) {
        var codec: MediaCodec? = null
        var track: AudioTrack? = null
        val info = MediaCodec.BufferInfo()
        val demux = arrayOfNulls<TsDemuxer>(1)
        try {
            demux[0] = TsDemuxer({ _, _ -> }, { pkt, ptsUs ->
                if (stopped) throw InterruptedException()
                if (codec == null) {
                    val channels = demux[0]!!.opusChannels
                    codec = MediaCodec.createDecoderByType(MediaFormat.MIMETYPE_AUDIO_OPUS).apply {
                        configure(opusFormat(channels), null, null, 0)
                        start()
                    }
                    track = AudioTrack.Builder()
                        .setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
                        .setAudioFormat(AudioFormat.Builder().setSampleRate(48000).setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                            .setChannelMask(if (channels == 1) AudioFormat.CHANNEL_OUT_MONO else AudioFormat.CHANNEL_OUT_STEREO).build())
                        .setBufferSizeInBytes(maxOf(AudioTrack.getMinBufferSize(48000,
                            if (channels == 1) AudioFormat.CHANNEL_OUT_MONO else AudioFormat.CHANNEL_OUT_STEREO,
                            AudioFormat.ENCODING_PCM_16BIT), 48000 * 2 * channels / 10))
                        .setTransferMode(AudioTrack.MODE_STREAM)
                        .build().apply { play() }
                }
                val c = codec!!
                val i = c.dequeueInputBuffer(50_000)
                if (i >= 0) {
                    val b = c.getInputBuffer(i)!!
                    b.clear()
                    b.put(pkt)
                    c.queueInputBuffer(i, 0, pkt.size, maxOf(ptsUs, 0), 0)
                }
                while (true) {
                    val o = c.dequeueOutputBuffer(info, 0)
                    if (o < 0) { if (o == MediaCodec.INFO_TRY_AGAIN_LATER) break else continue }
                    val out = c.getOutputBuffer(o)!!
                    val pcm = ByteArray(info.size)
                    out.position(info.offset)
                    out.get(pcm)
                    c.releaseOutputBuffer(o, false)
                    // (non-blocking: when too much is waiting to be played, it's skipped, so it stays live)
                    if (!muted) track!!.write(pcm, 0, pcm.size, AudioTrack.WRITE_NON_BLOCKING)
                }
            })
            demux[0]!!.run(inp)
        } catch (e: InterruptedException) {
        } finally {
            try { codec?.stop() } catch (e: Exception) { }
            try { codec?.release() } catch (e: Exception) { }
            try { track?.stop() } catch (e: Exception) { }
            track?.release()
        }
    }

    companion object {
        fun opusFormat(channels: Int): MediaFormat {
            val f = MediaFormat.createAudioFormat(MediaFormat.MIMETYPE_AUDIO_OPUS, 48000, channels)
            val head = ByteBuffer.allocate(19).order(ByteOrder.LITTLE_ENDIAN)
            head.put("OpusHead".toByteArray()).put(1).put(channels.toByte()).putShort(312).putInt(48000).putShort(0).put(0)
            head.flip()
            f.setByteBuffer("csd-0", head)
            f.setByteBuffer("csd-1", ByteBuffer.allocate(8).order(ByteOrder.LITTLE_ENDIAN).putLong(312L * 1_000_000_000 / 48000).apply { flip() })
            f.setByteBuffer("csd-2", ByteBuffer.allocate(8).order(ByteOrder.LITTLE_ENDIAN).putLong(80_000_000L).apply { flip() })
            return f
        }
    }
}

/**
 * Keeps a live channel open for sending: connects (again) whenever it can, a muxer per
 * connection. Encoders write through it; while it isn't connected, what they make is dropped.
 */
class LiveLink(private val cid: String, private val video: Boolean, private val channels: Int,
               private val say: (String) -> Unit, private val onConnect: () -> Unit = {}) {
    @Volatile private var out: OutputStream? = null
    @Volatile private var mux: TsMuxer? = null
    @Volatile private var stopped = false
    @Volatile var videoConfig: ByteArray? = null
    private val thread = Thread {
        while (!stopped) {
            if (out == null) {
                try {
                    val o = App.app.node.openLive(cid)
                    mux = TsMuxer(o, video, channels).also { it.videoConfig = videoConfig }
                    out = o
                    say("Sending.")
                    onConnect()
                } catch (e: Exception) {
                    say(e.message ?: "Can't reach it right now. Trying again…")
                }
            }
            try { Thread.sleep(3000) } catch (e: InterruptedException) { break }
        }
    }.apply { isDaemon = true; start() }

    fun video(au: ByteArray, ptsUs: Long, key: Boolean) = write { it.video(au, ptsUs, key) }
    fun opus(pkt: ByteArray, ptsUs: Long) = write { it.opus(pkt, ptsUs) }

    private fun write(f: (TsMuxer) -> Unit) {
        val m = mux ?: return
        try {
            videoConfig?.let { m.videoConfig = it }
            f(m)
        } catch (e: Exception) {  // (the other side went away: connect again)
            drop()
            say("The connection dropped. Trying again…")
        }
    }

    private fun drop() {
        mux = null
        try { out?.close() } catch (e: Exception) { }
        out = null
    }

    fun stop() {
        stopped = true
        thread.interrupt()
        drop()
    }
}

/** The camera, encoded to H.264, into a live channel; also shown on a preview surface. */
class CameraSender(private val ctx: Context, private val link: LiveLink, private val preview: Surface?,
                   private val say: (String) -> Unit) {
    private val worker = HandlerThread("camera").apply { start() }
    private val handler = Handler(worker.looper)
    private var camera: CameraDevice? = null
    private var session: CameraCaptureSession? = null
    private var codec: MediaCodec? = null
    @Volatile private var stopped = false
    var front = false
        private set

    companion object {
        const val W = 1280
        const val H = 720
    }

    fun requestKeyFrame() {
        try { codec?.setParameters(Bundle().apply { putInt(MediaCodec.PARAMETER_KEY_REQUEST_SYNC_FRAME, 0) }) } catch (e: Exception) { }
    }

    @SuppressLint("MissingPermission")
    fun start(useFront: Boolean = front) {
        front = useFront
        val cm = ctx.getSystemService(CameraManager::class.java)
        val id = cm.cameraIdList.firstOrNull {
            cm.getCameraCharacteristics(it).get(CameraCharacteristics.LENS_FACING) ==
                (if (front) CameraCharacteristics.LENS_FACING_FRONT else CameraCharacteristics.LENS_FACING_BACK)
        } ?: cm.cameraIdList.firstOrNull() ?: return say("This phone has no camera.")
        val f = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, W, H).apply {
            setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface)
            setInteger(MediaFormat.KEY_BIT_RATE, 4_000_000)
            setInteger(MediaFormat.KEY_FRAME_RATE, 30)
            setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 1)
        }
        val c = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC)
        c.configure(f, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
        val input = c.createInputSurface()
        c.start()
        codec = c
        Thread { drain(c) }.apply { isDaemon = true; start() }
        cm.openCamera(id, object : CameraDevice.StateCallback() {
            override fun onOpened(cam: CameraDevice) {
                if (stopped) { cam.close(); return }
                camera = cam
                val targets = listOfNotNull(input, preview)
                @Suppress("DEPRECATION")
                cam.createCaptureSession(targets, object : CameraCaptureSession.StateCallback() {
                    override fun onConfigured(s: CameraCaptureSession) {
                        if (stopped) return
                        session = s
                        val req = cam.createCaptureRequest(CameraDevice.TEMPLATE_RECORD).apply {
                            targets.forEach { addTarget(it) }
                            set(CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, Range(30, 30))
                        }
                        try { s.setRepeatingRequest(req.build(), null, handler) } catch (e: Exception) { say("The camera stopped: ${e.message}") }
                    }
                    override fun onConfigureFailed(s: CameraCaptureSession) = say("The camera can't send at 720p here.")
                }, handler)
            }
            override fun onDisconnected(cam: CameraDevice) { cam.close(); say("Another app took the camera.") }
            override fun onError(cam: CameraDevice, error: Int) { cam.close(); say("The camera can't be used right now ($error).") }
        }, handler)
    }

    private fun drain(c: MediaCodec) {
        val info = MediaCodec.BufferInfo()
        while (!stopped && codec === c) {
            val o = try { c.dequeueOutputBuffer(info, 100_000) } catch (e: Exception) { return }
            if (o < 0) continue
            val b = c.getOutputBuffer(o)!!
            val data = ByteArray(info.size)
            b.position(info.offset)
            b.get(data)
            c.releaseOutputBuffer(o, false)
            if (info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0) link.videoConfig = data
            else link.video(data, info.presentationTimeUs, info.flags and MediaCodec.BUFFER_FLAG_KEY_FRAME != 0)
        }
    }

    private fun close() {
        try { session?.close() } catch (e: Exception) { }
        try { camera?.close() } catch (e: Exception) { }
        val c = codec
        codec = null
        try { c?.stop() } catch (e: Exception) { }
        try { c?.release() } catch (e: Exception) { }
        session = null
        camera = null
    }

    fun switch() {
        handler.post {
            close()
            start(!front)
        }
    }

    fun stop() {
        stopped = true
        handler.post { close(); worker.quitSafely() }
    }
}

/** The microphone, encoded to Opus, into a live channel. */
class MicSender(private val link: LiveLink, private val say: (String) -> Unit) {
    @Volatile private var stopped = false
    @Volatile var muted = false

    @SuppressLint("MissingPermission")
    fun start() {
        Thread {
            val codec = try {
                MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_AUDIO_OPUS).apply {
                    configure(MediaFormat.createAudioFormat(MediaFormat.MIMETYPE_AUDIO_OPUS, 48000, 1).apply {
                        setInteger(MediaFormat.KEY_BIT_RATE, 64000)
                    }, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
                    start()
                }
            } catch (e: Exception) {
                say("This phone can't send sound (it has no Opus encoder).")
                return@Thread
            }
            val min = AudioRecord.getMinBufferSize(48000, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
            val rec = try {
                AudioRecord(MediaRecorder.AudioSource.VOICE_COMMUNICATION, 48000, AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT, maxOf(min, 48000 * 2 / 5))
            } catch (e: Exception) {
                say("The microphone can't be used right now.")
                codec.release()
                return@Thread
            }
            rec.startRecording()
            val frame = ByteArray(960 * 2)  // (20 ms)
            var samples = 0L
            val info = MediaCodec.BufferInfo()
            try {
                while (!stopped) {
                    var got = 0
                    while (got < frame.size && !stopped) {
                        val n = rec.read(frame, got, frame.size - got)
                        if (n <= 0) break
                        got += n
                    }
                    if (got < frame.size) break
                    if (muted) frame.fill(0)
                    val i = codec.dequeueInputBuffer(20_000)
                    if (i >= 0) {
                        val b = codec.getInputBuffer(i)!!
                        b.clear()
                        b.put(frame)
                        codec.queueInputBuffer(i, 0, frame.size, samples * 1_000_000 / 48000, 0)
                        samples += 960
                    }
                    while (true) {
                        val o = codec.dequeueOutputBuffer(info, 0)
                        if (o < 0) { if (o == MediaCodec.INFO_TRY_AGAIN_LATER) break else continue }
                        val out = codec.getOutputBuffer(o)!!
                        val data = ByteArray(info.size)
                        out.position(info.offset)
                        out.get(data)
                        codec.releaseOutputBuffer(o, false)
                        if (info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG == 0 && data.isNotEmpty())
                            link.opus(data, info.presentationTimeUs)
                    }
                }
            } finally {
                try { rec.stop() } catch (e: Exception) { }
                rec.release()
                try { codec.stop() } catch (e: Exception) { }
                codec.release()
            }
        }.apply { isDaemon = true; start() }
    }

    fun stop() { stopped = true }
}
