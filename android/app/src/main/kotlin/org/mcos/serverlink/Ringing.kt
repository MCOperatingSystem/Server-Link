// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Person
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaPlayer
import android.media.MediaRecorder
import android.media.RingtoneManager
import android.media.ToneGenerator
import android.media.audiofx.AcousticEchoCanceler
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.os.VibrationEffect
import android.os.Vibrator
import org.mcos.serverlink.core.Calls
import java.io.File

/**
 * Rings the phone for a call in Server Link, also in Do Not Disturb and when the phone is on silent: the
 * phone's own ringtone is played as an alarm (those get through), loud enough to hear. In "total
 * silence" even alarms are off: with the person's permission that's lifted while it rings, on Android 14
 * and older (newer ones don't let an app end it). Everything is put back afterwards.
 */
class Ringer(private val context: Context) {
    private val audio = context.getSystemService(AudioManager::class.java)
    private val nm = context.getSystemService(NotificationManager::class.java)
    private val put = File(context.filesDir, "ringing")  // (what to put back, should Android stop the app while it rings)
    private var player: MediaPlayer? = null
    private var vibrator: Vibrator? = null
    private var awake: PowerManager.WakeLock? = null

    @Synchronized
    fun start() {
        if (player != null || awake != null) return
        awake = context.getSystemService(PowerManager::class.java)
            .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "serverlink:ringing").apply { acquire(Calls.RING_MS + 10_000) }
        val volume = audio.getStreamVolume(AudioManager.STREAM_ALARM)
        val filter = nm.currentInterruptionFilter
        try { put.writeText("$volume $filter") } catch (e: Exception) { }
        if (nm.isNotificationPolicyAccessGranted && Build.VERSION.SDK_INT < 35 && !alarmsHeard(filter)) try {
            nm.setInterruptionFilter(NotificationManager.INTERRUPTION_FILTER_ALL)  // ("alarms only" would keep the call screen away)
        } catch (e: Exception) { }
        val loud = (audio.getStreamMaxVolume(AudioManager.STREAM_ALARM) * 0.7).toInt().coerceAtLeast(1)
        if (volume < loud) try { audio.setStreamVolume(AudioManager.STREAM_ALARM, loud, 0) } catch (e: Exception) { }
        val alarm = AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ALARM)
            .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION).build()
        for (kind in listOf(RingtoneManager.TYPE_RINGTONE, RingtoneManager.TYPE_ALARM, RingtoneManager.TYPE_NOTIFICATION)) {
            val uri = RingtoneManager.getActualDefaultRingtoneUri(context, kind) ?: RingtoneManager.getDefaultUri(kind) ?: continue
            val p = MediaPlayer()
            try {
                p.setAudioAttributes(alarm)
                p.setDataSource(context, uri)
                p.isLooping = true
                p.prepare()
                p.start()
                player = p
                break
            } catch (e: Exception) {
                p.release()
            }
        }
        @Suppress("DEPRECATION")
        vibrator = (context.getSystemService(Context.VIBRATOR_SERVICE) as Vibrator).also {
            try { it.vibrate(VibrationEffect.createWaveform(longArrayOf(0, 900, 700), 0), alarm) } catch (e: Exception) { }
        }
    }

    /** Does an alarm sound with Do Not Disturb set like this? */
    private fun alarmsHeard(filter: Int): Boolean = when (filter) {
        NotificationManager.INTERRUPTION_FILTER_NONE -> false
        NotificationManager.INTERRUPTION_FILTER_PRIORITY ->
            nm.notificationPolicy.priorityCategories and NotificationManager.Policy.PRIORITY_CATEGORY_ALARMS != 0
        else -> true
    }

    @Synchronized
    fun stop() {
        player?.let { try { it.stop() } catch (e: Exception) { }; it.release() }
        player = null
        vibrator?.cancel()
        vibrator = null
        putBack()
        awake?.let { if (it.isHeld) it.release() }
        awake = null
    }

    /** The volume and Do Not Disturb as they were before it rang. */
    fun putBack() {
        val (volume, filter) = try { put.readText().split(" ").map { it.toInt() } } catch (e: Exception) { return }
        put.delete()
        try { audio.setStreamVolume(AudioManager.STREAM_ALARM, volume, 0) } catch (e: Exception) { }
        if (Build.VERSION.SDK_INT < 35 && nm.isNotificationPolicyAccessGranted && nm.currentInterruptionFilter != filter)
            try { nm.setInterruptionFilter(filter) } catch (e: Exception) { }
    }
}

