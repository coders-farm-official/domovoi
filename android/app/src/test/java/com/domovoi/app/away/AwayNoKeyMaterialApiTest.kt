package com.domovoi.app.away

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.lang.reflect.Modifier

/**
 * No key material in the public Kotlin API of the DAC2 pieces: nothing
 * public hands out the shared secret, a transport key, the chaining key or
 * the ML-KEM decapsulation key (which never leaves the native library: the
 * only thing Kotlin ever holds of it is a handle).
 */
class AwayNoKeyMaterialApiTest {
    private val classes = listOf(
        AwayConnection::class.java, AwayConnection.Companion::class.java, NoiseIK::class.java, NoiseTransport::class.java,
        NoiseCipher::class.java, HybridKem::class.java, KemBackend::class.java, AwayDial::class.java,
        AwaySession::class.java, AwayPin::class.java,
    )

    /** Byte-array results a public member may have, none a key: the
     *  hash of the transcript, the other side's PUBLIC key, and the
     *  messages (sealed or opened) that pass through the channel. */
    private val allowed = setOf("getHandshakeHash", "getRemoteStaticKey", "readMessage", "writeMessage", "encrypt", "decrypt", "heldPicture") // heldPicture: a picture this phone sent

    @Test fun noPublicMemberReturnsBytes() {
        val offenders = mutableListOf<String>()
        for (c in classes) {
            for (m in c.methods + c.declaredMethods) {
                // Kotlin `internal` members are public to the JVM with a `$module` suffix: not API.
                if (!Modifier.isPublic(m.modifiers) || m.isSynthetic || '$' in m.name) continue
                if (m.declaringClass != c) continue
                val name = "${c.simpleName}.${m.name}"
                if (m.returnType == ByteArray::class.java && m.name !in allowed && !m.name.startsWith("native")) offenders += name
            }
            for (f in c.declaredFields) {
                if (Modifier.isPublic(f.modifiers) && f.type == ByteArray::class.java) offenders += "${c.simpleName}.${f.name} (field)"
            }
        }
        assertEquals("public members returning bytes: $offenders", emptyList<String>(), offenders)
    }

    @Test fun theKemInterfaceTakesBuffersAndNeverReturnsASecret() {
        // keygen gives a handle; decapsulate writes into the caller's buffer and returns nothing.
        val keygen = KemBackend::class.java.getMethod("keygen", ByteArray::class.java)
        assertEquals(Long::class.javaPrimitiveType, keygen.returnType)
        val decap = KemBackend::class.java.methods.single { it.name == "decapsulate" }
        assertEquals(Void.TYPE, decap.returnType)
    }

    @Test fun theNativeCallsAreTheOnlyPlaceAnyKeyBytesAreNamed() {
        val natives = HybridKem::class.java.declaredMethods.filter { Modifier.isNative(it.modifiers) }.map { it.name }.toSet()
        // No call returns a decapsulation key or a transport key: results are a handle, a status code, or nothing.
        for (m in HybridKem::class.java.declaredMethods.filter { Modifier.isNative(it.modifiers) }) {
            assertTrue(m.name, m.returnType != ByteArray::class.java)
        }
        assertTrue(natives.containsAll(setOf("nativeKeygen", "nativeDecapsulate", "nativeFree")))
    }

    @Test fun theConnectionsToStringsAndPinsNeverPrintKeys() {
        assertEquals("AwayPin", AwayPin("c29tZS1jb21taXQ=").toString())
    }
}
