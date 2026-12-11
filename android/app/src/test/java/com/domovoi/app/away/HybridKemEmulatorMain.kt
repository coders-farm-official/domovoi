package com.domovoi.app.away

import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import java.util.Base64

/**
 * The real JNI ML-KEM path, run on an Android emulator (android/scripts/
 * hybrid-kem-emulator.sh, with app_process, as native/domovoi-calls/tests/
 * emulator.sh does for the calls library). Not a unit test: the phone's
 * libdomovoi_tor.so can't load on a JVM, so JUnit never runs this.
 *
 *  1. [HybridKem]'s JNI keygen gives a handle and `ek`; Bouncy Castle (an
 *     independent implementation, from the APK) encapsulates to it; JNI
 *     decapsulate gives the same secret. The library's own encapsulate
 *     agrees too.
 *  2. A handle is used up by decapsulate (a second one, or a free, is
 *     refused or harmless); a wrong-size ciphertext uses it up as well.
 *  3. One whole DAC2 handshake through the app's real [KemBackend] (the
 *     native one), against [FakeHouse], then requests across rekeys.
 */
object HybridKemEmulatorMain {
    private fun check(ok: Boolean, what: String) {
        if (!ok) {
            println("{\"error\":\"$what\"}")
            System.exit(1)
        }
    }

    @JvmStatic fun main(args: Array<String>) {
        // The production backend, taken before FakeHouse swaps in the JVM one.
        val native = HybridKem.backend
        check(native.javaClass.name.endsWith("Native"), "the backend is not the native one: ${native.javaClass.name}")
        println("abi: ${android.os.Build.SUPPORTED_ABIS.joinToString()}  model: ${android.os.Build.MODEL}  sdk: ${android.os.Build.VERSION.SDK_INT}")

        // 1. keygen → BC encapsulate → JNI decapsulate.
        val ek = ByteArray(AwayWire.EK_SIZE)
        val h = HybridKem.nativeKeygen(ek)
        check(h > 0, "keygen $h")
        val (ct, ssBc) = TestKem.encapsulate(ek)
        val ss = ByteArray(32)
        check(HybridKem.nativeDecapsulate(h, ct, ss) == 0, "decapsulate")
        check(ss.contentEquals(ssBc), "the JNI secret differs from Bouncy Castle's")
        // The library's own encapsulate (random) to a second key.
        val ek2 = ByteArray(AwayWire.EK_SIZE)
        val h2 = HybridKem.nativeKeygen(ek2)
        val ct2 = ByteArray(AwayWire.CT_SIZE)
        val ssN = ByteArray(32)
        check(HybridKem.nativeEncapsulate(ek2, null, ct2, ssN) == 0, "native encapsulate")
        val ssN2 = ByteArray(32)
        check(HybridKem.nativeDecapsulate(h2, ct2, ssN2) == 0 && ssN.contentEquals(ssN2), "native encapsulate/decapsulate disagree")
        // A key that fails FIPS 203's check is refused.
        val bad = ek.copyOf().also { it[0] = 0xFF.toByte(); it[1] = 0xFF.toByte() }
        check(HybridKem.nativeValidateEk(bad) != 0, "an invalid ek was accepted")
        check(HybridKem.nativeValidateEk(ek) == 0, "a valid ek was refused")
        println("1 ok: JNI keygen, BC encapsulate, JNI decapsulate agree")

        // 2. A handle works once.
        check(HybridKem.nativeDecapsulate(h, ct, ss) == -8, "a used handle decapsulated again")
        HybridKem.nativeFree(h) // harmless
        HybridKem.nativeFree(123456789L) // never issued: harmless
        check(HybridKem.nativeDecapsulate(0L, ct, ss) == -8, "handle 0")
        val h3 = HybridKem.nativeKeygen(ByteArray(AwayWire.EK_SIZE))
        HybridKem.nativeFree(h3)
        check(HybridKem.nativeDecapsulate(h3, ct, ss) == -8, "a freed handle decapsulated")
        val h4 = HybridKem.nativeKeygen(ByteArray(AwayWire.EK_SIZE))
        check(HybridKem.nativeDecapsulate(h4, ByteArray(10), ss) != 0, "a short ct was accepted")
        check(HybridKem.nativeDecapsulate(h4, ct, ss) == -8, "a handle survived a refused decapsulation")
        println("2 ok: handles are used up by decapsulate; free and reuse are refused or harmless")

        // 3. A whole DAC2 handshake, and requests, through the native backend.
        val phone = Curve25519.newPrivate()
        FakeHouse { c ->
            while (true) {
                val m = c.next(10_000) ?: return@FakeHouse
                if (m.kind == AwayWire.REQ) c.send(AwayWire.RESP, m.req, "{\"threads\":[]}")
            }
        }.use { house ->
            HybridKem.useBackendForTests(native) // FakeHouse installed the JVM one for sessions; this run uses the real one
            check(HybridKem.backend === native, "backend")
            val e = AwayEnrolment(
                torPrivate = Base64.getEncoder().encodeToString(Curve25519.newPrivate()),
                noisePrivate = Base64.getEncoder().encodeToString(phone),
                onion = "a".repeat(56) + ".onion", port = 80, houseNoisePub = AwayKeys.b64url(house.housePublic), proto = 2,
            )
            runBlocking {
                val conn = AwayDial.dial({ house.stream() }, e, "1.6.0", pinned = true, kem = native, rekeyFrames = 4)
                check(conn.hybrid, "not a hybrid connection")
                check(house.dac2Handshakes.get() == 1 && house.dac1Attempts.get() == 0, "house counts")
                repeat(12) {
                    withTimeout(10_000) { conn.exchange(AwayWire.list()) { r -> r.receive() as HouseReply.Resp } }
                }
                conn.close()
            }
        }
        println("3 ok: a real DAC2 handshake and 12 requests across rekeys, ML-KEM by the native library")
        println("{\"ok\":true}")
        System.exit(0)
    }
}