/** What the app does when a call rings, is talked on, or ends. */
object CallCenter {
    const val CHANNEL = "calls"
    const val ONGOING = "call-ongoing"
    const val RINGING_ID = 7001
    const val ONGOING_ID = 7002
    private val app get() = App.app
    private val nm get() = app.getSystemService(NotificationManager::class.java)
    private val ringer by lazy { Ringer(app) }
    private var tone: ToneGenerator? = null
    /** The call the screen shows (also for a moment after it ended). */
    @Volatile var call: Calls.Call? = null
        private set

    /** (when the app starts) What a call that Android cut short left changed. */
    fun tidy() = ringer.putBack()

    fun setUp() {
        // (Android only lets the channel through Do Not Disturb when the person allowed it: made again then)
        val n = if (nm.isNotificationPolicyAccessGranted) "$CHANNEL-dnd" else CHANNEL
        nm.createNotificationChannel(NotificationChannel(n, "Calls", NotificationManager.IMPORTANCE_HIGH).apply {
            setSound(null, null)  // (Ringer rings, louder than a notification may)
            enableVibration(false)
            setBypassDnd(true)
            lockscreenVisibility = Notification.VISIBILITY_PUBLIC
        })
        if (n != CHANNEL) nm.deleteNotificationChannel(CHANNEL)
        nm.createNotificationChannel(NotificationChannel(ONGOING, "During a call", NotificationManager.IMPORTANCE_LOW))
    }

    private fun channel() = if (nm.getNotificationChannel("$CHANNEL-dnd") != null) "$CHANNEL-dnd" else CHANNEL

    /** (on the app's main thread, after every change of a call) */
    fun changed(c: Calls.Call) {
        if (c.state == Calls.State.ENDED && c !== call) return
        call = c
        val ringsHere = !c.out && c.state == Calls.State.RINGING
        if (ringsHere) {
            ringer.start()
            notifyRinging(c)
            if (app.visible > 0) app.startActivity(screen().addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        } else {
            ringer.stop()
            nm.cancel(RINGING_ID)
        }
        if (c.out && c.state == Calls.State.RINGING) {
            if (tone == null) tone = try {
                ToneGenerator(AudioManager.STREAM_VOICE_CALL, 70).apply { startTone(ToneGenerator.TONE_SUP_RINGTONE) }
            } catch (e: Exception) { null }
        } else {
            tone?.release()
            tone = null
        }
        if (c.state == Calls.State.ENDED) {
            CallService.running?.finish()
            if (!c.out && c.reason == "You missed this call.") missed(c)
        }
        app.changed()
    }

    fun screen(): Intent = Intent(app, CallActivity::class.java)

    private fun screenLater(answer: Boolean): PendingIntent = PendingIntent.getActivity(app, if (answer) 72 else 71,
        screen().putExtra("answer", answer).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)

    private fun hangUpLater(): PendingIntent = PendingIntent.getBroadcast(app, 73, Intent(app, HangUp::class.java), PendingIntent.FLAG_IMMUTABLE)

    private fun notifyRinging(c: Calls.Call) {
        val b = Notification.Builder(app, channel()).setSmallIcon(android.R.drawable.sym_call_incoming)
            .setContentTitle(c.name).setContentText("is calling you in Server Link")
            .setCategory(Notification.CATEGORY_CALL).setVisibility(Notification.VISIBILITY_PUBLIC).setOngoing(true)
            .setContentIntent(screenLater(false)).setFullScreenIntent(screenLater(false), true)
        val who = Person.Builder().setName(c.name).setImportant(true).build()
        if (Build.VERSION.SDK_INT >= 31) b.setStyle(Notification.CallStyle.forIncomingCall(who, hangUpLater(), screenLater(true)))
        else {
            b.addAction(Notification.Action.Builder(null, "Decline", hangUpLater()).build())
            b.addAction(Notification.Action.Builder(null, "Answer", screenLater(true)).build())
        }
        try { nm.notify(RINGING_ID, b.build()) } catch (e: Exception) { }
    }

    fun ongoing(name: String): Notification {
        val b = Notification.Builder(app, ONGOING).setSmallIcon(android.R.drawable.sym_action_call)
            .setContentTitle(name).setContentText("Call in Server Link").setCategory(Notification.CATEGORY_CALL).setOngoing(true)
            .setContentIntent(screenLater(false))
        if (Build.VERSION.SDK_INT >= 31) b.setStyle(Notification.CallStyle.forOngoingCall(Person.Builder().setName(name).setImportant(true).build(), hangUpLater()))
        else b.addAction(Notification.Action.Builder(null, "Hang up", hangUpLater()).build())
        return b.build()
    }

    private fun missed(c: Calls.Call) {
        val back = Intent(app, MainActivity::class.java).putExtra("device", c.device)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        try {
            nm.notify(c.id.hashCode(), Notification.Builder(app, App.CH_MESSAGES).setSmallIcon(android.R.drawable.sym_call_missed)
                .setContentTitle("Missed call").setContentText("${c.name} called.").setAutoCancel(true)
                .setContentIntent(PendingIntent.getActivity(app, c.device.hashCode(), back, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)).build())
        } catch (e: Exception) { }
    }
}

/** "Decline" and "Hang up" on a call's notification. */
class HangUp : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        CallCenter.call?.let { Thread { it.hangup() }.start() }
    }
}

