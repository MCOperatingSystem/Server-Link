// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.app.Activity
import android.app.AlertDialog
import android.os.Bundle
import android.text.InputType
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Spinner
import android.widget.ArrayAdapter
import android.widget.TextView
import org.mcos.serverlink.core.asBool
import org.mcos.serverlink.core.asMap
import org.mcos.serverlink.core.asStr

/**
 * The admin's screen on a phone: the network code, the machines (rename, make an admin,
 * AI contact, take out) and the channels between them (new, change, remove). Inside setups
 * are made on each computer itself.
 */
class AdminActivity : Activity() {
    private val app get() = App.app
    private val node get() = app.node
    private val refresh: () -> Unit = { fill() }
    private lateinit var body: LinearLayout
    private lateinit var message: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        title = "Manage the network"
        val col = column()
        message = text("", muted = true)
        body = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        col.add(body)
        col.add(message)
        setContentView(ScrollView(this).apply { addView(col) })
    }

    override fun onResume() {
        super.onResume()
        app.listen(refresh)
        fill()
    }

    override fun onPause() {
        app.unlisten(refresh)
        super.onPause()
    }

    /** Runs an admin change off the main thread; a problem shows in plain words. */
    private fun change(work: () -> Unit) {
        message.text = "Saving…"
        app.background(work) { error -> message.text = error ?: ""; fill() }
    }

    private fun ask(title: String, start: String, done: (String) -> Unit) {
        val e = EditText(this).apply { setText(start); inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_CAP_SENTENCES }
        AlertDialog.Builder(this).setTitle(title).setView(e)
            .setPositiveButton("OK") { _, _ -> done(e.text.toString()) }.setNegativeButton("Cancel", null).show()
    }

    private fun choose(title: String, items: List<Pair<String, () -> Unit>>) {
        if (items.isEmpty()) return
        AlertDialog.Builder(this).setTitle(title).setItems(items.map { it.first }.toTypedArray()) { _, i -> items[i].second() }
            .setNegativeButton("Close", null).show()
    }

    private fun fill() {
        if (!node.isAdmin()) {
            finish()
            return
        }
        body.removeAllViews()
        val plan = node.plan()
        val members = plan["members"].asMap()
        val admins = node.admins(plan)
        val creator = node.isCreator()
        fun nameOf(d: String) = if (d.isEmpty()) "not connected yet" else members[d].asMap()["name"].asStr("?")

        body.add(text(plan["network"].asMap()["name"].asStr("Your network"), 24f, bold = true))
        body.add(button("Rename the network") { ask("Network name", plan["network"].asMap()["name"].asStr()) { change { node.renameNetwork(it) } } })

        body.add(text("Network code", 18f, bold = true))
        val code = node.code()
        body.add(text(code ?: "Getting the newest code from another admin…", 28f, bold = true))
        body.add(text("Others type this code in Server Link to join. They can only join while this app is open " +
            "(or through another admin that's switched on).", muted = true))
        lanAddress()?.let { body.add(text("If they can't find the network by itself, they type this phone's address: $it:${node.port}", muted = true)) }
        body.add(button("Make a new code") {
            AlertDialog.Builder(this).setMessage("Make a new code? The old one stops working. Machines already in the network stay in.")
                .setPositiveButton("New code") { _, _ -> change { node.newCode() } }.setNegativeButton("Cancel", null).show()
        })

        body.add(CheckBox(this).apply {
            text = "MCOS Messenger for everyone (chats between all machines)"
            isChecked = node.messengerOn(plan)
            setOnCheckedChangeListener { _, on -> change { node.setMessenger(on) } }
        })

        body.add(CheckBox(this).apply {
            text = "NAS for everyone (a shared folder each computer can take part in, set on that computer)"
            isChecked = node.nasOn(plan)
            setOnCheckedChangeListener { _, on -> change { node.setNas(on) } }
        })

        body.add(text("Machines", 18f, bold = true))
        for ((d, v) in members.entries.sortedBy { it.value.asMap()["name"].asStr().lowercase() }) {
            val m = v.asMap()
            val kind = when (m["kind"]) { "phone" -> "phone"; "server" -> "server"; else -> "computer" }
            val tags = listOfNotNull(kind, if (d == plan["admin"]) "made the network" else if (d in admins) "admin" else null,
                if (m["ai_contact"].asBool()) "AI contact" else null, if (d == node.device) "this phone" else null)
            body.add(button("${m["name"].asStr("?")}  (${tags.joinToString(", ")})") {
                val acts = mutableListOf<Pair<String, () -> Unit>>()
                acts.add("Rename" to { ask("Name", m["name"].asStr()) { n -> change { node.renameMember(d, n) } } })
                if (creator && d != plan["admin"])
                    acts.add((if (d in admins) "Not an admin any more" else "Make it an admin too") to { change { node.setAdmin(d, d !in admins) } })
                if (m["kind"] != "phone")
                    acts.add((if (m["ai_contact"].asBool()) "Stop answering Messenger with AI" else "Answer Messenger with its AI") to
                        { change { node.setAiContact(d, !m["ai_contact"].asBool()) } })
                if (d != node.device && (creator || d !in admins))
                    acts.add("Take it out of the network" to {
                        AlertDialog.Builder(this).setMessage("Take ${m["name"].asStr()} out of the network? It needs the code to come back.")
                            .setPositiveButton("Take it out") { _, _ -> change { node.removeMember(d) } }.setNegativeButton("Cancel", null).show()
                    })
                choose(m["name"].asStr(), acts)
            })
        }

        body.add(text("Channels", 18f, bold = true))
        body.add(button("New channel…") { newChannel(members) })
        val chans = plan["channels"].asMap().filter { !it.value.asMap()["messenger"].asBool() && !it.value.asMap()["nas"].asBool() }
        if (chans.isEmpty()) body.add(text("No channels yet (Messenger's and the NAS's own aren't listed).", muted = true))
        for ((cid, v) in chans) {
            val ch = v.asMap()
            val kind = node.channelKinds[ch["type"].asStr()] ?: "?"
            val label = ch["name"].asStr().ifEmpty { kind }
            val arrow = if (ch["both"].asBool()) "⇄" else "→"
            body.add(button("$label ($kind): ${nameOf(ch["a"].asStr())} $arrow ${nameOf(ch["b"].asStr())}") {
                choose(label, listOf(
                    "Rename" to { ask("Channel name", ch["name"].asStr()) { n -> change { node.setChannel(cid, chName = n) } } },
                    (if (ch["both"].asBool()) "One way only" else "Both ways") to { change { node.setChannel(cid, both = !ch["both"].asBool()) } },
                    "Turn it around" to { change { node.setChannel(cid, flip = true) } },
                    "Change where it goes" to { ends(cid, ch, members) },
                    "Remove" to {
                        AlertDialog.Builder(this).setMessage("Remove the channel \"$label\"?")
                            .setPositiveButton("Remove") { _, _ -> change { node.removeChannel(cid) } }.setNegativeButton("Cancel", null).show()
                    }))
            })
        }
        body.add(text("What each machine does with its channels (play, save, show, AI…) is set up on that computer in Server Link.", muted = true))
    }

    /** This phone's address on the Wi-Fi (for joining by address). */
    private fun lanAddress(): String? = try {
        java.net.NetworkInterface.getNetworkInterfaces().toList().filter { it.isUp && !it.isLoopback }
            .flatMap { it.inetAddresses.toList() }.firstOrNull { it is java.net.Inet4Address && it.isSiteLocalAddress }?.hostAddress
    } catch (e: Exception) {
        null
    }

    private fun machineSpinner(members: Map<String, Any?>, current: String): Pair<Spinner, List<String>> {
        val ids = listOf("") + members.keys.toList()
        val names = ids.map { if (it.isEmpty()) "Not connected yet" else members[it].asMap()["name"].asStr("?") }
        val sp = Spinner(this).apply {
            adapter = ArrayAdapter(this@AdminActivity, android.R.layout.simple_spinner_dropdown_item, names)
            setSelection(ids.indexOf(current).coerceAtLeast(0))
        }
        return sp to ids
    }

    private fun ends(cid: String, ch: Map<String, Any?>, members: Map<String, Any?>) {
        val col = column()
        col.add(text("From"))
        val (from, ids) = machineSpinner(members, ch["a"].asStr())
        col.add(from)
        col.add(text("To"))
        val (to, _) = machineSpinner(members, ch["b"].asStr())
        col.add(to)
        AlertDialog.Builder(this).setTitle("Where it goes").setView(col)
            .setPositiveButton("OK") { _, _ ->
                change { node.setChannel(cid, a = ids[from.selectedItemPosition], b = ids[to.selectedItemPosition]) }
            }.setNegativeButton("Cancel", null).show()
    }

    private fun newChannel(members: Map<String, Any?>) {
        val col = column()
        val kinds = node.channelKinds.keys.toList()
        val kind = Spinner(this).apply {
            adapter = ArrayAdapter(this@AdminActivity, android.R.layout.simple_spinner_dropdown_item, kinds.map { node.channelKinds[it] })
        }
        col.add(text("Kind"))
        col.add(kind)
        col.add(text("From"))
        val (from, ids) = machineSpinner(members, node.device)
        col.add(from)
        col.add(text("To"))
        val (to, _) = machineSpinner(members, members.keys.firstOrNull { it != node.device } ?: "")
        col.add(to)
        val both = CheckBox(this).apply { text = "Both ways" }
        col.add(both)
        val name = EditText(this).apply { hint = "Name (optional)" }
        col.add(name)
        AlertDialog.Builder(this).setTitle("New channel").setView(ScrollView(this).apply { addView(col) })
            .setPositiveButton("Make it") { _, _ ->
                change {
                    node.addChannel(kinds[kind.selectedItemPosition], ids[from.selectedItemPosition], ids[to.selectedItemPosition],
                        both.isChecked, name.text.toString())
                }
            }.setNegativeButton("Cancel", null).show()
    }
}
