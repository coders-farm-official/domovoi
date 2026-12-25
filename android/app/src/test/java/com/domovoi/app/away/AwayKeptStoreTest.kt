package com.domovoi.app.away

import com.domovoi.app.data.TokenVault
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.security.ProviderException
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Unsent away-chat messages kept on the phone: they survive a restart, rest
 * sealed, are keyed by house and chat, are bounded and expire, and go with
 * the house. The Keystore needs a device, so the sealer here is the same
 * cipher over a software key.
 */
class AwayKeptStoreTest {
    @get:Rule val tmp = TemporaryFolder()

    private class SoftwareSealer : TokenVault.Sealer {
        private val key: SecretKey = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()
        var broken = false

        override fun seal(plain: ByteArray): ByteArray {
            if (broken) throw ProviderException("keystore")
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.ENCRYPT_MODE, key)
            return cipher.iv + cipher.doFinal(plain)
        }

        override fun open(sealed: ByteArray): ByteArray {
            if (broken) throw ProviderException("keystore")
            require(sealed.size > 12) { "short" }
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, sealed, 0, 12))
            return cipher.doFinal(sealed, 12, sealed.size - 12)
        }
    }

    private val sealer = SoftwareSealer()
    private var clock = 1_000_000_000_000L
    private val logs = mutableListOf<String>()
    private val dir: File by lazy { File(tmp.root, "away-outbox") }

    /** A fresh store over the same files: the app after the system killed it. */
    private var pins = mutableMapOf("http://a:6369" to "id-a", "http://b:6369" to "id-b")
    private fun store() = AwayKeptStore(dir, sealer, { pins[it] }, { clock }, { logs += it })

    private fun msg(id: String, text: String = "milk $id", chat: Long? = 7L, house: String = "http://a:6369") =
        KeptMessage(house, id, text, clock, chatId = chat, chatTitle = "shopping")

    private fun everyByte() = dir.listFiles().orEmpty().joinToString("") { String(it.readBytes(), Charsets.ISO_8859_1) }

    @Test fun aMessageSurvivesARestartWithItsClientIdAndItsPicture() {
        val jpeg = byteArrayOf(1, 2, 3, 4)
        assertTrue(store().keep(msg("id-1"), jpeg))
        store().markWritten("id-1")
        val again = store().forChat("http://a:6369/", 7L).single()
        assertEquals("id-1", again.clientId)
        assertEquals("milk id-1", again.text)
        assertEquals(clock, again.writtenAt)
        assertTrue(again.picture)
        assertArrayEquals(jpeg, store().picture("id-1"))
    }

    @Test fun nothingRestsInTheClearAndNothingIsSaidInLogsOrToString() {
        store().keep(msg("id-1", "the alarm code is nine"), "PICTUREBYTES".toByteArray())
        val bytes = everyByte()
        for (secret in listOf("alarm code", "PICTUREBYTES", "a:6369", "shopping")) assertFalse(secret, bytes.contains(secret))
        assertFalse(msg("id-1", "the alarm code is nine").toString().contains("alarm"))
        sealer.broken = true
        store().forChat("http://a:6369", 7L)
        assertTrue(logs.isNotEmpty())
        assertTrue(logs.none { it.contains("alarm") || it.contains("6369") })
    }

    @Test fun keyedByHouseAndChat() {
        val s = store()
        s.keep(msg("a7"))
        s.keep(msg("a-new", chat = null))
        s.keep(msg("b7", house = "http://b:6369"))
        assertEquals(listOf("a7"), s.forChat("http://a:6369", 7L).map { it.clientId })
        assertEquals(listOf("a-new"), s.forChat("http://a:6369", null).map { it.clientId })
        assertEquals(listOf("b7"), s.forChat("http://b:6369", 7L).map { it.clientId })
        s.move(listOf("a-new"), 9L)
        assertEquals(listOf("a-new"), store().forChat("http://a:6369", 9L).map { it.clientId })
    }

    @Test fun sendingAgainKeepsWhenItWasFirstQueuedAndWritten() {
        val s = store()
        val first = clock
        s.keep(msg("id-1"))
        s.markWritten("id-1")
        clock += 3_600_000
        s.keep(msg("id-1"))
        val m = s.forHouse("http://a:6369").single()
        assertEquals(first, m.queuedAt)
        assertEquals(first, m.writtenAt)
    }

    @Test fun removedAndTheirPicturesGo() {
        val s = store()
        s.keep(msg("id-1"), byteArrayOf(9))
        s.remove("id-1")
        assertTrue(store().forHouse("http://a:6369").isEmpty())
        assertEquals(emptyList<String>(), dir.listFiles().orEmpty().map { it.name })
    }

    @Test fun forgettingAHouseWipesItsMessagesAndPicturesOnly() {
        val s = store()
        s.keep(msg("a1"), byteArrayOf(1))
        s.keep(msg("b1", house = "http://b:6369"), byteArrayOf(2))
        assertEquals(0, s.wipes("http://a:6369"))
        s.forget("http://a:6369/")
        assertEquals(1, s.wipes("http://a:6369"))
        assertTrue(store().forHouse("http://a:6369").isEmpty())
        assertEquals(listOf("b1"), store().forHouse("http://b:6369").map { it.clientId })
        assertNull(store().picture("a1"))
    }

    @Test fun aWipeThatCannotReadWhatIsThereDeletesEverything() {
        store().keep(msg("a1"), byteArrayOf(1))
        sealer.broken = true
        store().forget("http://a:6369")
        assertEquals(emptyList<String>(), dir.listFiles().orEmpty().map { it.name })
    }

    @Test fun aKeystoreThatDoesNotAnswerNeverOverwritesWhatIsKept() {
        store().keep(msg("a1"))
        sealer.broken = true
        assertFalse(store().keep(msg("a2")))
        sealer.broken = false
        assertEquals(listOf("a1"), store().forHouse("http://a:6369").map { it.clientId })
    }

    @Test fun aCutOffRecordStartsEmptyAndKeepsAgain() {
        store().keep(msg("a1"))
        File(dir, "index").writeBytes(byteArrayOf(1, 2, 3))
        assertTrue(store().keep(msg("a2")))
        assertEquals(listOf("a2"), store().forHouse("http://a:6369").map { it.clientId })
    }

    @Test fun messagesExpireAfterAWeekAndAClockSetBackDoesNotKeepThemForEver() {
        val s = store()
        s.keep(msg("old"), byteArrayOf(1))
        clock += AwayKeptStore.KEEP_MS - 1
        assertEquals(1, store().forHouse("http://a:6369").size)
        clock += 1
        store().purge()
        assertEquals(emptyList<String>(), dir.listFiles().orEmpty().map { it.name })

        s.keep(msg("ahead"))
        clock -= 30L * 24 * 3_600_000
        store().purge() // re-dated to now
        clock += AwayKeptStore.KEEP_MS
        assertTrue(store().forHouse("http://a:6369").isEmpty())
    }

    @Test fun boundedInCountSizeAndPictures() {
        val s = store()
        assertFalse(s.keep(msg("huge", "x".repeat(AwayKeptStore.MAX_TEXT_UNITS + 1))))
        repeat(AwayKeptStore.MAX_PICTURES) { assertTrue(s.keep(msg("p$it"), byteArrayOf(1))) }
        assertTrue("the words are kept", s.keep(msg("p-over"), byteArrayOf(1)))
        val over = s.forHouse("http://a:6369").first { it.clientId == "p-over" }
        assertFalse(over.picture)
        assertTrue(over.pictureDropped)
        assertTrue(s.pictureDropped("p-over"))
        assertFalse(s.pictureDropped("p0"))
        assertTrue(s.keep(msg("big-pic"), ByteArray(AwayWire.MAX_PICTURE + 1)))
        var n = s.forHouse("http://a:6369").size
        while (n < AwayKeptStore.MAX_MESSAGES) { assertTrue(s.keep(msg("n$n"))); n++ }
        assertFalse(s.keep(msg("one-too-many")))
        assertTrue("an update of a kept one still works", s.keep(msg("n${n - 1}", "changed")))
        assertEquals(AwayKeptStore.MAX_MESSAGES, store().forHouse("http://a:6369").size)
    }

    @Test fun aWipeSinceTheConversationOpenedRefusesTheSave() {
        val s = store()
        val seen = s.wipes("http://a:6369")
        s.forget("http://a:6369")
        assertFalse(s.keep(msg("late"), wipesSeen = seen))
        assertTrue(store().forHouse("http://a:6369").isEmpty())
        assertTrue("a conversation opened since keeps", s.keep(msg("new"), wipesSeen = s.wipes("http://a:6369")))
    }

    @Test(timeout = 30_000) fun aWipeStillQueuedWhenTheAppIsKilledIsNotUndone() {
        store().keep(msg("a1"))
        store().keep(msg("b1", house = "http://b:6369"))
        val busy = java.util.concurrent.CountDownLatch(1)
        val s = AwayKeptStore(dir, sealer, { pins[it] }, { clock }, background = true)
        s.submit { busy.await() }
        s.forget("http://a:6369")
        assertEquals("counted at once", 1, s.wipes("http://a:6369"))
        // The process that comes next, before the queue ever got to it.
        val next = store()
        assertTrue(next.forHouse("http://a:6369").isEmpty())
        assertEquals(listOf("b1"), next.forHouse("http://b:6369").map { it.clientId })
        busy.countDown()
        s.submit { }.let { kotlinx.coroutines.runBlocking { it.await() } }
        // The marker is gone with it: what is kept afterwards stays.
        assertTrue(store().keep(msg("a2")))
        assertEquals(listOf("a2"), store().forHouse("http://a:6369").map { it.clientId })
    }

    @Test(timeout = 30_000) fun theQueueRunsInTheOrderAskedOffTheCallersThread() = kotlinx.coroutines.runBlocking {
        val s = store()
        val caller = Thread.currentThread()
        val saved = s.submit { keep(msg("q1")) && Thread.currentThread() !== caller }
        val read = s.submit { forHouse("http://a:6369").map { it.clientId } }
        assertTrue(saved.await())
        assertEquals(listOf("q1"), read.await())
    }

    @Test fun aMessageIsKeptAndShownOnlyForTheIdentityItWasWrittenFor() {
        assertFalse("no pinned identity: nothing kept", store().keep(msg("x", house = "http://c:6369")))
        store().keep(msg("a1"), byteArrayOf(1))
        store().keep(msg("b1", house = "http://b:6369"))
        pins["http://a:6369"] = "someone-else"
        assertTrue(store().forHouse("http://a:6369").isEmpty())
        assertNull(store().picture("a1"))
        pins["http://a:6369"] = "id-a"
        assertTrue("dropped, not hidden", store().forHouse("http://a:6369").isEmpty())
        pins.remove("http://b:6369")
        assertTrue(store().forHouse("http://b:6369").isEmpty())
    }

    @Test fun aDeleteThatCannotBeWrittenIsSaidAndTriedAgain() {
        val s = store()
        s.keep(msg("a1"))
        s.keep(msg("a2"))
        sealer.broken = true
        assertFalse(s.remove("a1"))
        assertEquals(listOf("a2"), s.forHouse("http://a:6369").map { it.clientId })
        sealer.broken = false
        s.forHouse("http://a:6369") // the next read writes it
        assertEquals(listOf("a2"), store().forHouse("http://a:6369").map { it.clientId })
        assertTrue(s.remove("a2"))
    }

    @Test fun aDeleteWhileTheStoreCannotBeReadIsDoneWhenItCan() {
        store().keep(msg("a1"))
        val s = store()
        sealer.broken = true
        assertFalse(s.remove("a1"))
        sealer.broken = false
        assertTrue(s.forHouse("http://a:6369").isEmpty())
        assertTrue(store().forHouse("http://a:6369").isEmpty())
    }

    @Test fun aDeleteStillQueuedWhenTheAppIsKilledIsNotUndone() {
        val s = store()
        s.keep(msg("a1"), byteArrayOf(1, 2, 3))
        s.keep(msg("a2"))
        s.markDeleted("a1")
        // Killed before remove() ran.
        assertEquals(listOf("a2"), store().forHouse("http://a:6369").map { it.clientId })
        assertEquals(listOf("a2"), store().forHouse("http://a:6369").map { it.clientId })
        assertFalse(dir.listFiles().orEmpty().any { it.name.startsWith("gone-") || it.name == "pic-a1" })
    }

    @Test fun aDeleteTappedBeforeTheSaveRanStillHoldsAcrossAKill() {
        val s = store()
        s.keep(msg("a2"))
        s.markDeleted("a1")
        s.keep(msg("a1")) // the queued save, then killed before the queued remove
        assertEquals(listOf("a2"), store().forHouse("http://a:6369").map { it.clientId })
    }

    @Test fun aDoneDeleteLeavesNoMarker() {
        val s = store()
        s.keep(msg("a1"))
        s.markDeleted("a1")
        assertTrue(s.remove("a1"))
        s.markDeleted("never-kept")
        assertTrue(s.remove("never-kept"))
        assertFalse(dir.listFiles().orEmpty().any { it.name.startsWith("gone-") })
    }

    @Test fun aWipeWithNothingToDropDoesNotLaterDeleteANewerMarker() {
        val s = store()
        s.keep(msg("b1", house = "http://b:6369"))
        s.forget("http://a:6369")
        // The next wipe of that house has made its marker and not yet run.
        val name = "wipe-" + java.security.MessageDigest.getInstance("SHA-256")
            .digest("http://a:6369".toByteArray()).joinToString("") { "%02x".format(it) }
        val marker = File(dir, name).apply { createNewFile() }
        s.keep(msg("b2", house = "http://b:6369"))
        assertTrue(marker.exists())
    }

    @Test fun aMessageWhoseWrittenMarkCouldNotBeSavedStillSaysItMayHaveBeenSent() {
        val s = store()
        s.keep(msg("a1"))
        assertNull(store().forHouse("http://a:6369").single().writtenAt)
        sealer.broken = true
        s.markWritten("a1")
        sealer.broken = false
        // The app is killed before anything is written again.
        assertEquals(clock, store().forHouse("http://a:6369").single().writtenAt)
    }

    /** The tap's part of a save, and nothing of the queued part: the app is
     *  killed in between. */
    private fun tapAndDie(m: KeptMessage, hadPicture: Boolean = false): AwayKeptStore {
        val s = store()
        s.prepareWriteAhead()
        assertTrue(s.writeAhead(m, hadPicture, s.wipes(m.house)))
        return s
    }

    @Test fun aNewMessageKilledBeforeItsQueuedSaveIsStillThere() {
        tapAndDie(msg("a1", "the alarm code is nine"), hadPicture = true)
        assertFalse(everyByte().contains("alarm"))
        val m = store().forChat("http://a:6369", 7L).single()
        assertEquals("the alarm code is nine", m.text)
        assertNull(m.writtenAt)
        assertTrue(m.pictureDropped)
        // Now in the index, once, and the file written ahead is gone.
        assertEquals(1, store().forHouse("http://a:6369").size)
        assertFalse(dir.listFiles().orEmpty().any { it.name.startsWith("ahead-") })
    }

    @Test fun theQueuedSaveTakesOverAndKeepsThePicture() {
        val s = tapAndDie(msg("a1"), hadPicture = true)
        assertTrue(s.keep(msg("a1"), byteArrayOf(1, 2)))
        assertFalse(dir.listFiles().orEmpty().any { it.name.startsWith("ahead-") })
        val m = store().forHouse("http://a:6369").single()
        assertTrue(m.picture)
        assertFalse(m.pictureDropped)
        assertNull(m.writtenAt)
    }

    @Test fun writtenAheadGoesWithADeleteAndAWipeAndAChangedIdentity() {
        tapAndDie(msg("a1")).markDeleted("a1")
        assertTrue(store().forHouse("http://a:6369").isEmpty())
        tapAndDie(msg("a2")).forget("http://a:6369")
        assertTrue(store().forHouse("http://a:6369").isEmpty())
        tapAndDie(msg("a3"))
        pins["http://a:6369"] = "someone else"
        assertTrue(store().forHouse("http://a:6369").isEmpty())
    }

    @Test fun nothingIsWrittenAheadWithoutAKeyOrAfterAWipe() {
        val s = store()
        assertFalse(s.writeAhead(msg("a1"), false, 0))
        s.prepareWriteAhead()
        s.forget("http://a:6369")
        assertFalse(s.writeAhead(msg("a1"), false, 0))
    }

    @Test fun aKeystoreThatDoesNotAnswerLeavesItForLater() {
        tapAndDie(msg("a1"))
        sealer.broken = true
        assertTrue(store().forHouse("http://a:6369").isEmpty())
        sealer.broken = false
        assertNull(store().forHouse("http://a:6369").single().writtenAt)
    }

    @Test fun totalWordsAreBounded() {
        val s = store()
        val long = "x".repeat(AwayKeptStore.MAX_TEXT_UNITS)
        var kept = 0
        while (s.keep(msg("l$kept", long))) kept++
        assertEquals(AwayKeptStore.MAX_TOTAL_TEXT_UNITS / AwayKeptStore.MAX_TEXT_UNITS, kept)
    }
}