/** Keeps the microphone on while a call is talked on and another app is on the screen. */
class CallService : Service() {
    companion object {
        @Volatile var running: CallService? = null
        fun start(context: Context) {
            if (context.checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) return
            try { context.startForegroundService(Intent(context, CallService::class.java)) } catch (e: Exception) { }
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        running = this
        val c = CallCenter.call
        val n = CallCenter.ongoing(c?.name ?: "Call")
        try {
            if (Build.VERSION.SDK_INT >= 30) startForeground(CallCenter.ONGOING_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
            else startForeground(CallCenter.ONGOING_ID, n)
        } catch (e: Exception) {
            stopSelf()
        }
        if (c == null || c.state == Calls.State.ENDED) finish()
        return START_NOT_STICKY
    }

    fun finish() {
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        if (running === this) running = null
        super.onDestroy()
    }
}

/** The phone's microphone and earpiece (or speaker) during a call. */
class PhoneVoice(context: Context, private val mic: (ByteArray) -> Unit) : Calls.Voice {
    companion object {
        /** On the loudspeaker instead of at the ear? */
        @Volatile var loud = false
            private set

        fun setLoud(context: Context, on: Boolean) {
            loud = on
            val am = context.getSystemService(AudioManager::class.java)
            if (Build.VERSION.SDK_INT >= 31) {
                val want = android.media.AudioDeviceInfo.TYPE_BUILTIN_SPEAKER
                val d = am.availableCommunicationDevices.firstOrNull { it.type == want }
                if (on && d != null) am.setCommunicationDevice(d) else am.clearCommunicationDevice()
            } else {
                @Suppress("DEPRECATION")
                am.isSpeakerphoneOn = on
            }
        }
    }

    private val context = context.applicationContext
    private val audio = context.getSystemService(AudioManager::class.java)
    @Volatile private var on = true
    private val track: AudioTrack
    private val near: PowerManager.WakeLock? = context.getSystemService(PowerManager::class.java).let {
        if (it.isWakeLockLevelSupported(PowerManager.PROXIMITY_SCREEN_OFF_WAKE_LOCK))
            it.newWakeLock(PowerManager.PROXIMITY_SCREEN_OFF_WAKE_LOCK, "serverlink:call").apply { acquire(4 * 3600_000L) } else null
    }

    init {
        audio.mode = AudioManager.MODE_IN_COMMUNICATION
        setLoud(context, false)
        val least = AudioTrack.getMinBufferSize(48000, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT)
        track = AudioTrack.Builder()
            .setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
            .setAudioFormat(AudioFormat.Builder().setSampleRate(48000).setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build())
            .setBufferSizeInBytes(maxOf(least, Calls.PIECE * 8)).setPerformanceMode(AudioTrack.PERFORMANCE_MODE_LOW_LATENCY).build()
        track.play()
        if (context.checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED)
            Thread({ listen() }, "server-link-mic").start()
    }

    @SuppressLint("MissingPermission")
    private fun listen() {
        android.os.Process.setThreadPriority(android.os.Process.THREAD_PRIORITY_URGENT_AUDIO)
        val least = AudioRecord.getMinBufferSize(48000, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        val rec = AudioRecord(MediaRecorder.AudioSource.VOICE_COMMUNICATION, 48000, AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT, maxOf(least, Calls.PIECE * 4))
        val echo = if (AcousticEchoCanceler.isAvailable()) try { AcousticEchoCanceler.create(rec.audioSessionId)?.apply { enabled = true } }
            catch (e: Exception) { null } else null
        try {
            rec.startRecording()
            val b = ByteArray(Calls.PIECE)
            while (on) {
                var n = 0
                while (n < b.size && on) {
                    val r = rec.read(b, n, b.size - n)
                    if (r <= 0) return
                    n += r
                }
                mic(b.copyOf())
            }
        } catch (e: Exception) {
        } finally {
            echo?.release()
            rec.release()
        }
    }

    override fun play(pcm: ByteArray) {
        // (what doesn't fit is left out, so the call never falls behind)
        if (on) try { track.write(pcm, 0, pcm.size, AudioTrack.WRITE_NON_BLOCKING) } catch (e: Exception) { }
    }

    override fun close() {
        on = false
        try { track.pause(); track.release() } catch (e: Exception) { }
        near?.let { if (it.isHeld) it.release() }
        setLoud(context, false)
        audio.mode = AudioManager.MODE_NORMAL
    }
}
