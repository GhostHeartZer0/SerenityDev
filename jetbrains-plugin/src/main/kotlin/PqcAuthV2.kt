package com.serenitydev

import com.intellij.credentialStore.CredentialAttributes
import com.intellij.credentialStore.generateServiceName
import com.intellij.ide.passwordSafe.PasswordSafe
import com.intellij.openapi.application.ApplicationManager
import org.bouncycastle.crypto.generators.Ed25519KeyPairGenerator
import org.bouncycastle.crypto.generators.MLDSAKeyPairGenerator
import org.bouncycastle.crypto.generators.MLKEMKeyPairGenerator
import org.bouncycastle.crypto.generators.X25519KeyPairGenerator
import org.bouncycastle.crypto.params.Ed25519KeyGenerationParameters
import org.bouncycastle.crypto.params.Ed25519PrivateKeyParameters
import org.bouncycastle.crypto.params.Ed25519PublicKeyParameters
import org.bouncycastle.crypto.params.MLDSAKeyGenerationParameters
import org.bouncycastle.crypto.params.MLDSAParameters
import org.bouncycastle.crypto.params.MLDSAPrivateKeyParameters
import org.bouncycastle.crypto.params.MLDSAPublicKeyParameters
import org.bouncycastle.crypto.params.MLKEMKeyGenerationParameters
import org.bouncycastle.crypto.params.MLKEMParameters
import org.bouncycastle.crypto.params.MLKEMPrivateKeyParameters
import org.bouncycastle.crypto.params.ParametersWithContext
import org.bouncycastle.crypto.params.X25519KeyGenerationParameters
import org.bouncycastle.crypto.params.X25519PrivateKeyParameters
import org.bouncycastle.crypto.signers.Ed25519Signer
import org.bouncycastle.crypto.signers.MLDSASigner
import java.io.ByteArrayOutputStream
import java.nio.file.Files
import java.nio.file.Path
import java.nio.file.Paths
import java.nio.file.attribute.AclEntry
import java.nio.file.attribute.AclEntryPermission
import java.nio.file.attribute.AclEntryType
import java.nio.file.attribute.AclFileAttributeView
import java.nio.file.attribute.PosixFilePermissions
import java.security.MessageDigest
import java.security.SecureRandom
import java.time.Instant
import java.util.Base64

object PqcAuthV2 {
    const val CTX_ENVELOPE = "SERENITY-SIG-V2-ENVELOPE"
    const val CTX_HANDSHAKE = "SERENITY-SIG-V2-HANDSHAKE"
    const val CTX_AUTH = "SERENITY-SIG-V2-AUTH"
    const val CTX_MANIFEST = "SERENITY-SIG-V2-MANIFEST"
    const val CTX_ARTIFACT = "SERENITY-SIG-V2-ARTIFACT"

    const val X25519_PK_LEN = 32
    const val MLKEM768_PK_LEN = 1184
    const val ED25519_PK_LEN = 32
    const val MLDSA65_PK_LEN = 1952
    const val PUBLIC_IDENTITY_LEN = X25519_PK_LEN + MLKEM768_PK_LEN + ED25519_PK_LEN + MLDSA65_PK_LEN // 3200

    const val X25519_SK_LEN = 32
    const val MLKEM768_SEED_LEN = 64
    const val ED25519_SK_LEN = 32
    const val MLDSA65_SEED_LEN = 32
    const val PRIVATE_IDENTITY_LEN = X25519_SK_LEN + MLKEM768_SEED_LEN + ED25519_SK_LEN + MLDSA65_SEED_LEN // 160

    const val ED25519_SIG_LEN = 64
    const val MLDSA65_SIG_LEN = 3309
    const val HYBRID_SIG_LEN = ED25519_SIG_LEN + MLDSA65_SIG_LEN // 3373

    private val FP_PREFIX = "SERENITY-FP-V2\u0000".toByteArray(Charsets.US_ASCII)
    private val ID_PREFIX = "SERENITY-ID-V2\u0000".toByteArray(Charsets.US_ASCII)
    private val HYBRID_SIG_PREFIX = "SERENITY-HYBRID-SIG-V2\u0000".toByteArray(Charsets.US_ASCII)

    private val CREDENTIAL_ATTRIBUTES = CredentialAttributes(
        generateServiceName("SerenityDev", "pqc-identity-v2")
    )
    private val secureRandom = SecureRandom()

    fun b64uEncode(data: ByteArray): String =
        Base64.getUrlEncoder().withoutPadding().encodeToString(data)

    fun b64uDecode(encoded: String): ByteArray =
        Base64.getUrlDecoder().decode(encoded.trim())

    fun sha256(vararg parts: ByteArray): ByteArray {
        val md = MessageDigest.getInstance("SHA-256")
        for (p in parts) md.update(p)
        return md.digest()
    }

