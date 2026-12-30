// SPDX-License-Identifier: GPL-3.0-or-later
package org.mcos.serverlink.core

import java.io.ByteArrayInputStream
import java.security.KeyFactory
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.MessageDigest
import java.security.PrivateKey
import java.security.PublicKey
import java.security.SecureRandom
import java.security.Signature
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate
import java.security.spec.ECGenParameterSpec
import java.security.spec.PKCS8EncodedKeySpec
import java.security.spec.X509EncodedKeySpec
import java.util.Base64
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec
import javax.net.ssl.KeyManagerFactory
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLSocket
import javax.net.ssl.TrustManager
import javax.net.ssl.TrustManagerFactory
import javax.net.ssl.X509TrustManager

/** The same keys, certificates and proofs as Server Link's crypto.py and protocol.py. */
object Crypto {
    private val random = SecureRandom()

    /** The only cipher any connection uses: AES-256 in GCM mode (TLS 1.3). */
    const val AES256 = "TLS_AES_256_GCM_SHA384"

    // Bouncy Castle's TLS, the same on every phone and computer (Android's own can't be
    // limited to one TLS 1.3 cipher)
    private val bc by lazy { org.bouncycastle.jce.provider.BouncyCastleProvider() }
    private val jsse by lazy { org.bouncycastle.jsse.provider.BouncyCastleJsseProvider(bc) }

    /** (private key PEM, public key PEM) of a new P-256 key. */
    fun newKey(): Pair<String, String> {
        val g = KeyPairGenerator.getInstance("EC")
        g.initialize(ECGenParameterSpec("secp256r1"), random)
        val k = g.generateKeyPair()
        return pem("PRIVATE KEY", k.private.encoded) to pem("PUBLIC KEY", k.public.encoded)
    }

    fun pem(kind: String, der: ByteArray): String {
        val b64 = Base64.getEncoder().encodeToString(der).chunked(64).joinToString("\n")
        return "-----BEGIN $kind-----\n$b64\n-----END $kind-----\n"
    }

    fun unpem(text: String): ByteArray {
        val body = text.lines().filter { it.isNotBlank() && !it.startsWith("-----") }.joinToString("")
        return Base64.getDecoder().decode(body)
    }

    fun privateKey(pem: String): PrivateKey = KeyFactory.getInstance("EC").generatePrivate(PKCS8EncodedKeySpec(unpem(pem)))

    fun publicKey(pem: String): PublicKey = KeyFactory.getInstance("EC").generatePublic(X509EncodedKeySpec(unpem(pem)))

    fun sha256hex(data: ByteArray): String = MessageDigest.getInstance("SHA-256").digest(data).joinToString("") { "%02x".format(it) }

    fun deviceId(publicPem: String): String = sha256hex(unpem(publicPem)).substring(0, 24)

    fun cert(pem: String): X509Certificate =
        CertificateFactory.getInstance("X.509").generateCertificate(ByteArrayInputStream(pem.toByteArray())) as X509Certificate

    fun commonName(cert: X509Certificate): String? =
        cert.subjectX500Principal.getName("RFC2253").split(",").map { it.trim() }
            .firstOrNull { it.startsWith("CN=") }?.substring(3)

    /** An ECDSA signature (base64 of DER, as Python's cryptography makes it) over canonical JSON. */
    fun verify(key: PublicKey, data: Any?, signature: String): Boolean = try {
        val s = Signature.getInstance("SHA256withECDSA")
        s.initVerify(key)
        s.update(Json.canonical(data))
        s.verify(Base64.getDecoder().decode(signature))
    } catch (e: Exception) {
        false
    }

    fun hmac(code: String, vararg parts: String): String {
        val m = Mac.getInstance("HmacSHA256")
        m.init(SecretKeySpec(code.toByteArray(), "HmacSHA256"))
        return m.doFinal(parts.joinToString("|").toByteArray()).joinToString("") { "%02x".format(it) }
    }

    fun joinProof(code: String, fingerprint: String, nonce: String, publicPem: String) =
        hmac(code, "join", fingerprint, nonce, sha256hex(publicPem.toByteArray()))

    /** Asking to join without the code: the number both screens show (like protocol.ask_check). */
    fun askCheck(fingerprint: String, nonce: String, publicPem: String): String {
        val h = sha256hex("server-link-ask|$fingerprint|$nonce|${sha256hex(publicPem.toByteArray())}".toByteArray())
        val n = java.lang.Long.parseLong(h.substring(0, 8), 16) % 1000000
        return "%03d %03d".format(n / 1000, n % 1000)
    }

    fun adminProof(code: String, fingerprint: String, nonce: String, certPem: String) =
        hmac(code, "admin", fingerprint, nonce, sha256hex(certPem.toByteArray()))

    /** An ECDSA signature over canonical JSON (base64 of DER, like crypto.sign). */
    fun sign(keyPem: String, data: Any?): String {
        val s = Signature.getInstance("SHA256withECDSA")
        s.initSign(privateKey(keyPem), random)
        s.update(Json.canonical(data))
        return Base64.getEncoder().encodeToString(s.sign())
    }

