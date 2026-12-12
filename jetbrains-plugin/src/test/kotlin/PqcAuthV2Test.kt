package com.serenitydev

import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.nio.file.Files
import java.nio.file.Path
import java.nio.file.Paths

class PqcAuthV2Test {
    private fun loadVectors(): JSONObject {
        val vectorPath: Path = Paths.get(
            System.getenv("PQC_VECTORS_PATH")
                ?: Paths.get("..", "Docs", "pqc_test_vectors.json").toString()
        )
        assertTrue("Test vectors not found at $vectorPath", Files.exists(vectorPath))
        return JSONObject(Files.readString(vectorPath, Charsets.UTF_8))
    }

    private fun loadIdentityFromVector(node: JSONObject): PqcAuthV2.IdentityPrivateV2 {
        val seeds = node.getJSONObject("private_seeds_hex")
        return PqcAuthV2.IdentityPrivateV2(
            kemX25519Sk = PqcAuthV2.fromHex(seeds.getString("kem_x25519_sk")),
            kemMlkem768Seed = PqcAuthV2.fromHex(seeds.getString("kem_mlkem768_seed")),
            sigEd25519Sk = PqcAuthV2.fromHex(seeds.getString("sig_ed25519_sk")),
            sigMldsa65Seed = PqcAuthV2.fromHex(seeds.getString("sig_mldsa65_seed"))
        )
    }

    @Test
    fun testIdentityV2MatchesReferenceVectors() {
        val vectors = loadVectors()
        val identities = vectors.getJSONObject("identity_v2")

        for (name in listOf("alice", "bob")) {
            val node = identities.getJSONObject(name)
            val priv = loadIdentityFromVector(node)
            val rawPriv = priv.toBytes()
            assertEquals(PqcAuthV2.PRIVATE_IDENTITY_LEN, rawPriv.size)
            assertEquals(priv, PqcAuthV2.IdentityPrivateV2.fromBytes(rawPriv))

            val pub = priv.publicIdentity
            val rawPub = pub.toBytes()
            assertEquals(PqcAuthV2.PUBLIC_IDENTITY_LEN, rawPub.size)
            assertEquals(pub, PqcAuthV2.IdentityPublicV2.fromBytes(rawPub))

            val pubJson = node.getJSONObject("public_b64u")
            assertArrayEquals(
                "$name kem_x25519_pk mismatch",
                PqcAuthV2.b64uDecode(pubJson.getString("kem_x25519_pk")),
                pub.kemX25519Pk
            )
            assertArrayEquals(
                "$name kem_mlkem768_pk mismatch",
                PqcAuthV2.b64uDecode(pubJson.getString("kem_mlkem768_pk")),
                pub.kemMlkem768Pk
            )
            assertArrayEquals(
                "$name sig_ed25519_pk mismatch",
                PqcAuthV2.b64uDecode(pubJson.getString("sig_ed25519_pk")),
                pub.sigEd25519Pk
            )
            assertArrayEquals(
                "$name sig_mldsa65_pk mismatch",
                PqcAuthV2.b64uDecode(pubJson.getString("sig_mldsa65_pk")),
                pub.sigMldsa65Pk
            )

            assertEquals("$name fp_v2 mismatch", node.getString("fp_v2"), pub.fpV2())
            assertEquals("$name pk_bind_hex mismatch", node.getString("pk_bind_hex"), PqcAuthV2.toHex(pub.pkBind()))
        }
    }

