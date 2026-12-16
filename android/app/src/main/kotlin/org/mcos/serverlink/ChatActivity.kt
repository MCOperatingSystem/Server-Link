// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.provider.OpenableColumns
import android.text.InputType
import android.view.Gravity
import android.view.Menu
import android.view.MenuItem
import android.view.View
import android.view.ViewGroup
import android.widget.BaseAdapter
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ListView
import android.widget.TextView
import android.widget.Toast
import org.mcos.serverlink.core.asStr
import java.io.File
import java.text.DateFormat
import java.util.Date

/** One chat: a Messenger contact (its text and files channels) or one channel. */
class ChatActivity : Activity() {
    private val app get() = App.app
    private var device: String? = null
    private var channel: String? = null
    private var shown: List<Map<String, Any?>> = emptyList()
    private lateinit var list: ListView
    private lateinit var input: EditText
    private lateinit var note: TextView
    private val refresh: () -> Unit = { fill() }

    private fun textChannel(): String? = channel?.takeIf { app.node.myChannels()[it]?.get("type") == "text" }
        ?: device?.let { app.node.contacts()[it]?.get("text") as? String }

    private fun filesChannel(): String? = channel?.takeIf { app.node.myChannels()[it]?.get("type") == "files" }
        ?: device?.let { app.node.contacts()[it]?.get("files") as? String }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        intent.getStringExtra("slot")?.let { if (it != App.app.current) App.app.switchTo(it) }
        device = intent.getStringExtra("device")
        channel = intent.getStringExtra("channel")
        val col = column()
        note = text("", muted = true)
        list = ListView(this).apply {
            divider = null
            transcriptMode = ListView.TRANSCRIPT_MODE_ALWAYS_SCROLL
            isStackFromBottom = true
            setOnItemClickListener { _, _, pos, _ -> open(shown.getOrNull(pos)) }
        }
        col.add(note)
        col.add(list, 1f)
        val bar = row()
        input = EditText(this).apply {
            hint = "Message"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_CAP_SENTENCES or InputType.TYPE_TEXT_FLAG_MULTI_LINE
            maxLines = 5
        }
        bar.add(button("📎") { pickFiles() })
        bar.add(input, 1f)
        bar.add(button("Send") { send() })
        col.add(bar)
        setContentView(col)
    }

    override fun onResume() {
        super.onResume()
        app.openChat = device ?: app.otherOf(channel)
        app.listen(refresh)
        fill()
    }

    override fun onPause() {
        app.openChat = null
        app.unlisten(refresh)
        super.onPause()
    }

    private fun fill() {
        val node = app.node
        if (node.network() == null) { finish(); return }
        val ids = setOfNotNull(textChannel(), filesChannel(), channel)
        title = if (device != null) app.contactName(device) else
            node.myChannels()[channel]?.let { (it["name"] as? String)?.ifEmpty { null } ?: it["type"].asStr() } ?: "Gone"
        shown = node.messages().filter { it["channel"] in ids }
        note.text = when {
            ids.isEmpty() -> "This chat isn't there any more (the admin changed the network)."
            textChannel() == null && filesChannel() != null -> "Files only: tap 📎 to send some."
            textChannel() != null && filesChannel() == null && device == null -> "Text only."
            else -> ""
        }
        note.visibility = if (note.text.isEmpty()) View.GONE else View.VISIBLE
        input.isEnabled = textChannel() != null && node.myChannels()[textChannel()]?.get("send") == true
        input.hint = when {
            input.isEnabled -> "Message"
            textChannel() == null -> "No text channel here"
            else -> "This chat only comes in (the admin made it one way)"
        }
        list.adapter = Bubbles(shown)
    }

    private inner class Bubbles(val items: List<Map<String, Any?>>) : BaseAdapter() {
        override fun getCount() = items.size
        override fun getItem(p: Int) = items[p]
        override fun getItemId(p: Int) = p.toLong()
        override fun getView(p: Int, convert: View?, parent: ViewGroup): View {
            val m = items[p]
            val sent = m["sent"] == true
            val file = m["file"] as? String
            val time = (m["time"] as? Number)?.toDouble()?.let { DateFormat.getTimeInstance(DateFormat.SHORT).format(Date((it * 1000).toLong())) } ?: ""
            val body = if (file != null || (sent && filesChannel() == m["channel"])) "📄 ${m["text"].asStr()}" else m["text"].asStr()
            val who = if (device == null && !sent) app.node.nameOf(m["from"].asStr()) + ": " else ""
            val status = if (m["waiting"] == true) " · 🕓 waiting" else if (m["failed"] == true) " · not sent" else ""
            val bubble = text("$who$body\n$time$status", 16f).apply {
                setPadding(dp(12), dp(8), dp(12), dp(8))
                setBackgroundColor(if (sent) 0x332F7FD6 else 0x22888888)
                setTextIsSelectable(false)
            }
            return LinearLayout(this@ChatActivity).apply {
                gravity = if (sent) Gravity.END else Gravity.START
                setPadding(dp(4), dp(3), dp(4), dp(3))
                addView(bubble, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                    if (sent) leftMargin = dp(48) else rightMargin = dp(48)
                })
            }
        }
    }

    private fun open(m: Map<String, Any?>?) {
        val path = m?.get("file") as? String ?: return
        val uri = app.uriOf(path) ?: return Toast.makeText(this, "It's in Downloads/Server Link.", Toast.LENGTH_LONG).show()
        try {
            startActivity(Intent(Intent.ACTION_VIEW).setDataAndType(uri, contentResolver.getType(uri) ?: "*/*")
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION))
        } catch (e: Exception) {
            Toast.makeText(this, "No app here opens ${File(path).name}. It's in Downloads/Server Link.", Toast.LENGTH_LONG).show()
        }
    }

    private fun send() {
        val cid = textChannel() ?: return
        val t = input.text.toString()
        if (t.isBlank()) return
        input.setText("")
        var how = "sent"
        app.background({ how = app.node.sendText(cid, t) }) { error ->
            if (error != null) {
                input.setText(t)
                Toast.makeText(this, error, Toast.LENGTH_LONG).show()
            } else if (how == "waiting") {
                Toast.makeText(this, "They can't be reached right now: it goes as soon as they can.", Toast.LENGTH_LONG).show()
            }
            fill()
        }
    }

    private fun pickFiles() {
        if (filesChannel() == null) {
            Toast.makeText(this, "There's no files channel here.", Toast.LENGTH_LONG).show()
            return
        }
        startActivityForResult(Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*")
            .putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true), 7)
    }

    @Deprecated("the old way works everywhere")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != 7 || resultCode != RESULT_OK || data == null) return
        val uris = mutableListOf<Uri>()
        data.clipData?.let { c -> for (i in 0 until c.itemCount) uris.add(c.getItemAt(i).uri) }
        data.data?.let { if (it !in uris) uris.add(it) }
        val cid = filesChannel() ?: return
        val files = uris.map { uri ->
            var name = "file"
            var size = -1L
            contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE), null, null, null)?.use { c ->
                if (c.moveToFirst()) {
                    name = c.getString(0) ?: "file"
                    if (!c.isNull(1)) size = c.getLong(1)
                }
            }
            Triple(name, size, uri)
        }
        Toast.makeText(this, "Sending ${files.size} file${if (files.size == 1) "" else "s"}…", Toast.LENGTH_SHORT).show()
        app.background({
            val ready = files.map { (name, size, uri) ->
                val n = if (size >= 0) size else contentResolver.openInputStream(uri)!!.use { s -> s.skip(Long.MAX_VALUE) }
                Triple(name, n) { contentResolver.openInputStream(uri)!! }
            }
            app.node.sendFiles(cid, ready)
        }) { error ->
            Toast.makeText(this, error ?: "Sent.", Toast.LENGTH_LONG).show()
        }
    }

    override fun onCreateOptionsMenu(menu: Menu): Boolean {
        if (device != null) menu.add(0, 1, 0, "Rename this contact")
        return true
    }

    override fun onOptionsItemSelected(item: MenuItem): Boolean {
        if (item.itemId == 1 && device != null) {
            val e = EditText(this).apply { setText(app.contactName(device)) }
            AlertDialog.Builder(this).setTitle("Rename (only on this phone)").setView(e)
                .setPositiveButton("OK") { _, _ -> app.node.rename(device!!, e.text.toString()); fill() }
                .setNegativeButton("Cancel", null).show()
        }
        return true
    }
}