    // ---------------------------------------------------------------- certificates (like crypto.new_ca / issue)

    private object Der {
        fun tlv(tag: Int, body: ByteArray): ByteArray {
            val n = body.size
            val len = when {
                n < 0x80 -> byteArrayOf(n.toByte())
                n < 0x100 -> byteArrayOf(0x81.toByte(), n.toByte())
                n < 0x10000 -> byteArrayOf(0x82.toByte(), (n shr 8).toByte(), n.toByte())
                else -> byteArrayOf(0x83.toByte(), (n shr 16).toByte(), (n shr 8).toByte(), n.toByte())
            }
            return byteArrayOf(tag.toByte()) + len + body
        }
        fun seq(vararg parts: ByteArray) = tlv(0x30, parts.fold(ByteArray(0)) { a, b -> a + b })
        fun set(vararg parts: ByteArray) = tlv(0x31, parts.fold(ByteArray(0)) { a, b -> a + b })
        fun int(v: java.math.BigInteger) = tlv(0x02, v.toByteArray())
        fun bool(v: Boolean) = tlv(0x01, byteArrayOf(if (v) 0xff.toByte() else 0))
        fun octets(b: ByteArray) = tlv(0x04, b)
        fun bits(b: ByteArray, unused: Int = 0) = tlv(0x03, byteArrayOf(unused.toByte()) + b)
        fun utf8(s: String) = tlv(0x0c, s.toByteArray(Charsets.UTF_8))
        fun oid(text: String): ByteArray {
            val p = text.split('.').map { it.toLong() }
            val out = java.io.ByteArrayOutputStream()
            out.write((p[0] * 40 + p[1]).toInt())
            for (v in p.drop(2)) {
                val chunks = mutableListOf<Int>()
                var x = v
                do { chunks.add(0, (x and 0x7f).toInt()); x = x shr 7 } while (x > 0)
                chunks.forEachIndexed { i, c -> out.write(if (i < chunks.size - 1) c or 0x80 else c) }
            }
            return tlv(0x06, out.toByteArray())
        }
        fun time(ms: Long): ByteArray {
            val c = java.util.Calendar.getInstance(java.util.TimeZone.getTimeZone("UTC")).apply { timeInMillis = ms }
            val year = c.get(java.util.Calendar.YEAR)
            val rest = "%02d%02d%02d%02d%02dZ".format(c.get(java.util.Calendar.MONTH) + 1, c.get(java.util.Calendar.DAY_OF_MONTH),
                c.get(java.util.Calendar.HOUR_OF_DAY), c.get(java.util.Calendar.MINUTE), c.get(java.util.Calendar.SECOND))
            return if (year in 1950..2049) tlv(0x17, ("%02d".format(year % 100) + rest).toByteArray())
            else tlv(0x18, ("%04d".format(year) + rest).toByteArray())
        }
        fun name(cn: String) = seq(set(seq(oid("2.5.4.3"), utf8(cn))))
        fun ext(id: String, critical: Boolean, value: ByteArray) =
            if (critical) seq(oid(id), bool(true), octets(value)) else seq(oid(id), octets(value))
    }

    private const val DAY = 86_400_000L

    private fun makeCert(subject: String, issuer: String, publicDer: ByteArray, signerPem: String, exts: List<ByteArray>): String {
        val alg = Der.seq(Der.oid("1.2.840.10045.4.3.2"))
        val now = System.currentTimeMillis() - DAY
        val serial = java.math.BigInteger(150, random).add(java.math.BigInteger.ONE)
        val tbs = Der.seq(
            Der.tlv(0xa0, Der.int(java.math.BigInteger.valueOf(2))), Der.int(serial), alg, Der.name(issuer),
            Der.seq(Der.time(now), Der.time(now + 36500L * DAY)), Der.name(subject), publicDer,
            Der.tlv(0xa3, Der.seq(*exts.toTypedArray())))
        val s = Signature.getInstance("SHA256withECDSA")
        s.initSign(privateKey(signerPem), random)
        s.update(tbs)
        return pem("CERTIFICATE", Der.seq(tbs, alg, Der.bits(s.sign())))
    }

    /** (key PEM, certificate PEM) of a new network's own certificate authority. */
    fun newCa(networkName: String): Pair<String, String> {
        val (key, pub) = newKey()
        val cn = "Server Link network $networkName".take(64)
        val exts = listOf(
            Der.ext("2.5.29.19", true, Der.seq(Der.bool(true), Der.int(java.math.BigInteger.ZERO))),
            Der.ext("2.5.29.15", true, Der.bits(byteArrayOf(0x86.toByte()), 1)))
        return key to makeCert(cn, cn, unpem(pub), key, exts)
    }

