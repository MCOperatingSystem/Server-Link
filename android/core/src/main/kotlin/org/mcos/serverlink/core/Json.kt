// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink.core

/**
 * JSON the way Server Link's Python side writes it. Objects are LinkedHashMap<String, Any?>,
 * arrays List<Any?>, numbers Long (no dot or exponent) or Double, plus String, Boolean, null.
 * canonical() gives the exact bytes Python's json.dumps(sort_keys=True, separators=(",", ":"),
 * ensure_ascii=False) gives, so signatures made there can be checked here.
 */
object Json {
    class Error(msg: String) : Exception(msg)

    fun parse(text: String): Any? {
        val p = Parser(text)
        p.ws()
        val v = p.value()
        p.ws()
        if (p.i != text.length) throw Error("junk after JSON")
        return v
    }

    @Suppress("UNCHECKED_CAST")
    fun obj(text: String): MutableMap<String, Any?> =
        (parse(text) as? MutableMap<String, Any?>) ?: throw Error("not a JSON object")

    fun dumps(v: Any?): String = StringBuilder().also { write(it, v, false) }.toString()

    fun canonical(v: Any?): ByteArray = StringBuilder().also { write(it, v, true) }.toString().toByteArray(Charsets.UTF_8)

    private fun write(sb: StringBuilder, v: Any?, sorted: Boolean) {
        when (v) {
            null -> sb.append("null")
            is Boolean -> sb.append(if (v) "true" else "false")
            is Int, is Long, is Short, is Byte -> sb.append(v.toString())
            is Double -> sb.append(pyFloat(v))
            is Float -> sb.append(pyFloat(v.toDouble()))
            is Number -> sb.append(v.toString())
            is String -> str(sb, v)
            is Map<*, *> -> {
                sb.append('{')
                val keys = v.keys.map { it.toString() }.let { if (sorted) it.sortedWith(::pyCompare) else it }
                var first = true
                for (k in keys) {
                    if (!first) sb.append(',')
                    first = false
                    str(sb, k)
                    sb.append(':')
                    write(sb, v[k], sorted)
                }
                sb.append('}')
            }
            is Iterable<*> -> {
                sb.append('[')
                var first = true
                for (x in v) {
                    if (!first) sb.append(',')
                    first = false
                    write(sb, x, sorted)
                }
                sb.append(']')
            }
            is Array<*> -> write(sb, v.toList(), sorted)
            else -> str(sb, v.toString())
        }
    }

    /** Python sorts strings by code point. */
    private fun pyCompare(a: String, b: String): Int {
        var i = 0
        var j = 0
        while (i < a.length && j < b.length) {
            val ca = a.codePointAt(i)
            val cb = b.codePointAt(j)
            if (ca != cb) return ca.compareTo(cb)
            i += Character.charCount(ca)
            j += Character.charCount(cb)
        }
        return (a.length - i).compareTo(b.length - j)
    }

    private fun str(sb: StringBuilder, s: String) {
        sb.append('"')
        for (c in s) {
            when (c) {
                '"' -> sb.append("\\\"")
                '\\' -> sb.append("\\\\")
                '\n' -> sb.append("\\n")
                '\r' -> sb.append("\\r")
                '\t' -> sb.append("\\t")
                '\b' -> sb.append("\\b")
                '\u000c' -> sb.append("\\f")
                else -> if (c < ' ') sb.append(String.format("\\u%04x", c.code)) else sb.append(c)
            }
        }
        sb.append('"')
    }

    /** repr() of a Python float. */
    fun pyFloat(d: Double): String {
        if (d.isNaN()) return "NaN"
        if (d.isInfinite()) return if (d > 0) "Infinity" else "-Infinity"
        if (d == 0.0) return if (1.0 / d < 0) "-0.0" else "0.0"
        // shortest digits that read back the same, as Java gives them
        val bd = java.math.BigDecimal(d.toString()).stripTrailingZeros()
        val digits = bd.unscaledValue().abs().toString()
        val exp = digits.length - 1 - bd.scale()  // d = 0.digits… * 10^(exp+1)
        val neg = if (d < 0) "-" else ""
        return if (exp < -4 || exp >= 16) {
            val mant = if (digits.length > 1) digits[0] + "." + digits.substring(1) else digits
            neg + mant + "e" + (if (exp < 0) "-" else "+") + String.format("%02d", Math.abs(exp))
        } else if (exp < 0) {
            neg + "0." + "0".repeat(-exp - 1) + digits
        } else if (digits.length <= exp + 1) {
            neg + digits + "0".repeat(exp + 1 - digits.length) + ".0"
        } else {
            neg + digits.substring(0, exp + 1) + "." + digits.substring(exp + 1)
        }
    }