    @Test
    fun testHybridSigV2Matrix3x3AndNegativeCases() {
        val vectors = loadVectors()
        val aliceNode = vectors.getJSONObject("identity_v2").getJSONObject("alice")
        val alicePriv = loadIdentityFromVector(aliceNode)
        val alicePub = alicePriv.publicIdentity

        val hybridSig = vectors.getJSONObject("hybrid_sig_v2")
        assertEquals("alice", hybridSig.getString("signer"))

        val matrix = hybridSig.getJSONArray("matrix")
        assertEquals("Expected 9 matrix vectors (3x3)", 9, matrix.length())
        for (i in 0 until matrix.length()) {
            val entry = matrix.getJSONObject(i)
            val producer = entry.getString("producer")
            val ctx = entry.getString("ctx")
            val payload = PqcAuthV2.b64uDecode(entry.getString("payload_b64u"))
            val sig = PqcAuthV2.b64uDecode(entry.getString("sig_v2_b64u"))
            assertEquals(PqcAuthV2.HYBRID_SIG_LEN, sig.size)
            assertTrue(
                "Matrix vector #$i ($producer / $ctx) failed verification",
                PqcAuthV2.hybridVerify(alicePub, ctx, payload, sig)
            )

            val freshSig = PqcAuthV2.hybridSign(alicePriv, ctx, payload)
            assertEquals(PqcAuthV2.HYBRID_SIG_LEN, freshSig.size)
            assertTrue(
                "Freshly signed vector #$i ($ctx) failed verification",
                PqcAuthV2.hybridVerify(alicePub, ctx, payload, freshSig)
            )
        }

        val negatives = hybridSig.getJSONArray("negative_cases")
        assertEquals("Expected 4 negative cases", 4, negatives.length())
        for (i in 0 until negatives.length()) {
            val neg = negatives.getJSONObject(i)
            val name = neg.getString("name")
            val ctx = neg.getString("ctx")
            val payload = PqcAuthV2.b64uDecode(neg.getString("payload_b64u"))
            val sig = PqcAuthV2.b64uDecode(neg.getString("sig_v2_b64u"))
            assertFalse(
                "Negative case '$name' unexpectedly verified",
                PqcAuthV2.hybridVerify(alicePub, ctx, payload, sig)
            )
        }
    }

    @Test
    fun testSignHttpRequestV2HeaderContract() {
        val vectors = loadVectors()
        val alicePriv = loadIdentityFromVector(vectors.getJSONObject("identity_v2").getJSONObject("alice"))
        val alicePub = alicePriv.publicIdentity

        val body = """{"prompt":"hello","context":"","session_id":"s1"}""".toByteArray(Charsets.UTF_8)
        val ts = 1796544000L
        val nonce = "00112233445566778899aabbccddeeff"

        val headers = PqcAuthV2.signHttpRequestV2(
            priv = alicePriv,
            method = "post",
            path = "/ask",
            body = body,
            timestamp = ts,
            nonce = nonce
        )

        assertEquals(setOf("X-PQC-Sig-V2", "X-PQC-Key-ID", "X-PQC-Timestamp", "X-PQC-Nonce"), headers.keys)
        assertEquals(alicePub.fpV2(), headers["X-PQC-Key-ID"])
        assertEquals(ts.toString(), headers["X-PQC-Timestamp"])
        assertEquals(nonce, headers["X-PQC-Nonce"])

        val sigBytes = PqcAuthV2.b64uDecode(headers.getValue("X-PQC-Sig-V2"))
        assertEquals(PqcAuthV2.HYBRID_SIG_LEN, sigBytes.size)

        val expectedPayload = PqcAuthV2.buildAuthV2SigningPayload("POST", "/ask", ts, nonce, body)
        assertTrue(PqcAuthV2.hybridVerify(alicePub, PqcAuthV2.CTX_AUTH, expectedPayload, sigBytes))

        val tamperedPayload = PqcAuthV2.buildAuthV2SigningPayload("POST", "/ask", ts + 1, nonce, body)
        assertFalse(PqcAuthV2.hybridVerify(alicePub, PqcAuthV2.CTX_AUTH, tamperedPayload, sigBytes))
    }

    @Test
    fun testRestrictedKeyFilePersistence() {
        val tempDir = Files.createTempDirectory("serenity_pqc_test")
        try {
            val keyFile = tempDir.resolve("pqc_identity_v2.key")
            val created = PqcAuthV2.loadOrCreateIdentity(keyFile)
            assertTrue(Files.exists(keyFile))
            val reloaded = PqcAuthV2.loadOrCreateIdentity(keyFile)
            assertEquals(created, reloaded)
            assertEquals(created.publicIdentity.fpV2(), reloaded.publicIdentity.fpV2())
        } finally {
            tempDir.toFile().deleteRecursively()
        }
    }
}
