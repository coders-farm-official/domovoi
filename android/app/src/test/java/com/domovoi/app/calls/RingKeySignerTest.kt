package com.domovoi.app.calls

import com.domovoi.app.net.Ed25519
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** R8-ANDROID-CALLS-1: the ring key signs with Bouncy Castle; the plain port only verifies. */
class RingKeySignerTest {
    private fun hex(s: String) = ByteArray(s.length / 2) { s.substring(it * 2, it * 2 + 2).toInt(16).toByte() }

    @Test fun theAppsOwnEd25519HasNoSigningHalf() {
        val names = Ed25519::class.java.declaredMethods.map { it.name }
        assertFalse("sign" in names)
        assertFalse(names.any { it.startsWith("publicKey") })
        assertTrue("verify" in names)
    }

    @Test fun rfc8032TestVectorOne() {
        val seed = hex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
        assertArrayEquals(hex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"), RingKeySigner.publicKey(seed))
        val sig = RingKeySigner.sign(seed, ByteArray(0))
        assertEquals(
            "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b",
            sig.joinToString("") { "%02x".format(it) },
        )
        assertTrue(Ed25519.verify(RingKeySigner.publicKey(seed), ByteArray(0), sig))
    }

    @Test fun theProofVerifiesWithTheHousesRoutine() {
        val seed = ByteArray(32) { it.toByte() }
        val msg = CallProof.message(CallProof.LISTEN_CONTEXT, "dev", "c".repeat(43), "SHA256:x")
        val sig = RingKeySigner.sign(seed, msg)
        assertTrue(Ed25519.verify(RingKeySigner.publicKey(seed), msg, sig))
    }
}