    private class Parser(val s: String) {
        var i = 0

        fun ws() {
            while (i < s.length && (s[i] == ' ' || s[i] == '\n' || s[i] == '\r' || s[i] == '\t')) i++
        }

        fun value(): Any? {
            if (i >= s.length) throw Error("JSON ends too soon")
            return when (val c = s[i]) {
                '{' -> obj()
                '[' -> arr()
                '"' -> string()
                't' -> word("true", true)
                'f' -> word("false", false)
                'n' -> word("null", null)
                'N' -> word("NaN", Double.NaN)
                'I' -> word("Infinity", Double.POSITIVE_INFINITY)
                else -> if (c == '-' || c.isDigit()) number() else throw Error("bad JSON at $i")
            }
        }

        fun word(w: String, v: Any?): Any? {
            if (!s.startsWith(w, i)) throw Error("bad JSON at $i")
            i += w.length
            return v
        }

        fun obj(): MutableMap<String, Any?> {
            val m = LinkedHashMap<String, Any?>()
            i++
            ws()
            if (i < s.length && s[i] == '}') { i++; return m }
            while (true) {
                ws()
                if (i >= s.length || s[i] != '"') throw Error("bad JSON key at $i")
                val k = string()
                ws()
                if (i >= s.length || s[i] != ':') throw Error("bad JSON at $i")
                i++
                ws()
                m[k] = value()
                ws()
                if (i < s.length && s[i] == ',') { i++; continue }
                if (i < s.length && s[i] == '}') { i++; return m }
                throw Error("bad JSON at $i")
            }
        }

        fun arr(): MutableList<Any?> {
            val l = ArrayList<Any?>()
            i++
            ws()
            if (i < s.length && s[i] == ']') { i++; return l }
            while (true) {
                ws()
                l.add(value())
                ws()
                if (i < s.length && s[i] == ',') { i++; continue }
                if (i < s.length && s[i] == ']') { i++; return l }
                throw Error("bad JSON at $i")
            }
        }

        fun string(): String {
            val sb = StringBuilder()
            i++
            while (true) {
                if (i >= s.length) throw Error("JSON string ends too soon")
                val c = s[i++]
                when (c) {
                    '"' -> return sb.toString()
                    '\\' -> {
                        when (val e = s[i++]) {
                            '"' -> sb.append('"'); '\\' -> sb.append('\\'); '/' -> sb.append('/')
                            'b' -> sb.append('\b'); 'f' -> sb.append('\u000c'); 'n' -> sb.append('\n')
                            'r' -> sb.append('\r'); 't' -> sb.append('\t')
                            'u' -> { sb.append(s.substring(i, i + 4).toInt(16).toChar()); i += 4 }
                            else -> throw Error("bad JSON escape \\$e")
                        }
                    }
                    else -> sb.append(c)
                }
            }
        }

        fun number(): Any {
            val start = i
            if (s[i] == '-') i++
            if (s.startsWith("Infinity", i)) { i += 8; return Double.NEGATIVE_INFINITY }
            var float = false
            while (i < s.length) {
                val c = s[i]
                if (c.isDigit()) i++
                else if (c == '.' || c == 'e' || c == 'E' || c == '+' || c == '-') { float = true; i++ }
                else break
            }
            val t = s.substring(start, i)
            return if (float) t.toDouble() else (t.toLongOrNull() ?: t.toDouble())
        }
    }
}

// small helpers for reading parsed JSON
@Suppress("UNCHECKED_CAST")
fun Any?.asMap(): MutableMap<String, Any?> = (this as? MutableMap<String, Any?>) ?: LinkedHashMap()
fun Any?.asStr(default: String = ""): String = (this as? String) ?: default
fun Any?.asLong(default: Long = 0): Long = when (this) { is Number -> this.toLong(); is String -> this.toLongOrNull() ?: default; else -> default }
fun Any?.asDouble(default: Double = 0.0): Double = when (this) { is Number -> this.toDouble(); is String -> this.toDoubleOrNull() ?: default; else -> default }
fun Any?.asBool(): Boolean = when (this) { is Boolean -> this; is Number -> this.toLong() != 0L; is String -> this.isNotEmpty(); else -> false }
@Suppress("UNCHECKED_CAST")
fun Any?.asList(): List<Any?> = (this as? List<Any?>) ?: emptyList()


/** A file or folder name that works on the phone's storage (what came from another machine may hold "/", ":" or "?"). */
fun safeName(name: String, fallback: String = "file"): String {
    val clean = name.map { if (it in "/\\:*?\"<>|" || it.code < 32) '-' else it }.joinToString("")
        .trim().trimEnd('.', ' ').take(150).trim()
    return if (clean.isEmpty() || clean == "." || clean == "..") fallback else clean
}