    fun toHex(bytes: ByteArray): String =
        bytes.joinToString("") { "%02x".format(it) }

    fun fromHex(hex: String): ByteArray {
        val clean = hex.trim()
        require(clean.length % 2 == 0) { "Invalid hex length: ${clean.length}" }
        return ByteArray(clean.length / 2) { i ->
            clean.substring(i * 2, i * 2 + 2).toInt(16).toByte()
        }
    }

    data class IdentityPublicV2(
        val kemX25519Pk: ByteArray,
        val kemMlkem768Pk: ByteArray,
        val sigEd25519Pk: ByteArray,
        val sigMldsa65Pk: ByteArray
    ) {
        init {
            require(kemX25519Pk.size == X25519_PK_LEN) { "kemX25519Pk must be $X25519_PK_LEN bytes" }
            require(kemMlkem768Pk.size == MLKEM768_PK_LEN) { "kemMlkem768Pk must be $MLKEM768_PK_LEN bytes" }
            require(sigEd25519Pk.size == ED25519_PK_LEN) { "sigEd25519Pk must be $ED25519_PK_LEN bytes" }
            require(sigMldsa65Pk.size == MLDSA65_PK_LEN) { "sigMldsa65Pk must be $MLDSA65_PK_LEN bytes" }
        }

        fun toBytes(): ByteArray = ByteArrayOutputStream(PUBLIC_IDENTITY_LEN).apply {
            write(kemX25519Pk)
            write(kemMlkem768Pk)
            write(sigEd25519Pk)
            write(sigMldsa65Pk)
        }.toByteArray()

        fun fpV2(): String = toHex(sha256(FP_PREFIX, toBytes())).substring(0, 32)

        fun pkBind(): ByteArray = sha256(ID_PREFIX, sigEd25519Pk, sigMldsa65Pk)

        override fun equals(other: Any?): Boolean {
            if (this === other) return true
            if (other !is IdentityPublicV2) return false
            return kemX25519Pk.contentEquals(other.kemX25519Pk) &&
                kemMlkem768Pk.contentEquals(other.kemMlkem768Pk) &&
                sigEd25519Pk.contentEquals(other.sigEd25519Pk) &&
                sigMldsa65Pk.contentEquals(other.sigMldsa65Pk)
        }

        override fun hashCode(): Int = fpV2().hashCode()

        companion object {
            fun fromBytes(raw: ByteArray): IdentityPublicV2 {
                require(raw.size == PUBLIC_IDENTITY_LEN) {
                    "IdentityPublicV2 must be $PUBLIC_IDENTITY_LEN bytes, got ${raw.size}"
                }
                var off = 0
                val x = raw.copyOfRange(off, off + X25519_PK_LEN); off += X25519_PK_LEN
                val kem = raw.copyOfRange(off, off + MLKEM768_PK_LEN); off += MLKEM768_PK_LEN
                val ed = raw.copyOfRange(off, off + ED25519_PK_LEN); off += ED25519_PK_LEN
                val dsa = raw.copyOfRange(off, off + MLDSA65_PK_LEN)
                return IdentityPublicV2(x, kem, ed, dsa)
            }
        }
    }

