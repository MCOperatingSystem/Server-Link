// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Call
import androidx.compose.material.icons.rounded.CallEnd
import androidx.compose.material.icons.rounded.MicOff
import androidx.compose.material.icons.rounded.VolumeUp
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay
import org.mcos.serverlink.core.Calls

/** The call: shown over the lock screen when it rings, and while talking. */
class CallActivity : ComponentActivity() {
    companion object {
        /** Calls DEVICE (this screen asks for the microphone first, if needed). */
        fun call(context: Context, device: String) =
            context.startActivity(CallCenter.screen().putExtra("call", device).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }

    private var after: (() -> Unit)? = null
    private val problem = mutableStateOf<String?>(null)

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge(SystemBarStyle.dark(android.graphics.Color.TRANSPARENT), SystemBarStyle.dark(android.graphics.Color.TRANSPARENT))
        super.onCreate(savedInstanceState)
        setShowWhenLocked(true)
        setTurnScreenOn(true)
        window.addFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        if (savedInstanceState == null) take(intent)
        setContent {
            ServerLinkTheme(dark = true) {
                CallScreen(problem.value, answer = { answer() }, close = { if (after == null) finish() })
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        take(intent)
    }

    private fun take(intent: Intent) {
        val device = intent.getStringExtra("call")
        if (device != null) {
            intent.removeExtra("call")
            problem.value = null
            withMicrophone {
                try {
                    App.app.node.calls.start(device)
                    CallService.start(this)
                } catch (e: Exception) {
                    problem.value = e.message
                    Toast.makeText(this, e.message, Toast.LENGTH_LONG).show()
                    if (CallCenter.call?.state.let { it == null || it == Calls.State.ENDED }) finish()
                }
            }
        } else if (intent.getBooleanExtra("answer", false)) {
            intent.removeExtra("answer")
            answer()
        }
    }

    private fun answer() = withMicrophone {
        val c = CallCenter.call
        if (c != null && c.state == Calls.State.RINGING && !c.out) {
            CallService.start(this)
            Thread { c.answer() }.start()
        }
    }

    private fun withMicrophone(go: () -> Unit) {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) return go()
        after = go
        requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), 5)
    }

    @Deprecated("Deprecated in Java")
    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<String>, grantResults: IntArray) {
        @Suppress("DEPRECATION")
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != 5) return
        if (grantResults.firstOrNull() != PackageManager.PERMISSION_GRANTED)
            Toast.makeText(this, "Without the microphone the other side can't hear you.", Toast.LENGTH_LONG).show()
        after?.also { after = null }?.invoke()
    }
}

/** How the call screen looks at a call (its own class, so that a picture of it needs no real call). */
data class CallLook(val name: String, val text: String, val incoming: Boolean, val active: Boolean, val ended: Boolean, val muted: Boolean)

@Composable
fun CallScreen(problem: String?, answer: () -> Unit, close: () -> Unit) {
    App.app.version.intValue  // (looked at again on every change of the call; it has to be in here: handed the same call, Compose wouldn't draw this again)
    val c = CallCenter.call
    var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
    LaunchedEffect(Unit) { while (true) { delay(500); now = System.currentTimeMillis() } }
    val ended = c == null || c.state == Calls.State.ENDED
    LaunchedEffect(ended, c) { if (ended) { delay(if (c == null) 4000 else 2500); close() } }
    var muted by remember(c) { mutableStateOf(c?.muted == true) }
    val secs = if (c != null && c.since > 0) ((now - c.since) / 1000).coerceAtLeast(0) else 0
    CallView(CallLook(c?.name ?: "Call", problem ?: when (c?.state) {
        null -> ""
        Calls.State.CALLING -> "Calling…"
        Calls.State.RINGING -> if (c.out) "Ringing there…" else "is calling you"
        Calls.State.ACTIVE -> "%d:%02d".format(secs / 60, secs % 60)
        Calls.State.ENDED -> c.reason.ifEmpty { "The call ended." }
    }, incoming = c != null && !c.out && c.state == Calls.State.RINGING, active = c?.state == Calls.State.ACTIVE, ended = ended, muted = muted),
        answer = answer, hangup = { if (ended) close() else Thread { c?.hangup() }.start() },
        mute = { muted = it; c?.muted = it })
}

@Composable
fun CallView(look: CallLook, answer: () -> Unit, hangup: () -> Unit, mute: (Boolean) -> Unit) {
    val m = MaterialTheme.colorScheme
    var loud by remember(look.active) { mutableStateOf(false) }
    Column(Modifier.fillMaxSize().background(m.surface).systemBarsPadding().padding(28.dp), horizontalAlignment = Alignment.CenterHorizontally) {
        Spacer(Modifier.height(70.dp))
        Avatar(look.name, 128)
        Spacer(Modifier.height(26.dp))
        Text(look.name, style = MaterialTheme.typography.headlineLarge, color = m.onSurface, textAlign = TextAlign.Center)
        Spacer(Modifier.height(8.dp))
        Text(look.text, style = MaterialTheme.typography.titleMedium, color = m.onSurfaceVariant, textAlign = TextAlign.Center)
        Spacer(Modifier.weight(1f))
        if (look.active) Row(Modifier.fillMaxWidth().padding(bottom = 36.dp), horizontalArrangement = Arrangement.SpaceEvenly) {
            RoundButton(Icons.Rounded.MicOff, if (look.muted) "Muted" else "Mute", if (look.muted) m.onSurface else m.surfaceContainerHighest,
                if (look.muted) m.surface else m.onSurface) { mute(!look.muted) }
            RoundButton(Icons.Rounded.VolumeUp, "Speaker", if (loud) m.onSurface else m.surfaceContainerHighest,
                if (loud) m.surface else m.onSurface) { loud = !loud; PhoneVoice.setLoud(App.app, loud) }
        }
        if (!look.ended) Row(Modifier.fillMaxWidth().padding(bottom = 24.dp), horizontalArrangement = Arrangement.SpaceEvenly) {
            RoundButton(Icons.Rounded.CallEnd, if (look.incoming) "Decline" else "Hang up", Color(0xFFD64541), Color.White, onClick = hangup)
            if (look.incoming) RoundButton(Icons.Rounded.Call, "Answer", Color(0xFF2EA45F), Color.White, onClick = answer)
        }
    }
}

@Composable
private fun RoundButton(icon: ImageVector, text: String, back: Color, front: Color, onClick: () -> Unit) {
    Column(Modifier.clip(RoundedCornerShape(24.dp)).clickable(onClick = onClick).padding(10.dp), horizontalAlignment = Alignment.CenterHorizontally) {
        Box(Modifier.size(74.dp).clip(CircleShape).background(back), contentAlignment = Alignment.Center) {
            Icon(icon, contentDescription = null, tint = front, modifier = Modifier.size(34.dp))
        }
        Text(text, style = MaterialTheme.typography.labelLarge, color = MaterialTheme.colorScheme.onSurface, modifier = Modifier.padding(top = 8.dp))
    }
}
