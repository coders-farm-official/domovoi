package com.domovoi.app.away

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.File

/**
 * The shared hybrid vectors (domovoi/tests/vectors/pq_hybrid.json, made by
 * scripts/dev/gen_pq_vectors.py from the house's own code), reproduced
 * byte for byte by this app's code: the combiner, and the whole "away
 * (DAC2)" handshake through [AwayConnection.hybridHandshake], the phone's
 * real handshake code with fixed keys.
 *
 * ML-KEM here is Bouncy Castle ([TestKem]), not the phone's libcrux: the
 * library is an Android binary a JVM can't load. That the vectors' ek, ct
 * and secret come out equal is also a cross-check of BC against libcrux's
 * published vectors; the JNI calls themselves are checked for presence in
 * the shipped library (NativeTorLibraryTest) and run only on a phone.
 */
class AwayHybridVectorTest {
    private fun hex(s: String) = s.chunked(2).map { it.toInt(16).toByte() }.toByteArray()
    private fun JsonObject.h(k: String) = hex(getValue(k).jsonPrimitive.content)

    private val doc: JsonObject by lazy {
        val repo = File(System.getProperty("domovoi.repo.dir") ?: error("domovoi.repo.dir is not set"))
        Json.parseToJsonElement(File(repo, "domovoi/tests/vectors/pq_hybrid.json").readText()).jsonObject
    }

    private val away: JsonObject by lazy {
        doc["handshakes"]!!.jsonArray.map { it.jsonObject }.single { it["name"]!!.jsonPrimitive.content == "away (DAC2)" }
    }

    @Test fun theCombinerMatchesEveryVector() {
        val cases = doc["combiner"]!!.jsonArray.map { it.jsonObject }
        assertTrue(cases.size >= 3)
        for (c in cases) {
            val k = HybridCombiner.combine(c.h("ss_kem"), c.h("ck"), c.h("h"), c.h("ek"), c.h("ct"), c.getValue("label").jsonPrimitive.content)
            assertArrayEquals(c.getValue("label").jsonPrimitive.content, c.h("k_i2r"), k.kI2r)
            assertArrayEquals(c.h("k_r2i"), k.kR2i)
            assertArrayEquals(c.h("h_pq"), k.hPq)
        }
    }

    @Test fun theCombinerRefusesWhatItShould() {
        val c = doc["combiner"]!!.jsonArray[0].jsonObject
        fun combine(label: String = "away", ss: ByteArray = c.h("ss_kem"), ct: ByteArray = c.h("ct")) =
            runCatching { HybridCombiner.combine(ss, c.h("ck"), c.h("h"), c.h("ek"), ct, label) }
        assertTrue(combine(label = "nope").isFailure)
        assertTrue(combine(ss = ByteArray(31)).isFailure)
        assertTrue(combine(ct = ByteArray(10)).isFailure)
        assertTrue(combine().isSuccess)
    }

    @Test fun theNoiseRekeyMatches() {
        for (r in doc["rekey"]!!.jsonArray.map { it.jsonObject }) {
            val c = NoiseCipher(r.h("k"))
            c.rekey()
            // The new key is visible only through what it encrypts: compare with a cipher made from the vector's key.
            val want = NoiseCipher(r.h("rekeyed"))
            assertArrayEquals(want.encrypt(ByteArray(0), ByteArray(8)), c.encrypt(ByteArray(0), ByteArray(8)))
        }
    }

    @Test fun theWholeAwayHandshakeIsReproducedByteForByte() {
        val a = away
        // The ML-KEM key pair is the vector's (d || z), through the same seam the phone uses.
        val kem = TestKem(seed = a.h("mlkem_seed"))
        val msg2 = a.h("msg2")
        val wireIn = AwayWire.frame(msg2)
        val out = ByteArrayOutputStream()
        val stream = object : AwayStream {
            override val input = ByteArrayInputStream(wireIn)
            override val output = out
            override fun close() {}
        }
        val (transport, maxPicture) = AwayConnection.hybridHandshake(
            stream, a.h("initiator_static"), Curve25519.publicOf(a.h("responder_static")), "unused", kem,
            ephemeral = a.h("initiator_ephemeral"),
            // The vector's own hellos: opaque text, then (for the answerer) the ct.
            helloFor = { ek -> a.h("payload1") + byteArrayOf(1) + ek },
            splitHello2 = { p -> 7L to p.copyOfRange(p.size - AwayWire.CT_SIZE, p.size) },
            msg2Size = msg2.size,
        )
        assertEquals(7L, maxPicture)
        // What went on the wire: the preface and message 1, exactly the vector's.
        assertArrayEquals(AwayWire.PREFACE_PQ + AwayWire.frame(a.h("msg1")), out.toByteArray())
        // The ML-KEM key pair came from the seed: its ek is the vector's.
        assertEquals(1, kem.keygens)
        assertEquals("every ML-KEM handle freed", 0, kem.live)
        // The shared secret buffer was zeroed once the keys were made.
        assertTrue(kem.secrets.single().all { it == 0.toByte() })
        // Transport: the caller's frames, with its rekey after the first (the vector says when).
        assertEquals(1, a["rekey_after"]!!.jsonObject["i2r"]!!.jsonPrimitive.content.toInt())
        val i2r = a["frames_i2r"] as JsonArray
        i2r.forEachIndexed { n, f ->
            val fo = f.jsonObject
            assertArrayEquals("i2r $n", fo.h("cipher"), transport.encrypt(fo.h("plain")))
            if (n == 0) transport.rekeySend()
        }
        // The answerer's frames decrypt.
        for ((n, f) in (a["frames_r2i"] as JsonArray).withIndex()) {
            val fo = f.jsonObject
            assertArrayEquals("r2i $n", fo.h("plain"), transport.decrypt(fo.h("cipher")))
        }
        assertTrue(transport.hybrid)
    }

    @Test fun theVectorsEkIsWhatTheSeedMakes() {
        val a = away
        val ek = ByteArray(AwayWire.EK_SIZE)
        val kem = TestKem(seed = a.h("mlkem_seed"))
        val handle = kem.keygen(ek)
        assertArrayEquals(a.h("ek_sha256"), java.security.MessageDigest.getInstance("SHA-256").digest(ek))
        // The vector's ciphertext decapsulates to the vector's secret.
        val ss = ByteArray(32)
        kem.decapsulate(handle, a.h("ct"), ss)
        assertArrayEquals(a.h("ss_kem"), ss)
        // A handle works once.
        assertFalse(runCatching { kem.decapsulate(handle, a.h("ct"), ss) }.isSuccess)
    }
}
