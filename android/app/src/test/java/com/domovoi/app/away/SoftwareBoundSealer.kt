package com.domovoi.app.away

import com.domovoi.app.data.TokenVault
import java.security.ProviderException
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.spec.GCMParameterSpec

/** The Keystore sealer's cipher over a software key, with the bound associated data. */
class SoftwareBoundSealer : TokenVault.BoundSealer {
    private val key = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()

    /** The Keystore not answering: every call throws a non-cipher exception. */
    var broken = false

    override fun seal(plain: ByteArray) = seal(plain, ByteArray(0))
    override fun open(sealed: ByteArray) = open(sealed, ByteArray(0))

    override fun seal(plain: ByteArray, bind: ByteArray): ByteArray {
        if (broken) throw ProviderException("keystore")
        val c = Cipher.getInstance("AES/GCM/NoPadding")
        c.init(Cipher.ENCRYPT_MODE, key)
        c.updateAAD(bind)
        return c.iv + c.doFinal(plain)
    }

    override fun open(sealed: ByteArray, bind: ByteArray): ByteArray {
        if (broken) throw ProviderException("keystore")
        val c = Cipher.getInstance("AES/GCM/NoPadding")
        c.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, sealed, 0, 12))
        c.updateAAD(bind)
        return c.doFinal(sealed, 12, sealed.size - 12)
    }
}
