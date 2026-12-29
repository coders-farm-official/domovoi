package com.domovoi.app.away

import com.domovoi.app.data.KeystoreSealer
import com.domovoi.app.data.TokenVault
import java.security.ProviderException
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey

/** The Keystore sealer's own cipher code (its constant AAD plus the bind), over a software key. */
class SoftwareBoundSealer(val aad: ByteArray = KeystoreSealer.AAD) : TokenVault.BoundSealer {
    val key: SecretKey = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()

    /** The Keystore not answering: every call throws a non-cipher exception. */
    var broken = false

    /** Runs each time a blob is opened (a wipe landing in the middle of a read). */
    var onOpen: (() -> Unit)? = null

    /** Runs each time a blob is sealed (a wipe landing in the middle of a write). */
    var onSeal: (() -> Unit)? = null

    override fun seal(plain: ByteArray) = seal(plain, ByteArray(0))
    override fun open(sealed: ByteArray) = open(sealed, ByteArray(0))

    override fun seal(plain: ByteArray, bind: ByteArray): ByteArray {
        if (broken) throw ProviderException("keystore")
        onSeal?.invoke()
        return KeystoreSealer.sealWith(key, aad, bind, plain)
    }

    override fun open(sealed: ByteArray, bind: ByteArray): ByteArray {
        if (broken) throw ProviderException("keystore")
        onOpen?.invoke()
        return KeystoreSealer.openWith(key, aad, bind, sealed)
    }
}