    /** The admin signs a member's certificate: its name is the device id of its key. (device id, PEM) */
    fun issue(caKeyPem: String, caCertPem: String, publicPem: String): Pair<String, String> {
        val pub = publicKey(publicPem)
        if (pub.algorithm != "EC") throw IllegalArgumentException("unsupported key")
        val did = deviceId(publicPem)
        val issuer = commonName(cert(caCertPem)) ?: throw IllegalArgumentException("bad network certificate")
        val exts = listOf(
            Der.ext("2.5.29.19", true, Der.seq()),
            Der.ext("2.5.29.37", false, Der.seq(Der.oid("1.3.6.1.5.5.7.3.1"), Der.oid("1.3.6.1.5.5.7.3.2"))))
        return did to makeCert(did, issuer, pub.encoded, caKeyPem, exts)
    }

    fun fingerprintPem(certPem: String): String = sha256hex(cert(certPem).encoded)

    fun nonce(): String = ByteArray(16).also { random.nextBytes(it) }.joinToString("") { "%02x".format(it) }

    // ---------------------------------------------------------------- TLS

    private fun tls13(): SSLContext = SSLContext.getInstance("TLSv1.3", jsse)

    private fun keyManagers(ks: KeyStore) = KeyManagerFactory.getInstance("PKIX", jsse).apply { init(ks, CharArray(0)) }.keyManagers

    /** Both sides show the network's certificates (talking to members, and answering them). */
    fun memberContext(certPem: String, keyPem: String, caPem: String): SSLContext {
        val ks = KeyStore.getInstance(KeyStore.getDefaultType()).apply { load(null, null) }
        ks.setKeyEntry("me", privateKey(keyPem), CharArray(0), arrayOf(cert(certPem), cert(caPem)))
        val ts = KeyStore.getInstance(KeyStore.getDefaultType()).apply { load(null, null); setCertificateEntry("ca", cert(caPem)) }
        val tmf = TrustManagerFactory.getInstance("PKIX", jsse).apply { init(ts) }
        return tls13().apply { init(keyManagers(ks), tmf.trustManagers, random) }
    }

    /** Answering: shows the network's certificate and takes any certificate shown (a machine
     * asking to join has none of the network's); who the caller is comes from memberOf(). */
    fun answerContext(certPem: String, keyPem: String, caPem: String): SSLContext {
        val ks = KeyStore.getInstance(KeyStore.getDefaultType()).apply { load(null, null) }
        ks.setKeyEntry("me", privateKey(keyPem), CharArray(0), arrayOf(cert(certPem), cert(caPem)))
        val any = object : X509TrustManager {
            override fun checkClientTrusted(chain: Array<X509Certificate>, authType: String) {}
            override fun checkServerTrusted(chain: Array<X509Certificate>, authType: String) {}
            override fun getAcceptedIssuers(): Array<X509Certificate> = arrayOf()
        }
        return tls13().apply { init(keyManagers(ks), arrayOf<TrustManager>(any), random) }
    }

    /** The device id in a certificate, only when it's the one of its key (nobody, not even an admin, can take
     * another machine's name that way). */
    private fun nameOfKey(c: X509Certificate): String? =
        commonName(c)?.takeIf { it == sha256hex(c.publicKey.encoded).substring(0, 24) }

    /** The caller's device id, when the certificate it showed was signed by the network. */
    fun memberOf(s: SSLSocket, caPem: String): String? = try {
        val c = s.session.peerCertificates.firstOrNull() as? X509Certificate
        if (c == null) null else {
            c.verify(cert(caPem).publicKey)
            c.checkValidity()
            nameOfKey(c)
        }
    } catch (e: Exception) {
        null
    }

    /** Before joining: any certificate (its fingerprint goes into the join proof). */
    fun openContext(): SSLContext {
        val all = object : X509TrustManager {
            override fun checkClientTrusted(chain: Array<X509Certificate>, authType: String) {}
            override fun checkServerTrusted(chain: Array<X509Certificate>, authType: String) {}
            override fun getAcceptedIssuers(): Array<X509Certificate> = arrayOf()
        }
        return tls13().apply { init(null, arrayOf<TrustManager>(all), random) }
    }

    /** TLS 1.3 with AES-256-GCM only (set before the handshake). */
    fun tls13Only(s: SSLSocket) {
        s.enabledProtocols = arrayOf("TLSv1.3")
        s.enabledCipherSuites = arrayOf(AES256)
    }

    fun tls13Only(s: javax.net.ssl.SSLServerSocket) {
        s.enabledProtocols = arrayOf("TLSv1.3")
        s.enabledCipherSuites = arrayOf(AES256)
    }

    /** After the handshake: refuses a connection that isn't AES-256. */
    fun checkAes256(s: SSLSocket) {
        if (s.session.cipherSuite != AES256) {
            try { s.close() } catch (e: Exception) {}
            throw java.io.IOException("That connection isn't AES-256 encrypted (${s.session.cipherSuite}).")
        }
    }

    fun peerDevice(s: SSLSocket): String? = try {
        (s.session.peerCertificates.firstOrNull() as? X509Certificate)?.let { nameOfKey(it) }
    } catch (e: Exception) {
        null
    }

    fun peerFingerprint(s: SSLSocket): String = sha256hex(s.session.peerCertificates[0].encoded)
}
