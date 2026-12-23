package com.domovoi.app.away

import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest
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

    private fun hex(s: String): ByteArray = ByteArray(s.length / 2) { s.substring(2 * it, 2 * it + 2).toInt(16).toByte() }
    private fun hexOf(b: ByteArray): String = b.joinToString("") { "%02x".format(it) }
    private fun JSONObject.h(k: String): ByteArray = hex(getString(k))
    private fun JSONArray.objects(): List<JSONObject> = (0 until length()).map { getJSONObject(it) }

    /** SHA-256 of the libdomovoi_tor.so this process mapped (from /proc/self/maps). */
    private fun reportLibrary() {
        val line = File("/proc/self/maps").readLines().firstOrNull { it.contains("libdomovoi_tor.so") }
        check(line != null, "libdomovoi_tor.so is not mapped")
        val path = line!!.substring(line.indexOf('/').coerceAtLeast(0)).trim()
        if (path.endsWith(".apk")) {
            val offset = line.trim().split(Regex("\\s+")).getOrElse(2) { "?" }
            println("libdomovoi_tor.so sha256: unavailable, mapped from inside the apk $path at map offset 0x$offset")
            return
        }
        val md = MessageDigest.getInstance("SHA-256")
        File(path).inputStream().use { ins ->
            val buf = ByteArray(65536)
            while (true) {
                val n = ins.read(buf)
                if (n < 0) break
                md.update(buf, 0, n)
            }
        }
        println("libdomovoi_tor.so sha256: ${hexOf(md.digest())} ($path)")
    }

    @JvmStatic fun main(args: Array<String>) {
        // The production backend, taken before FakeHouse swaps in the JVM one.
        val native = HybridKem.backend
        check(native.javaClass.name.endsWith("Native"), "the backend is not the native one: ${native.javaClass.name}")
        check(args.size >= 2, "usage: HybridKemEmulatorMain mlkem768_vectors.json pq_hybrid.json")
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
        // 4. Known-answer vectors through the JNI calls.
        val kat = JSONObject(File(args[0]).readText())
        val hyb = JSONObject(File(args[1]).readText())

        // a. Encapsulation with the vector's randomness m: ct and secret are the vector's c and k.
        val encaps = kat.getJSONArray("encaps").objects()
        val unlucky = kat.getJSONObject("cctv_unlucky")
        // An emptied list must not pass as "ok" (the counts the files hold today).
        check(encaps.size >= 5, "mlkem768_vectors.json: expected at least 5 encaps vectors, found ${encaps.size}")
        for ((i, t) in (encaps + unlucky).withIndex()) {
            val ctV = ByteArray(AwayWire.CT_SIZE)
            val ssV = ByteArray(32)
            val rc = HybridKem.nativeEncapsulate(t.h("ek"), t.h("m"), ctV, ssV)
            check(rc == 0, "KAT encaps #$i: native encapsulate returned $rc")
            check(ctV.contentEquals(t.h("c")), "KAT encaps #$i: ciphertext differs from the vector's c")
            check(ssV.contentEquals(t.h("k")), "KAT encaps #$i: secret differs from the vector's k")
        }
        println("4 ok: ${encaps.size} encaps + 1 cctv_unlucky vectors (native encapsulate with the vector's m gives its c and k)")

        // b. The encapsulation-key check: each ek_check vector by its own "valid"; every cctv_modulus key is refused.
        val checks = kat.getJSONArray("ek_check").objects()
        check(checks.size >= 10, "mlkem768_vectors.json: expected at least 10 ek_check vectors, found ${checks.size}")
        check(checks.any { it.getBoolean("valid") } && checks.any { !it.getBoolean("valid") }, "ek_check: needs both valid and invalid vectors")
        for ((i, t) in checks.withIndex()) {
            val rc = HybridKem.nativeValidateEk(t.h("ek"))
            check((rc == 0) == t.getBoolean("valid"), "KAT ek_check #$i (tcId ${t.getInt("tcId")}): validate returned $rc, vector says valid=${t.getBoolean("valid")}")
        }
        val modulus = kat.getJSONArray("cctv_modulus")
        check(modulus.length() >= 26, "mlkem768_vectors.json: expected at least 26 cctv_modulus keys, found ${modulus.length()}")
        for (i in 0 until modulus.length()) {
            check(HybridKem.nativeValidateEk(hex(modulus.getString(i))) != 0, "KAT cctv_modulus #$i: an out-of-range key was accepted")
        }
        println("5 ok: ${checks.size} ek_check vectors (${checks.count { it.getBoolean("valid") }} valid, ${checks.count { !it.getBoolean("valid") }} invalid) + ${modulus.length()} cctv_modulus keys refused")

        // c. The combiner vectors (pq_hybrid.json), through the library's own nativeCombine.
        val combiner = hyb.getJSONArray("combiner").objects()
        check(combiner.size == 3, "pq_hybrid.json: expected 3 combiner vectors, found ${combiner.size}")
        for (t in combiner) {
            val label = t.getString("label")
            val i2r = ByteArray(32)
            val r2i = ByteArray(32)
            val hPq = ByteArray(32)
            val rc = HybridKem.nativeCombine(t.h("ss_kem"), t.h("ck"), t.h("h"), label, t.h("ek"), t.h("ct"), i2r, r2i, hPq)
            check(rc == 0, "combiner $label: nativeCombine returned $rc")
            check(i2r.contentEquals(t.h("k_i2r")), "combiner $label: k_i2r differs")
            check(r2i.contentEquals(t.h("k_r2i")), "combiner $label: k_r2i differs")
            check(hPq.contentEquals(t.h("h_pq")), "combiner $label: h_pq differs")
        }
        println("6 ok: ${combiner.size} combiner vectors (nativeCombine gives k_i2r, k_r2i and h_pq)")

        // d. A tampered ciphertext: refused, or implicit rejection's different (pseudo-random) secret.
        val ekT = ByteArray(AwayWire.EK_SIZE)
        val hT = HybridKem.nativeKeygen(ekT)
        check(hT > 0, "keygen for the tamper check $hT")
        val (ctT, ssTrue) = TestKem.encapsulate(ekT)
        val tampered = ctT.copyOf().also { it[100] = (it[100].toInt() xor 0x01).toByte() }
        val ssT = ByteArray(32)
        val rcT = HybridKem.nativeDecapsulate(hT, tampered, ssT)
        check(rcT != 0 || !ssT.contentEquals(ssTrue), "a tampered ciphertext decapsulated to the true secret")
        println("7 ok: tampered ciphertext " + (if (rcT != 0) "refused ($rcT)" else "gave a different secret (implicit rejection)"))

        reportLibrary()
        println("{\"ok\":true}")
        System.exit(0)
    }
}
