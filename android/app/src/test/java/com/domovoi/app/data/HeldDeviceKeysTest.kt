package com.domovoi.app.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * core-0191 Low: a device key minted while the vault can't be opened (a
 * Keystore that fails at boot) is kept in memory and NOT written, so the
 * other servers' keys on disk survive; the read that works later merges
 * the two and writes the lot.
 */
class HeldDeviceKeysTest {

    /** Opens what it sealed, except while [broken] (a Keystore that won't
     *  answer yet). */
    private class FlakySealer(var broken: Boolean = false) : TokenVault.Sealer {
        var seals = 0
        override fun seal(plain: ByteArray): ByteArray {
            if (broken) throw IllegalStateException("keystore not ready")
            seals++
            return plain
        }

        override fun open(sealed: ByteArray): ByteArray {
            if (broken) throw IllegalStateException("keystore not ready")
            return sealed
        }
    }

    private class MemoryStore(var value: String? = null) : TokenVault.Store {
        var saves = 0
        override fun load() = value
        override fun save(sealed: String?): Boolean {
            saves++
            value = sealed
            return true
        }
    }

    private val home = "http://192.168.1.20:6369"
    private val cabin = "http://192.168.1.30:6369"
    private val lake = "http://192.168.1.40:6369"

    private fun vaultWith(keys: Map<String, String>): Triple<TokenVault, MemoryStore, FlakySealer> {
        val store = MemoryStore()
        val sealer = FlakySealer()
        val vault = TokenVault(store, sealer)
        assertTrue(vault.write(keys))
        return Triple(vault, store, sealer)
    }

    @Test fun aKeyMintedWhileTheVaultIsUnreadableIsKeptInMemoryAndNotWritten() {
        val (vault, store, sealer) = vaultWith(mapOf(home to "home-key", cabin to "cabin-key"))
        sealer.broken = true
        val held = HeldDeviceKeys(vault)
        held.load()
        assertTrue(held.unreadable())
        val onDisk = store.value
        val saves = store.saves

        held.set(held.keys + (lake to "lake-key"))
        assertFalse("not on disk while unreadable", held.write())
        assertEquals("nothing written: the other servers' keys survive", onDisk, store.value)
        assertEquals(saves, store.saves)
        assertEquals("but held in memory", "lake-key", held.keys[lake])

        // The Keystore answers: the read merges, and the lot goes to disk.
        sealer.broken = false
        assertFalse(held.unreadable())
        assertEquals(mapOf(home to "home-key", cabin to "cabin-key", lake to "lake-key"), held.keys)
        assertEquals(held.keys, vault.readOrNull())
    }

    @Test fun aKeyForgottenWhileUnreadableIsNotBroughtBackByTheLaterRead() {
        val (vault, _, sealer) = vaultWith(mapOf(home to "home-key", cabin to "cabin-key"))
        sealer.broken = true
        val held = HeldDeviceKeys(vault)
        held.load()
        // A key minted for home, then forgotten ("Start fresh"), before the read works.
        held.set(held.keys + (home to "new-home-key"))
        held.set(held.keys - home)
        assertFalse(held.write())
        sealer.broken = false
        assertFalse(held.unreadable())
        assertNull("forgotten stays forgotten", held.keys[home])
        assertEquals("cabin-key", held.keys[cabin])
        assertEquals(held.keys, vault.readOrNull())
    }

    @Test fun aReadableVaultIsWrittenAtOnce() {
        val (vault, store, _) = vaultWith(mapOf(cabin to "cabin-key"))
        val held = HeldDeviceKeys(vault)
        held.load()
        assertFalse(held.unreadable())
        val saves = store.saves
        held.set(held.keys + (home to "home-key"))
        assertTrue(held.write())
        assertEquals(saves + 1, store.saves)
        assertEquals(mapOf(cabin to "cabin-key", home to "home-key"), vault.readOrNull())
    }

    @Test fun aKeyThatCantBeSavedIsSaidAndSavedOnRetry() {
        // Main (Medium): a vault that stays unreadable must not save nothing
        // in silence: `unsaved` is what Settings shows, with a retry.
        val (vault, _, sealer) = vaultWith(mapOf(cabin to "cabin-key"))
        sealer.broken = true
        val held = HeldDeviceKeys(vault)
        held.load()
        assertFalse("nothing changed yet", held.unsaved)
        held.set(held.keys + (home to "home-key"))
        assertFalse(held.write())
        assertTrue("held in memory, not on disk: said", held.unsaved)
        // Still unreadable: the retry fails and says so again.
        assertFalse(held.write())
        assertTrue(held.unsaved)
        // The Keystore answers: the retry saves it all, and the notice goes.
        sealer.broken = false
        assertTrue(held.write())
        assertFalse(held.unsaved)
        assertEquals(mapOf(cabin to "cabin-key", home to "home-key"), vault.readOrNull())
        // A readable vault whose write fails is unsaved too.
        val store = MemoryStore()
        val failing = TokenVault(object : TokenVault.Store {
            override fun load() = store.load()
            override fun save(sealed: String?) = false
        }, FlakySealer())
        val h2 = HeldDeviceKeys(failing)
        h2.load()
        h2.set(mapOf(home to "k"))
        assertFalse(h2.write())
        assertTrue(h2.unsaved)
    }