    data class IdentityPrivateV2(
        val kemX25519Sk: ByteArray,
        val kemMlkem768Seed: ByteArray,
        val sigEd25519Sk: ByteArray,
        val sigMldsa65Seed: ByteArray
    ) {
        init {
            require(kemX25519Sk.size == X25519_SK_LEN) { "kemX25519Sk must be $X25519_SK_LEN bytes" }
            require(kemMlkem768Seed.size == MLKEM768_SEED_LEN) { "kemMlkem768Seed must be $MLKEM768_SEED_LEN bytes" }
            require(sigEd25519Sk.size == ED25519_SK_LEN) { "sigEd25519Sk must be $ED25519_SK_LEN bytes" }
            require(sigMldsa65Seed.size == MLDSA65_SEED_LEN) { "sigMldsa65Seed must be $MLDSA65_SEED_LEN bytes" }
        }

        val publicIdentity: IdentityPublicV2 by lazy {
            val xPk = X25519PrivateKeyParameters(kemX25519Sk, 0).generatePublicKey().encoded
            val kemPk = MLKEMPrivateKeyParameters(MLKEMParameters.ml_kem_768, kemMlkem768Seed).publicKey
            val edPk = Ed25519PrivateKeyParameters(sigEd25519Sk, 0).generatePublicKey().encoded
            val dsaPk = MLDSAPrivateKeyParameters(MLDSAParameters.ml_dsa_65, sigMldsa65Seed).publicKey
            IdentityPublicV2(xPk, kemPk, edPk, dsaPk)
        }

        fun toBytes(): ByteArray = ByteArrayOutputStream(PRIVATE_IDENTITY_LEN).apply {
            write(kemX25519Sk)
            write(kemMlkem768Seed)
            write(sigEd25519Sk)
            write(sigMldsa65Seed)
        }.toByteArray()

        override fun equals(other: Any?): Boolean {
            if (this === other) return true
            if (other !is IdentityPrivateV2) return false
            return kemX25519Sk.contentEquals(other.kemX25519Sk) &&
                kemMlkem768Seed.contentEquals(other.kemMlkem768Seed) &&
                sigEd25519Sk.contentEquals(other.sigEd25519Sk) &&
                sigMldsa65Seed.contentEquals(other.sigMldsa65Seed)
        }

        override fun hashCode(): Int = publicIdentity.hashCode()

        companion object {
            fun fromBytes(raw: ByteArray): IdentityPrivateV2 {
                require(raw.size == PRIVATE_IDENTITY_LEN) {
                    "IdentityPrivateV2 must be $PRIVATE_IDENTITY_LEN bytes, got ${raw.size}"
                }
                var off = 0
                val x = raw.copyOfRange(off, off + X25519_SK_LEN); off += X25519_SK_LEN
                val kem = raw.copyOfRange(off, off + MLKEM768_SEED_LEN); off += MLKEM768_SEED_LEN
                val ed = raw.copyOfRange(off, off + ED25519_SK_LEN); off += ED25519_SK_LEN
                val dsa = raw.copyOfRange(off, off + MLDSA65_SEED_LEN)
                return IdentityPrivateV2(x, kem, ed, dsa)
            }

            fun generate(random: SecureRandom = secureRandom): IdentityPrivateV2 {
                val xGen = X25519KeyPairGenerator().apply { init(X25519KeyGenerationParameters(random)) }
                val xSk = (xGen.generateKeyPair().private as X25519PrivateKeyParameters).encoded

                val kemGen = MLKEMKeyPairGenerator().apply {
                    init(MLKEMKeyGenerationParameters(random, MLKEMParameters.ml_kem_768))
                }
                val kemSeed = (kemGen.generateKeyPair().private as MLKEMPrivateKeyParameters).seed

                val edGen = Ed25519KeyPairGenerator().apply { init(Ed25519KeyGenerationParameters(random)) }
                val edSk = (edGen.generateKeyPair().private as Ed25519PrivateKeyParameters).encoded

                val dsaGen = MLDSAKeyPairGenerator().apply {
                    init(MLDSAKeyGenerationParameters(random, MLDSAParameters.ml_dsa_65))
                }
                val dsaSeed = (dsaGen.generateKeyPair().private as MLDSAPrivateKeyParameters).seed

                return IdentityPrivateV2(xSk, kemSeed, edSk, dsaSeed)
            }
        }
    }

    private fun validateContext(ctx: String): ByteArray {
        require(ctx.isNotEmpty() && ctx.length <= 255) { "ctx length must be 1..255" }
        val bytes = ctx.toByteArray(Charsets.US_ASCII)
        require(bytes.size == ctx.length && ctx.all { it.code in 0..127 }) { "ctx must be ASCII" }
        return bytes
    }

    private fun buildHybridMessage(pub: IdentityPublicV2, ctxBytes: ByteArray, payload: ByteArray): ByteArray {
        val payloadHash = sha256(payload)
        return ByteArrayOutputStream(HYBRID_SIG_PREFIX.size + 1 + ctxBytes.size + 32 + 32).apply {
            write(HYBRID_SIG_PREFIX)
            write(ctxBytes.size)
            write(ctxBytes)
            write(pub.pkBind())
            write(payloadHash)
        }.toByteArray()
    }

    fun hybridSign(priv: IdentityPrivateV2, ctx: String, payload: ByteArray): ByteArray {
        val ctxBytes = validateContext(ctx)
        val pub = priv.publicIdentity
        val mHybrid = buildHybridMessage(pub, ctxBytes, payload)

        val edSigner = Ed25519Signer()
        edSigner.init(true, Ed25519PrivateKeyParameters(priv.sigEd25519Sk, 0))
        edSigner.update(mHybrid, 0, mHybrid.size)
        val edSig = edSigner.generateSignature()

        val mlParams = MLDSAPrivateKeyParameters(MLDSAParameters.ml_dsa_65, priv.sigMldsa65Seed)
        val mlSigner = MLDSASigner()
        mlSigner.init(true, ParametersWithContext(mlParams, ctxBytes))
        mlSigner.update(mHybrid, 0, mHybrid.size)
        val mlSig = mlSigner.generateSignature()

        return ByteArrayOutputStream(HYBRID_SIG_LEN).apply {
            write(edSig)
            write(mlSig)
        }.toByteArray()
    }

