// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.Manifest
import android.app.Activity
import android.content.pm.ActivityInfo
import android.content.pm.PackageManager
import android.graphics.Color
import android.os.Bundle
import android.view.Gravity
import android.view.SurfaceHolder
import android.view.SurfaceView
import android.view.ViewGroup
import android.view.WindowManager
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import org.mcos.serverlink.core.asBool
import org.mcos.serverlink.core.asStr

/**
 * One live channel (video or sound): what arrives is shown or played, and what this phone
 * sends (the camera or the microphone) goes out, only while this screen is open.
 */
class LiveActivity : Activity() {
    private val app get() = App.app
    private lateinit var cid: String
    private var video = false
    private var receive = false
    private var send = false
    private lateinit var status: TextView
    private lateinit var frame: FrameLayout
    private var shown: SurfaceView? = null
    private var preview: SurfaceView? = null
    private var videoPlayer: VideoPlayer? = null
    private var audioPlayer: AudioPlayer? = null
    private var link: LiveLink? = null
    private var camera: CameraSender? = null
    private var mic: MicSender? = null
    private var picW = 16
    private var picH = 9
    private var running = false
    private var front = false
    private var micMuted = false
    private var soundOff = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        cid = intent.getStringExtra("channel") ?: return finish()
        val ch = app.node.myChannels()[cid] ?: return finish()
        video = ch["type"] == "video"
        receive = ch["receive"].asBool()
        send = ch["send"].asBool()
        if (video && send) requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE  // (so the picture is the right way up)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        val other = app.node.nameOf(ch["other"].asStr())
        title = ((ch["name"] as? String)?.ifEmpty { null } ?: if (video) "Live video" else "Live sound") + " · " + other