    @Test fun aVaultThatNeverOpensIsReplacedOnlyAfterAYes() {
        // Main: a Keystore key that stays broken. The record was sealed by a
        // key the phone no longer has; sealing with the new one works.
        val store = MemoryStore()
        TokenVault(store, object : TokenVault.Sealer {
            override fun seal(plain: ByteArray) = byteArrayOf(9) + plain
            override fun open(sealed: ByteArray) = sealed.drop(1).toByteArray()
        }).write(mapOf(cabin to "cabin-key", lake to "lake-key"))
        val brokenOpen = object : TokenVault.Sealer {
            override fun seal(plain: ByteArray) = plain
            override fun open(sealed: ByteArray): ByteArray = throw IllegalStateException("key gone")
        }
        val stuckVault = TokenVault(store, brokenOpen)
        val held = HeldDeviceKeys(stuckVault)
        held.load()
        held.set(held.keys + (home to "home-key"))
        // The refusal: retries before the limit write nothing and aren't stuck yet.
        assertFalse(held.stuck)
        assertFalse("not stuck: no overwrite", held.overwrite())
        assertFalse(held.write())
        assertTrue(held.unsaved)
        val before = store.value
        assertFalse(held.write())   // third failed read
        assertTrue("stuck after ${HeldDeviceKeys.STUCK_AFTER_READS} failed reads", held.stuck)
        assertEquals("never written without the yes", before, store.value)
        assertEquals(
            com.domovoi.app.ui.screens.settings.UnsavedRetryStep.AskToReplace,
            com.domovoi.app.ui.screens.settings.unsavedRetryStep(retrySaved = false, stuck = held.stuck),
        )
        // The yes: only the keys in memory are written; the others are gone.
        assertTrue(held.overwrite())
        assertFalse(held.unsaved)
        assertFalse(held.stuck)
        val readable = TokenVault(store, object : TokenVault.Sealer {
            override fun seal(plain: ByteArray) = plain
            override fun open(sealed: ByteArray) = sealed
        })
        assertEquals(mapOf(home to "home-key"), readable.readOrNull())
    }

    @Test fun anUnknownFormatIsStuckAtOnce() {
        val store = MemoryStore("device_tokens={...}")
        val vault = TokenVault(store, FlakySealer())
        assertTrue(vault.unknownFormat())
        val held = HeldDeviceKeys(vault)
        held.load()
        held.set(mapOf(home to "home-key"))
        assertFalse(held.write())
        assertTrue("no reason to wait for more reads", held.stuck)
        assertEquals(
            com.domovoi.app.ui.screens.settings.UnsavedRetryStep.StillUnsaved,
            com.domovoi.app.ui.screens.settings.unsavedRetryStep(retrySaved = false, stuck = false),
        )
        assertEquals(
            com.domovoi.app.ui.screens.settings.UnsavedRetryStep.Saved,
            com.domovoi.app.ui.screens.settings.unsavedRetryStep(retrySaved = true, stuck = true),
        )
        assertTrue(held.overwrite())
        assertEquals(mapOf(home to "home-key"), vault.readOrNull())
        assertFalse(TokenVault(MemoryStore(), FlakySealer()).unknownFormat())
    }

    @Test fun settingsShowsTheUnsavedKeyWithARetry() {
        fun src(rel: String) = (File("src/main/java/com/domovoi/app/$rel").takeIf { it.exists() }
            ?: File("app/src/main/java/com/domovoi/app/$rel")).readText()
        val prefs = src("data/Prefs.kt")
        assertTrue(prefs.contains("val deviceKeysUnsaved: StateFlow<Boolean>"))
        assertTrue(prefs.substringAfter("fun retrySaveDeviceKeys()").contains("writeDeviceKeys()"))
        val panel = src("ui/screens/settings/ConnectionPanel.kt")
        assertTrue(panel.contains("DeviceKeyUnsavedNotice()"))
        val notice = src("ui/screens/settings/ReconnectNotice.kt").substringAfter("internal fun DeviceKeyUnsavedNotice()")
        assertTrue(notice.contains("app.prefs.deviceKeysUnsaved.collectAsState()") && notice.contains("retrySaveDeviceKeys()"))
        // A vault that never opens: the confirm first, then the overwrite.
        assertTrue(notice.contains("UnsavedRetryStep.AskToReplace -> askReplace = true"))
        val confirm = notice.substringAfter("if (askReplace) {")
        assertTrue(confirm.contains("body = DEVICE_KEY_REPLACE_BODY") && confirm.contains("overwriteDeviceKeyVault()"))
        assertTrue(com.domovoi.app.ui.screens.settings.DEVICE_KEY_REPLACE_BODY.contains("the keys saved for your other houses are lost"))
        assertTrue(prefs.substringAfter("fun overwriteDeviceKeyVault()").contains("heldDeviceKeys.overwrite()"))
        assertEquals(
            "This phone can't save its key right now. It keeps it until the app closes; try again before then.",
            com.domovoi.app.ui.screens.settings.DEVICE_KEY_UNSAVED,
        )
    }

    @Test fun prefsWritesTheDeviceKeysOnlyThroughTheGuard() {
        val prefs = File("src/main/java/com/domovoi/app/data/Prefs.kt").takeIf { it.exists() }
            ?: File("app/src/main/java/com/domovoi/app/data/Prefs.kt")
        val text = prefs.readText()
        // Every write of the device keys goes through HeldDeviceKeys.write.
        assertEquals(0, Regex("""deviceKeyVault\.write\(""").findAll(text).count())
        assertTrue(text.contains("heldDeviceKeys.write()"))
    }
}
