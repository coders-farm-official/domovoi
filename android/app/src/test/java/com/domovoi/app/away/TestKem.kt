package com.domovoi.app.away

import org.bouncycastle.crypto.generators.MLKEMKeyPairGenerator
import org.bouncycastle.crypto.kems.MLKEMExtractor
import org.bouncycastle.crypto.kems.MLKEMGenerator
import org.bouncycastle.crypto.params.MLKEMKeyGenerationParameters
import org.bouncycastle.crypto.params.MLKEMParameters
import org.bouncycastle.crypto.params.MLKEMPrivateKeyParameters
import org.bouncycastle.crypto.params.MLKEMPublicKeyParameters
import java.security.SecureRandom
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicLong

/**
 * ML-KEM-768 for the JVM tests, on Bouncy Castle (an implementation
 * independent of the phone's libcrux): the phone's libdomovoi_tor.so is an
 * Android binary a laptop's JVM can't load. It keeps private keys behind
 * handles exactly as the native library does (one use, then gone), counts
 * the live ones ([live]) so a test can say every path freed its handle, and
 * remembers the secret buffers it was given ([secrets]) so a test can say
 * they were zeroed.
 *
 * [seed]: FIPS 203's d || z (64 bytes) for a fixed key pair (the vectors);
 * null: random.
 */
class TestKem(private val seed: ByteArray? = null) : KemBackend {
    private val keys = ConcurrentHashMap<Long, MLKEMPrivateKeyParameters>()
    private val next = AtomicLong(1)
    val live: Int get() = keys.size
    val secrets = mutableListOf<ByteArray>()
    var keygens = 0

    /** Feeds BC's generator the bytes d then z. */
    private class Fixed(private val data: ByteArray) : SecureRandom() {
        private var at = 0
        override fun nextBytes(bytes: ByteArray) {
            System.arraycopy(data, at, bytes, 0, bytes.size)
            at += bytes.size
        }
    }

    override fun keygen(ekOut: ByteArray): Long {
        keygens++
        val gen = MLKEMKeyPairGenerator()
        gen.init(MLKEMKeyGenerationParameters(seed?.let { Fixed(it) } ?: SecureRandom(), MLKEMParameters.ml_kem_768))
        val pair = gen.generateKeyPair()
        val ek = (pair.public as MLKEMPublicKeyParameters).encoded
        System.arraycopy(ek, 0, ekOut, 0, ek.size)
        val h = next.getAndIncrement()
        keys[h] = pair.private as MLKEMPrivateKeyParameters
        return h
    }

    override fun decapsulate(handle: Long, ct: ByteArray, ssOut: ByteArray) {
        val key = keys.remove(handle) ?: throw KemException("unknown handle")
        synchronized(secrets) { secrets += ssOut }
        val ss = MLKEMExtractor(key).extractSecret(ct)
        System.arraycopy(ss, 0, ssOut, 0, ss.size)
    }

    override fun free(handle: Long) {
        keys.remove(handle)
    }

    companion object {
        /** The answerer's side: (ct, ss) for [ek], with FIPS 203's randomness [m] (null: random). */
        fun encapsulate(ek: ByteArray, m: ByteArray? = null): Pair<ByteArray, ByteArray> {
            val pub = MLKEMPublicKeyParameters(MLKEMParameters.ml_kem_768, ek)
            val enc = if (m != null) MLKEMGenerator.internalGenerateEncapsulated(pub, m)
            else MLKEMGenerator(SecureRandom()).generateEncapsulated(pub)
            return enc.encapsulation to enc.secret
        }
    }
}
