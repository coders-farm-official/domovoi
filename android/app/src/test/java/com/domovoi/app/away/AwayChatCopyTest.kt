package com.domovoi.app.away

import com.domovoi.app.data.TokenVault
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * The saved copy of the away chat list: kept from a successful away read
 * only, sealed (no chat text in the files), bound to its house and
 * enrolment, bounded, expiring, and wiped with every trigger the unsent
 * outbox has (and when the enrolment ends).
 */
class AwayChatCopyTest {
    @get:Rule val tmp = TemporaryFolder()

    private class SoftwareSealer : TokenVault.Sealer {
        private val key: SecretKey = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()
        override fun seal(plain: ByteArray): ByteArray {
            val c = Cipher.getInstance("AES/GCM/NoPadding")
            c.init(Cipher.ENCRYPT_MODE, key)
            return c.iv + c.doFinal(plain)
        }
        override fun open(sealed: ByteArray): ByteArray {
            val c = Cipher.getInstance("AES/GCM/NoPadding")
            c.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, sealed, 0, 12))
            return c.doFinal(sealed, 12, sealed.size - 12)
        }
    }

    private val house = "http://a:6369"
    private var clock = 1_000_000_000_000L
    private val logs = mutableListOf<String>()
    private val tags = mutableMapOf("http://a:6369" to "enrol-1")
    private val dir: File by lazy { File(tmp.root, "away-chats") }
    private val sealer = SoftwareSealer()
    private fun copy() = AwayChatCopy(dir, sealer, { tags[it] }, { clock }, { logs += it })

    private fun thread(id: Long, title: String = "shopping", snippet: String = "buy oat milk") = Json.parseToJsonElement(
        """{"id":$id,"title":"$title","updated_at":"2026-12-27T10:00:00Z","message_count":2,"last_snippet":"$snippet"}""",
    ) as JsonObject

    private fun message(id: Long, text: String) = Json.parseToJsonElement(
        """{"id":$id,"role":"user","content":"$text","created_at":"2026-12-27T10:00:00Z"}""",
    ) as JsonObject

    private fun everyByte() = dir.listFiles().orEmpty().joinToString("") { String(it.readBytes(), Charsets.ISO_8859_1) }

    @Test fun aSuccessfulListReadSavesACopyThatSurvivesARestart() {
        assertTrue(copy().saveList(house, listOf(thread(7), thread(8, "chores"))))
        val again = copy().read("http://a:6369/")!!
        assertEquals(listOf(7L, 8L), again.threads.map { (it["id"] as kotlinx.serialization.json.JsonPrimitive).content.toLong() })
        assertEquals(clock, again.savedAt)
    }

    @Test fun nothingIsKeptWhileChatFromAwayIsNotSetUp() {
        tags.clear()
        assertFalse(copy().saveList(house, listOf(thread(7))))
        assertFalse(dir.exists() && dir.listFiles().orEmpty().isNotEmpty())
        assertNull(copy().read(house))
    }

    @Test fun anOpenedChatKeepsItsNewestThirtyMessagesOnly() {
        val c = copy()
        c.saveList(house, listOf(thread(7)))
        assertTrue(c.saveHistory(house, 7, (1L..45L).map { message(it, "m$it") }))
        val saved = c.read(house)!!.messagesOf(7)!!.second
        assertEquals(AwayChatCopy.MAX_MESSAGES_PER_CHAT, saved.size)
        assertEquals("m16", (saved.first()["content"] as kotlinx.serialization.json.JsonPrimitive).content)
        assertEquals("m45", (saved.last()["content"] as kotlinx.serialization.json.JsonPrimitive).content)
    }

    @Test fun onlyTheMostRecentlyReadChatsKeepMessages() {
        val c = copy()
        c.saveList(house, (1L..30L).map { thread(it) })
        for (id in 1L..30L) {
            clock += 1000
            c.saveHistory(house, id, listOf(message(id, "hi")))
        }
        val snap = c.read(house)!!
        assertEquals(AwayChatCopy.MAX_CHATS_WITH_MESSAGES, snap.chatsWithMessages)
        assertNull(snap.messagesOf(1))
        assertNotNull(snap.messagesOf(30))
    }

    @Test fun messagesOfAChatNotInTheListAreNotKept() {
        val c = copy()
        c.saveList(house, listOf(thread(7)))
        assertFalse(c.saveHistory(house, 99, listOf(message(1, "x"))))
    }

    @Test fun theNextListReadReplacesTheCopy() {
        val c = copy()
        c.saveList(house, listOf(thread(7), thread(8)))
        c.saveHistory(house, 7, listOf(message(1, "old")))
        c.saveHistory(house, 8, listOf(message(2, "gone with the chat")))
        clock += 60_000
        c.saveList(house, listOf(thread(7, "renamed"), thread(9)))
        val snap = c.read(house)!!
        assertEquals(listOf("renamed", "shopping"), snap.threads.map { (it["title"] as kotlinx.serialization.json.JsonPrimitive).content })
        assertEquals(clock, snap.savedAt)
        // A chat still listed keeps its messages; one no longer listed is gone with them.
        assertEquals(1, snap.messagesOf(7)!!.second.size)
        assertNull(snap.messagesOf(8))
    }

    @Test fun theFilesHoldNoChatText() {
        val c = copy()
        c.saveList(house, listOf(thread(7, "secret title", "secret snippet")))
        c.saveHistory(house, 7, listOf(message(1, "secret message words")))
        val bytes = everyByte()
        assertTrue(dir.listFiles().orEmpty().isNotEmpty())
        for (s in listOf("secret", "oat milk", "message words", "content", "http://a")) assertFalse("$s is in the clear", bytes.contains(s))
        assertTrue("no text in the log", logs.none { it.contains("secret") })
        assertEquals("AwayChatSnapshot(…)", c.read(house).toString())
    }

    @Test fun aCopyOfAnotherHouseOrEnrolmentIsNeverShown() {
        copy().saveList(house, listOf(thread(7)))
        // Another enrolment (chat from away set up again): not shown, and deleted.
        tags[house] = "enrol-2"
        assertNull(copy().read(house))
        assertTrue(dir.listFiles().orEmpty().isEmpty())
        // Another house's has none.
        tags["http://b:6369"] = "enrol-b"
        assertNull(copy().read("http://b:6369"))
    }

    @Test fun theEnrolmentTagChangesWithTheKeysAndTheHouse() {
        val e = AwayEnrolment("tor", "noise", "abc.onion", 80, "pub", 1)
        assertEquals(AwayChatCopy.enrolmentTag(e, 1), AwayChatCopy.enrolmentTag(e.copy(state = "ready"), 1))
        assertTrue(AwayChatCopy.enrolmentTag(e, 1) != AwayChatCopy.enrolmentTag(e.copy(noisePrivate = "other"), 1))
        assertTrue(AwayChatCopy.enrolmentTag(e, 1) != AwayChatCopy.enrolmentTag(e.copy(houseNoisePub = "other"), 1))
        assertTrue(AwayChatCopy.enrolmentTag(e, 1) != AwayChatCopy.enrolmentTag(e, 2))
        assertTrue(AwayChatCopy.enrolmentTag(e, 1) != AwayChatCopy.enrolmentTag(e, null))
    }

    @Test fun forgettingTheHouseEmptiesIt() {
        val c = copy()
        c.saveList(house, listOf(thread(7)))
        c.saveHistory(house, 7, listOf(message(1, "x")))
        c.forget("http://a:6369/")
        assertNull(c.read(house))
        assertTrue(dir.listFiles().orEmpty().isEmpty())
    }

    @Test fun everyTriggerThatWipesTheOutboxWipesTheCopy() {
        val c = copy()
        AwayLinks.onHouseGone(c::forget)
        AwayLinks.onEnrolmentEnded(c::forget)
        for (trigger in listOf<(String) -> Unit>(AwayLinks::houseGone, AwayLinks::enrolmentEnded)) {
            c.saveList(house, listOf(thread(7)))
            assertNotNull(c.read(house))
            trigger(house)
            assertNull(c.read(house))
            assertTrue(dir.listFiles().orEmpty().isEmpty())
        }
    }

    @Test fun aReadThatWasInFlightAcrossAWipeIsNotSavedAfterIt() {
        val c = copy()
        val seen = c.wipes(house)
        c.forget(house)
        assertFalse(c.saveList(house, listOf(thread(7)), seen))
        assertNull(c.read(house))
        c.saveList(house, listOf(thread(7)))
        val seenHistory = c.wipes(house)
        c.forget(house)
        c.saveList(house, listOf(thread(7)))
        assertFalse(c.saveHistory(house, 7, listOf(message(1, "x")), seenHistory))
    }

    @Test fun theCopyExpiresWithTheOutbox() {
        val c = copy()
        c.saveList(house, listOf(thread(7)))
        clock += AwayChatCopy.KEEP_MS - 1
        assertNotNull(c.read(house))
        clock += 1
        assertNull(c.read(house))
        assertTrue(dir.listFiles().orEmpty().isEmpty())
    }

    @Test fun purgeDropsWhatLostItsEnrolment() {
        copy().saveList(house, listOf(thread(7)))
        tags.clear()
        copy().purge()
        assertTrue(dir.listFiles().orEmpty().isEmpty())
    }

    @Test fun aBlobThatCannotBeOpenedStartsEmptyAndIsDeleted() {
        copy().saveList(house, listOf(thread(7)))
        dir.listFiles()!!.single().writeBytes(ByteArray(64) { 1 })
        assertNull(copy().read(house))
        assertTrue(dir.listFiles().orEmpty().isEmpty())
    }

    private fun key(person: Long?) = com.domovoi.app.net.PersonScope.Key.of(house, "dev", "tok", false, "k", person, false, false)

    @Test fun anotherPersonSigningInOrOutWipesTheCopy() {
        val scope = com.domovoi.app.net.PersonScope(key(1))
        val c = copy()
        c.followPerson(scope)
        for (next in listOf<Long?>(2L, null, 3L)) {
            c.saveList(house, listOf(thread(7)))
            assertNotNull(c.read(house))
            assertTrue(scope.update(key(next)))
            assertNull("copy survived a change to $next", c.read(house))
            assertTrue(dir.listFiles().orEmpty().isEmpty())
        }
        // The same person again changes nothing.
        c.saveList(house, listOf(thread(7)))
        assertFalse(scope.update(key(3)))
        assertNotNull(c.read(house))
    }

    @Test fun aCopyReadForOnePersonIsNotShownToAnother() {
        var person: Long? = 1L
        val c = AwayChatCopy(dir, sealer, { "enrol|$person" }, { clock }, { logs += it })
        c.saveList(house, listOf(thread(7)))
        person = 2L
        assertNull(c.read(house))
        assertTrue(dir.listFiles().orEmpty().isEmpty())
    }

    @Test fun aNewListKeepsMessagesOfChatsStillListedAndDropsTheRest() {
        val c = copy()
        c.saveList(house, listOf(thread(1), thread(2)))
        c.saveHistory(house, 1, listOf(message(1, "in A")))
        c.saveHistory(house, 2, listOf(message(2, "in B")))
        c.saveList(house, listOf(thread(1)))
        val snap = c.read(house)!!
        assertEquals(1, snap.threads.size)
        assertEquals(1, snap.messagesOf(1)!!.second.size)
        assertNull(snap.messagesOf(2))
        // B coming back in a later list does not bring its old messages back.
        c.saveList(house, listOf(thread(1), thread(2)))
        assertNull(c.read(house)!!.messagesOf(2))
    }
}
