// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink.core

import org.bouncycastle.crypto.generators.SCrypt
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

/**
 * Joining with the code while no admin is on (like spares.py): a computer admin keeps free
 * places in the plan, each locked with the network code (scrypt + AES-256-GCM). A phone with
 * the code takes one through any member; every member hands them out (POST /net/spare).
 */
object Spares {
    fun of(plan: Map<String, Any?>): List<Any?> = plan["network"].asMap()["spares"].asList()

    /** The place's {key, public, cert}, or null when the code doesn't open it. */
    fun unlock(code: String, spare: Map<String, Any?>): Map<String, Any?>? = try {
        val salt = Base64.getDecoder().decode(spare["salt"].asStr())
        val raw = Base64.getDecoder().decode(spare["box"].asStr())
        val key = SCrypt.generate(code.toByteArray(), salt, 1 shl 15, 8, 1, 32)
        val c = Cipher.getInstance("AES/GCM/NoPadding")
        c.init(Cipher.DECRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(128, raw.copyOfRange(0, 12)))
        c.updateAAD("server-link-spare".toByteArray())
        Json.obj(String(c.doFinal(raw.copyOfRange(12, raw.size))))
    } catch (e: Exception) {
        null
    }

    /** What this phone says about itself while it's still a free place. */
    fun myClaim(node: Node): Map<String, Any?>? {
        val me = node.plan()["members"].asMap()[node.device].asMap()
        if (!me["spare"].asBool()) return null
        val c = node.loadFile("my-claim.json") ?: linkedMapOf()
        return linkedMapOf("name" to c["name"].asStr(node.name), "kind" to Node.KIND)
    }

    /** Another machine said it took a free place (in /net/state): remembered for its name. */
    fun seen(node: Node, device: String, claim: Any?) {
        val name = claim.asMap()["name"].asStr()
        if (name.isEmpty()) return
        val all = node.loadFile("spare-claims.json") ?: linkedMapOf()
        if (all[device].asMap()["name"] == name) return
        all[device] = linkedMapOf("name" to name.take(60), "kind" to claim.asMap()["kind"].asStr("pc"))
        node.saveFile("spare-claims.json", all)
    }

    fun claimedName(node: Node, device: String): String? =
        (node.loadFile("spare-claims.json") ?: linkedMapOf())[device].asMap()["name"].asStr().ifEmpty { null }
}
