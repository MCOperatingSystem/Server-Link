// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.text.InputType
import android.view.Menu
import android.view.MenuItem
import android.widget.ArrayAdapter
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ListView
import android.widget.ScrollView
import android.widget.TextView
import org.mcos.serverlink.core.Node
import org.mcos.serverlink.core.asMap
import org.mcos.serverlink.core.asStr

/**
 * Not in a network yet: join one (pick it from the networks found on the Wi-Fi, type the
 * code). In a network: MCOS Messenger's contacts and the phone's other channels.
 */
class MainActivity : Activity() {
    private val app get() = App.app
    private var discovery: Discovery? = null
    private val refresh: () -> Unit = { show() }
    private var shownJoined: Boolean? = null
    private var list: ListView? = null
    private var entries: List<Pair<String, () -> Unit>> = emptyList()
    private var status: TextView? = null
    private var manage: android.widget.Button? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
    }

    override fun onResume() {
        super.onResume()
        intent?.getStringExtra("slot")?.let { if (it != app.current) app.switchTo(it); intent.removeExtra("slot") }
        app.listen(refresh)
        shownJoined = null
        show()
        if (app.anyNetwork()) LinkService.start(this)
    }

    override fun onPause() {
        app.unlisten(refresh)
        discovery?.stop()
        discovery = null
        super.onPause()
    }

    private var shownSlot: String? = null

    private fun show() {
        val joined = app.node.network() != null
        if (joined != shownJoined || app.current != shownSlot) {
            shownJoined = joined
            shownSlot = app.current
            if (joined) {
                discovery?.stop()
                discovery = null
                buildNetwork()
            } else buildJoin()
            invalidateOptionsMenu()
        }
        if (joined) {
            fillNetwork()
            askBackground()
        }
    }

    /** Once: lets the phone keep Server Link running, or messages only arrive while it's open. */
    private fun askBackground() {
        val pm = getSystemService(android.os.PowerManager::class.java) ?: return
        val s = app.node.settings()
        if (pm.isIgnoringBatteryOptimizations(packageName) || s["asked_battery"] == true) return
        s["asked_battery"] = true
        app.node.saveSettings(s)
        AlertDialog.Builder(this).setTitle("Get messages when the app is closed?")
            .setMessage("Your phone may stop Server Link in the background to save battery. Then messages and files only arrive while it's open. Allow it to keep running?")
            .setPositiveButton("Allow") { _, _ ->
                try {
                    startActivity(Intent(android.provider.Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                        android.net.Uri.parse("package:$packageName")))
                } catch (e: Exception) {
                }
            }.setNegativeButton("Not now", null).show()
    }

    // ------------------------------------------------------------------ joining

    private fun buildJoin() {
        val col = column()
        val another = app.current.isNotEmpty()
        col.add(text(if (another) "Another network for this phone" else "Server Link", 26f, bold = true))
        if (another) col.add(button("← Back (don't add another network)") { app.forget(app.current); show() })
        app.leftWhy?.let { col.add(text(it, muted = true)); app.leftWhy = null }
        col.add(text("Join your home network. The network's admin finds its code in Server Link on their computer or phone."))
        val name = EditText(this).apply {
            hint = "This phone's name (like \"Anna's phone\")"
            setText(app.node.name.takeIf { it != "Phone" }
                ?: android.provider.Settings.Global.getString(contentResolver, "device_name")?.takeIf { it.isNotBlank() }
                ?: Build.MODEL ?: "")
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_CAP_WORDS
        }
        col.add(name)
        val code = EditText(this).apply {
            hint = "Network code, like K7QM2-XPA9D"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_CAP_CHARACTERS or InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
        }
        col.add(code)
        col.add(text("Networks on this Wi-Fi:", bold = true))
        val nets = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        col.add(nets)
        val none = text("Looking… (the admin's computer has to be on, on the same Wi-Fi)", muted = true)
        nets.add(none)
        val address = EditText(this).apply {
            hint = "Or the admin's address (like 192.168.1.20)"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
        }
        val message = text("", muted = true)
        var picked: List<Triple<String, Int, Boolean>>? = null
        fun join(targets: List<Triple<String, Int, Boolean>>) {
            message.text = "Joining…"
            app.node.name = name.text.toString()
            val slot = app.current
            app.background({
                app.node.joinOrTake(targets, code.text.toString())
                app.alreadyIn(slot)?.let { other ->
                    try { app.nodeOf(slot).leave() } catch (e: Exception) {}
                    throw Exception("This phone is already in \"$other\".")
                }
            }) { error ->
                if (error != null) {
                    message.text = error
                } else {
                    LinkService.start(this)
                    show()
                }
            }
        }
        val d = Discovery(this, null)
        d.onChange = {
            runOnUiThread {
                nets.removeAllViews()
                // every network seen: through its admin, or (its admin's computer off) any of its machines
                val byNet = d.seen.values.filter { !it.third["net"].isNullOrEmpty() }.groupBy { it.third["net"]!! }
                if (byNet.isEmpty()) nets.add(none)
                for ((_, all) in byNet) {
                    val entry = all.firstOrNull { it.third["admin"] == "1" } ?: all.first()
                    val (host, _, props) = entry
                    val via = if (props["admin"] == "1") "on ${props["name"] ?: host}" else "admin off; ${props["name"] ?: host} lets you in"
                    nets.add(button("${props["netname"] ?: "A network"}  ($via)") {
                        picked = all.flatMap { targetsOf(it) }
                        if (code.text.isBlank()) message.text = "Now type its code above, then Join." else join(picked!!)
                    })
                }
            }
        }
        d.start()
        discovery = d
        col.add(address)
        col.add(button("Join") {
            val typed = address.text.toString().trim()
            val target = if (typed.isNotEmpty()) listOf(Triple(typed.substringBefore(':'), typed.substringAfter(':', "").toIntOrNull() ?: Node.PORT, true))
                else picked ?: d.seen.values.filter { !it.third["net"].isNullOrEmpty() }.flatMap { targetsOf(it) }.ifEmpty { null }
            if (target == null) message.text = "No network found on this Wi-Fi yet. Is one of its computers on? Or type the admin's address."
            else join(target)
        })
        var asking: Map<String, String>? = null
        col.add(button("No code? Ask the admin to let this phone in") {
            if (asking != null) return@button
            val typed = address.text.toString().trim()
            val target = (if (typed.isNotEmpty()) listOf(typed.substringBefore(':') to (typed.substringAfter(':', "").toIntOrNull() ?: Node.PORT))
                else (picked ?: d.seen.values.flatMap { targetsOf(it) }).filter { it.third }.map { it.first to it.second }).ifEmpty { null }
            if (target == null) {
                message.text = "Asking needs the admin's computer (or phone) to be on. With the code, any computer of the network lets you in."
                return@button
            }
            message.text = "Asking…"
            val slot = app.current
            val nameNow = name.text.toString()
            Thread {
                try {
                    val a = app.nodeOf(slot).askAny(target, nameNow)
                    asking = a
                    runOnUiThread {
                        message.text = "Asked ${a["admin"]?.ifEmpty { null } ?: "the admin"}. Their screen shows a number: check it's ${a["check"]}.\nWaiting for their answer… (keep this open, up to 15 minutes)"
                    }
                    val end = System.currentTimeMillis() + 15 * 60_000L
                    while (System.currentTimeMillis() < end && !isFinishing) {
                        val joined = app.nodeOf(slot).askResult(a)
                        if (joined != null) {
                            app.alreadyIn(slot)?.let { other ->
                                try { app.nodeOf(slot).leave() } catch (e: Exception) {}
                                throw Exception("This phone is already in \"$other\".")
                            }
                            runOnUiThread { LinkService.start(this); show() }
                            return@Thread
                        }
                        Thread.sleep(2000)
                    }
                    runOnUiThread { message.text = "Nobody answered. Ask again." }
                } catch (e: Exception) {
                    runOnUiThread { message.text = e.message ?: e.toString() }
                } finally {
                    asking = null
                }
            }.start()
        })
        col.add(message)
        col.add(text("No network yet?", bold = true))
        col.add(button("Make a new network on this phone") {
            val e = EditText(this).apply { hint = "Network name, like \"Home\""; inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_CAP_WORDS }
            AlertDialog.Builder(this).setTitle("New network").setView(e)
                .setMessage("This phone becomes its admin: it shows the code others type to join, and decides the channels. Only one person at home does this.")
                .setPositiveButton("Make it") { _, _ ->
                    app.node.name = name.text.toString()
                    message.text = "Making the network…"
                    app.background({ app.node.create(e.text.toString()) }) { error ->
                        if (error != null) message.text = error else {
                            LinkService.start(this)
                            show()
                        }
                    }
                }.setNegativeButton("Cancel", null).show()
        })
        setContentView(ScrollView(this).apply { addView(col) })
    }

    /** Every address a found machine has, the one it named first first, and whether it's an admin. */
    private fun targetsOf(e: Triple<String, Int, Map<String, String>>): List<Triple<String, Int, Boolean>> =
        (listOf(e.first) + (e.third["addrs"] ?: "").split(",")).map { it.trim() }.filter { it.isNotEmpty() }.distinct()
            .map { Triple(it, e.second, e.third["admin"] == "1") }

    // ------------------------------------------------------------------ in a network

    private fun buildNetwork() {
        val col = column()
        if (app.slots().size > 1) col.add(button("Network: ${app.networkName(app.current)}  ▾") { pickNetwork() })
        col.add(text(app.node.plan()["network"].asMap()["name"].asStr("Your network"), 24f, bold = true))
        status = text("", muted = true)
        col.add(status!!)
        manage = button("Manage the network (code, machines, channels)") { startActivity(Intent(this, AdminActivity::class.java)) }
        col.add(manage!!)
        val lv = ListView(this)
        lv.setOnItemClickListener { _, _, pos, _ -> entries.getOrNull(pos)?.second?.invoke() }
        list = lv
        col.add(lv, 1f)
        setContentView(col)
    }

    private fun fillNetwork() {
        val node = app.node
        val contacts = node.contacts()
        val chans = node.myChannels().filter { !it.value["messenger"].let { m -> m == true } }
        val out = mutableListOf<Pair<String, () -> Unit>>()
        val msgs = node.messages()
        for ((device, c) in contacts.entries.sortedBy { it.value["name"].asStr().lowercase() }) {
            val ids = setOf(c["text"], c["files"])
            val last = msgs.lastOrNull { it["channel"] in ids }
            val line = c["name"].asStr() + (if (c["ai"] == true) "  (AI)" else "") +
                (last?.let { "\n" + (if (it["sent"] == true) "You: " else "") + it["text"].asStr().take(60) } ?: "")
            out.add(line to { startActivity(Intent(this, ChatActivity::class.java).putExtra("device", device)) })
        }
        for ((cid, ch) in chans) {
            val other = node.nameOf(ch["other"].asStr())
            val type = ch["type"]
            val kind = when (type) { "text" -> "Text"; "files" -> "Files"; "video" -> "Live video"; "audio" -> "Live sound"; else -> "Mouse & keyboard" }
            val label = (ch["name"] as? String)?.ifEmpty { null } ?: kind
            val way = when { ch["send"] == true && ch["receive"] == true -> "with"; ch["send"] == true -> "to"; else -> "from" }
            val extra = if (type == "video" || type == "audio") "  (live: tap to open)" else if (type == "input") "  (not on phones)" else ""
            out.add("$label $way ${if (ch["other"].asStr().isEmpty()) "nobody yet" else other}$extra" to {
                when (type) {
                    "video", "audio" -> if (ch["other"].asStr().isNotEmpty())
                        startActivity(Intent(this, LiveActivity::class.java).putExtra("channel", cid))
                    "text", "files" -> startActivity(Intent(this, ChatActivity::class.java).putExtra("channel", cid))
                    else -> {}
                }
            })
        }
        entries = out
        list?.adapter = ArrayAdapter(this, android.R.layout.simple_list_item_1, out.map { it.first })
        manage?.visibility = if (node.isAdmin()) android.view.View.VISIBLE else android.view.View.GONE
        if (node.isAdmin()) promptAsks(node)
        val code = node.code()
        status?.text = when {
            node.isAdmin() && node.plan()["members"].asMap().size < 2 ->
                "Network code: ${code ?: "…"}\nOn the other computers and phones, install Server Link and join with this code. Keep this app open while they join."
            out.isEmpty() && !node.messengerOn() ->
                "Nothing here yet. The admin can turn on MCOS Messenger (in Server Link on their computer) or make channels to this phone."
            out.isEmpty() -> "Getting the contacts…"
            else -> "This phone is \"${node.plan()["members"].asMap()[node.device].asMap()["name"].asStr(node.name)}\" in the network."
        }
    }

    private val prompted = HashSet<String>()

    /** Machines asking to join without the code: "Allow it?" once each. */
    private fun promptAsks(node: Node) {
        val (rid, a) = node.waitingAsks().entries.firstOrNull { it.key !in prompted }?.let { it.key to it.value } ?: return
        prompted.add(rid)
        AlertDialog.Builder(this).setTitle("${a["name"].asStr("A machine")} wants to join")
            .setMessage("Allow it only if its screen shows the number ${a["check"].asStr()}.")
            .setPositiveButton("Allow") { _, _ ->
                app.background({ node.answerAsk(rid, true) }) { error -> if (error != null) status?.text = error; show() }
            }
            .setNegativeButton("Say no") { _, _ -> app.background({ node.answerAsk(rid, false) }) { show() } }
            .setOnDismissListener { show() }
            .show()
    }

    /** A phone can be in several networks: which one the screens show, or one more. */
    private fun pickNetwork() {
        val slots = app.slots()
        val names = slots.map { app.networkName(it) } + "+ Join or make another network…"
        AlertDialog.Builder(this).setTitle("Networks on this phone")
            .setItems(names.toTypedArray()) { _, i ->
                if (i < slots.size) app.switchTo(slots[i]) else app.addNetwork()
                show()
            }.show()
    }

    override fun onCreateOptionsMenu(menu: Menu): Boolean {
        menu.add(0, 3, 0, if (app.slots().size > 1) "Networks on this phone…" else "Join or make another network")
        if (app.node.network() != null) menu.add(0, 1, 0, if (app.node.isCreator()) "Delete the network" else "Leave the network")
        menu.add(0, 2, 0, "About")
        return true
    }

    override fun onOptionsItemSelected(item: MenuItem): Boolean {
        when (item.itemId) {
            1 -> if (app.node.isCreator()) AlertDialog.Builder(this)
                .setMessage("Delete the network? Every machine leaves it, and its channels are gone. This can't be undone.")
                .setPositiveButton("Delete") { _, _ ->
                    val slot = app.current
                    app.background({ app.node.deleteNetwork() }) { error ->
                        if (error != null) AlertDialog.Builder(this).setMessage(error).setPositiveButton("OK", null).show()
                        else app.forget(slot)
                        LinkService.restart(this); show()
                    }
                }.setNegativeButton("Cancel", null).show()
            else AlertDialog.Builder(this).setMessage("Leave the network? To come back you need its code again.")
                .setPositiveButton("Leave") { _, _ ->
                    val slot = app.current
                    app.background({ app.node.leave() }) { app.forget(slot); LinkService.restart(this); show() }
                }.setNegativeButton("Cancel", null).show()
            3 -> if (app.slots().size > 1) pickNetwork() else { app.addNetwork(); show() }
            2 -> AlertDialog.Builder(this).setTitle("Server Link")
                .setMessage("Connects this phone to your home network: MCOS Messenger, text and files, end-to-end encrypted.\nVersion ${packageManager.getPackageInfo(packageName, 0).versionName}")
                .setPositiveButton("OK", null).show()
        }
        return true
    }
}