    fun hybridVerify(pub: IdentityPublicV2, ctx: String, payload: ByteArray, sigV2: ByteArray): Boolean {
        if (sigV2.size != HYBRID_SIG_LEN || ctx.isEmpty() || ctx.length > 255) return false
        return try {
            val ctxBytes = validateContext(ctx)
            val mHybrid = buildHybridMessage(pub, ctxBytes, payload)
            val edSig = sigV2.copyOfRange(0, ED25519_SIG_LEN)
            val mlSig = sigV2.copyOfRange(ED25519_SIG_LEN, HYBRID_SIG_LEN)

            val edVerifier = Ed25519Signer()
            edVerifier.init(false, Ed25519PublicKeyParameters(pub.sigEd25519Pk, 0))
            edVerifier.update(mHybrid, 0, mHybrid.size)
            if (!edVerifier.verifySignature(edSig)) return false

            val mlVerifier = MLDSASigner()
            val mlPub = MLDSAPublicKeyParameters(MLDSAParameters.ml_dsa_65, pub.sigMldsa65Pk)
            mlVerifier.init(false, ParametersWithContext(mlPub, ctxBytes))
            mlVerifier.update(mHybrid, 0, mHybrid.size)
            mlVerifier.verifySignature(mlSig)
        } catch (_: Exception) {
            false
        }
    }

    fun randomNonceHex(): String {
        val bytes = ByteArray(16)
        secureRandom.nextBytes(bytes)
        return toHex(bytes)
    }

    fun buildAuthV2SigningPayload(
        method: String,
        path: String,
        timestamp: Long,
        nonce: String,
        body: ByteArray = ByteArray(0)
    ): ByteArray {
        val bodyHashHex = toHex(sha256(body))
        return "${method.uppercase()}\n$path\n$timestamp\n$nonce\n$bodyHashHex".toByteArray(Charsets.UTF_8)
    }

    fun signHttpRequestV2(
        priv: IdentityPrivateV2,
        method: String,
        path: String,
        body: ByteArray = ByteArray(0),
        timestamp: Long = Instant.now().epochSecond,
        nonce: String = randomNonceHex()
    ): Map<String, String> {
        val payload = buildAuthV2SigningPayload(method, path, timestamp, nonce, body)
        val sigV2 = hybridSign(priv, CTX_AUTH, payload)
        return mapOf(
            "X-PQC-Sig-V2" to b64uEncode(sigV2),
            "X-PQC-Key-ID" to priv.publicIdentity.fpV2(),
            "X-PQC-Timestamp" to timestamp.toString(),
            "X-PQC-Nonce" to nonce
        )
    }

    fun defaultKeyFilePath(): Path =
        Paths.get(System.getProperty("user.home"), ".serenitydev", "pqc_identity_v2.key")

    @Synchronized
    fun loadOrCreateIdentity(fallbackPath: Path = defaultKeyFilePath()): IdentityPrivateV2 {
        val app = try {
            ApplicationManager.getApplication()
        } catch (_: Throwable) {
            null
        }
        if (app != null) {
            try {
                val safe = PasswordSafe.instance
                val existing = safe.getPassword(CREDENTIAL_ATTRIBUTES)
                if (!existing.isNullOrBlank()) {
                    return IdentityPrivateV2.fromBytes(b64uDecode(existing))
                }
                val created = IdentityPrivateV2.generate()
                safe.setPassword(CREDENTIAL_ATTRIBUTES, b64uEncode(created.toBytes()))
                return created
            } catch (_: Throwable) {
                // Fall back to restricted user-scoped key file if PasswordSafe is unavailable
            }
        }

        if (Files.exists(fallbackPath)) {
            val raw = Files.readString(fallbackPath, Charsets.UTF_8)
            return IdentityPrivateV2.fromBytes(b64uDecode(raw))
        }
        val created = IdentityPrivateV2.generate()
        saveRestrictedKeyFile(fallbackPath, b64uEncode(created.toBytes()))
        return created
    }

    private fun saveRestrictedKeyFile(path: Path, encodedSeed: String) {
        path.parent?.let { Files.createDirectories(it) }
        Files.writeString(path, encodedSeed, Charsets.UTF_8)
        restrictToCurrentUser(path)
    }

    private fun restrictToCurrentUser(path: Path) {
        try {
            val aclView = Files.getFileAttributeView(path, AclFileAttributeView::class.java)
            if (aclView != null) {
                val owner = Files.getOwner(path)
                val entry = AclEntry.newBuilder()
                    .setType(AclEntryType.ALLOW)
                    .setPrincipal(owner)
                    .setPermissions(AclEntryPermission.values().toSet())
                    .build()
                aclView.acl = listOf(entry)
                return
            }
        } catch (_: Throwable) {
        }
        try {
            Files.setPosixFilePermissions(path, PosixFilePermissions.fromString("rw-------"))
        } catch (_: Throwable) {
        }
    }
}
