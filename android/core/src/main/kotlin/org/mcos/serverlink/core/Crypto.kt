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

    fun adminProof(code: String, fingerprint: String, nonce: String, certPem: String) =
        hmac(code, "admin", fingerprint, nonce, sha256hex(certPem.toByteArray()))

    fun nonce(): String = ByteArray(16).also { random.nextBytes(it) }.joinToString("") { "%02x".format(it) }

    // ---------------------------------------------------------------- TLS

    private fun tls13(): SSLContext = try { SSLContext.getInstance("TLSv1.3") } catch (e: Exception) { SSLContext.getInstance("TLS") }

    /** Both sides show the network's certificates (talking to members, and answering them). */
    fun memberContext(certPem: String, keyPem: String, caPem: String): SSLContext {
        val ks = KeyStore.getInstance(KeyStore.getDefaultType()).apply { load(null, null) }
        ks.setKeyEntry("me", privateKey(keyPem), CharArray(0), arrayOf(cert(certPem), cert(caPem)))
        val kmf = KeyManagerFactory.getInstance(KeyManagerFactory.getDefaultAlgorithm()).apply { init(ks, CharArray(0)) }
        val ts = KeyStore.getInstance(KeyStore.getDefaultType()).apply { load(null, null); setCertificateEntry("ca", cert(caPem)) }
        val tmf = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm()).apply { init(ts) }
        return tls13().apply { init(kmf.keyManagers, tmf.trustManagers, random) }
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

    fun tls13Only(s: SSLSocket) {
        if (s.supportedProtocols.contains("TLSv1.3")) s.enabledProtocols = arrayOf("TLSv1.3")
    }

    fun peerDevice(s: SSLSocket): String? = try {
        (s.session.peerCertificates.firstOrNull() as? X509Certificate)?.let { commonName(it) }
    } catch (e: Exception) {
        null
    }

    fun peerFingerprint(s: SSLSocket): String = sha256hex(s.session.peerCertificates[0].encoded)
}