        frame = FrameLayout(this).apply { setBackgroundColor(Color.BLACK) }
        if (video && receive) {
            shown = SurfaceView(this)
            frame.addView(shown, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT, Gravity.CENTER))
            frame.addOnLayoutChangeListener { _, _, _, _, _, _, _, _, _ -> fit() }
        }
        if (video && send) {
            preview = SurfaceView(this).apply {
                holder.setFixedSize(CameraSender.W, CameraSender.H)
                setZOrderMediaOverlay(true)
            }
            val lp = if (receive) FrameLayout.LayoutParams(dp(213), dp(120), Gravity.TOP or Gravity.END).apply { setMargins(dp(8), dp(8), dp(8), dp(8)) }
            else FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT, Gravity.CENTER)
            frame.addView(preview, lp)
        }
        status = TextView(this).apply {
            setTextColor(Color.WHITE)
            setShadowLayer(4f, 0f, 0f, Color.BLACK)
            textSize = 15f
            setPadding(dp(12), dp(8), dp(12), dp(8))
        }
        val bar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER
            setBackgroundColor(0x66000000)
        }
        if (video && send) bar.addView(button("Switch camera") { front = !front; camera?.switch() })
        if (!video && send) bar.addView(button("Mute") { }.also { b ->
            b.setOnClickListener { micMuted = !micMuted; mic?.muted = micMuted; b.text = if (micMuted) "Unmute" else "Mute" }
        })
        if (!video && receive) bar.addView(button("Sound off") { }.also { b ->
            b.setOnClickListener { soundOff = !soundOff; audioPlayer?.muted = soundOff; b.text = if (soundOff) "Sound on" else "Sound off" }
        })
        if (!video) {
            frame.addView(text(when {
                send && receive -> "Talking with $other.\nYour microphone goes to them while this screen is open."
                send -> "Your microphone goes to $other while this screen is open."
                else -> "Playing what $other sends while this screen is open."
            }, 20f).apply { setTextColor(Color.WHITE); gravity = Gravity.CENTER },
                FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.CENTER))
        }
        val bottom = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            addView(status)
            if (bar.childCount > 0) addView(bar)
        }
        frame.addView(bottom, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM))
        setContentView(frame)

        shown?.holder?.addCallback(object : SurfaceHolder.Callback {
            override fun surfaceCreated(h: SurfaceHolder) { if (running) startReceiving() }
            override fun surfaceChanged(h: SurfaceHolder, f: Int, w: Int, hh: Int) {}
            override fun surfaceDestroyed(h: SurfaceHolder) { stopReceiving() }
        })
        preview?.holder?.addCallback(object : SurfaceHolder.Callback {
            override fun surfaceCreated(h: SurfaceHolder) { if (running) startCamera() }
            override fun surfaceChanged(h: SurfaceHolder, f: Int, w: Int, hh: Int) {}
            override fun surfaceDestroyed(h: SurfaceHolder) { camera?.stop(); camera = null }
        })
    }

    override fun onResume() {
        super.onResume()
        val need = mutableListOf<String>()
        if (video && send && checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) need.add(Manifest.permission.CAMERA)
        if (!video && send && checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) need.add(Manifest.permission.RECORD_AUDIO)
        if (need.isNotEmpty()) {
            requestPermissions(need.toTypedArray(), 3)
            return
        }
        begin()
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, results: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, results)
        if (results.isNotEmpty() && results.all { it == PackageManager.PERMISSION_GRANTED }) begin()
        else say(if (video) "Server Link may not use the camera. Allow it in the phone's settings to send video." else
            "Server Link may not use the microphone. Allow it in the phone's settings to send sound.")
    }

    override fun onPause() {
        running = false
        app.node.liveSink(cid, null)
        stopReceiving()
        camera?.stop(); camera = null
        mic?.stop(); mic = null
        link?.stop(); link = null
        super.onPause()
    }

    private fun begin() {
        if (running) return
        running = true
        say(if (receive) "Waiting for it to arrive…" else "Connecting…")
        if (receive && (!video || shown?.holder?.surface?.isValid == true)) startReceiving()
        if (send) {
            link = LiveLink(cid, video, if (video) 0 else 1, ::say) { camera?.requestKeyFrame() }
            if (video) { if (preview?.holder?.surface?.isValid == true) startCamera() }
            else mic = MicSender(link!!, ::say).also { it.muted = micMuted; it.start() }
        }
    }

    private fun startReceiving() {
        app.node.liveSink(cid) { inp ->
            say("Live.")
            if (video) {
                val surface = shown?.holder?.surface
                if (surface == null || !surface.isValid) return@liveSink
                val p = VideoPlayer(surface) { w, h -> runOnUiThread { picW = w; picH = h; fit() } }
                videoPlayer = p
                p.run(inp)
            } else {
                val p = AudioPlayer().also { it.muted = soundOff }
                audioPlayer = p
                p.run(inp)
            }
            if (running) say("It stopped. Waiting for it again…")
        }
    }

    private fun stopReceiving() {
        videoPlayer?.stop(); videoPlayer = null
        audioPlayer?.stop(); audioPlayer = null
    }

    private fun startCamera() {
        val l = link ?: return
        if (camera != null) return
        try {
            camera = CameraSender(this, l, preview?.holder?.surface, ::say).also { it.start(front) }
        } catch (e: Exception) {
            say("The camera can't be used: ${e.message}")
        }
    }

    /** The picture that arrives, as big as fits without stretching. */
    private fun fit() {
        val v = shown ?: return
        val w = frame.width
        val h = frame.height
        if (w == 0 || h == 0) return
        val scale = minOf(w.toFloat() / picW, h.toFloat() / picH)
        val lp = v.layoutParams as FrameLayout.LayoutParams
        val nw = (picW * scale).toInt()
        val nh = (picH * scale).toInt()
        if (lp.width != nw || lp.height != nh) {
            lp.width = nw
            lp.height = nh
            lp.gravity = Gravity.CENTER
            v.layoutParams = lp
        }
    }

    private fun say(text: String) = runOnUiThread { if (::status.isInitialized) status.text = text }
}
