package com.domovoi.app.ui.screens.chat

import com.domovoi.app.away.AwayChatCopy
import com.domovoi.app.away.AwayKeptStore
import com.domovoi.app.data.TokenVault
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.yield
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.time.Instant
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.spec.GCMParameterSpec

/** What Chat shows offline from the saved copy, and where a message written there goes. */
class AwaySavedChatsTest {
    @get:Rule val tmp = TemporaryFolder()

    private val key = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()
    private val sealer = object : TokenVault.Sealer {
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
    private fun copy() = AwayChatCopy(File(tmp.root, "chats"), sealer, { "tag" })
    private fun obj(s: String) = Json.parseToJsonElement(s) as JsonObject

    private fun savedCopy(): AwayChatCopy = copy().also {
        it.saveList(house, listOf(obj("""{"id":7,"title":"shopping","updated_at":"2026-12-27T10:00:00Z","message_count":2,"last_snippet":"oat milk","can_write":true}""")))
        it.saveHistory(
            house, 7,
            listOf(
                obj("""{"id":1,"role":"user","content":"buy oat milk","created_at":"2026-12-27T10:00:00Z"}"""),
                obj("""{"id":2,"role":"assistant","content":"added","created_at":"2026-12-27T10:00:01Z","stats":{"lookup_card":{"state":"asking"}}}"""),
            ),
        )
    }

    @Test fun offlineTheListShowsTheSavedChatsUnderOnePlainLine() {
        val list = awaySavedList(savedCopy().read(house))!!
        assertEquals(listOf("shopping"), list.threads.map { it.title })
        assertEquals("7", awayRow(list.threads.single()).id)
        val line = awaySavedLine(Instant.now().minusSeconds(2 * 3600).toEpochMilli())
        assertEquals("Saved copy from 2h ago. New messages will show when you're back online.", line)
        // No copy: nothing to show, so no line.
        assertNull(awaySavedList(copy().also { /* nothing saved */ }.read("http://other:6369")))
    }

    @Test fun aSavedChatOpensReadOnlyWithItsSavedMessages() {
        val (_, entries) = awaySavedEntries(savedCopy().read(house), 7, "dev-1")!!
        assertEquals(listOf("buy oat milk", "added"), entries.map { it.m.content })
        assertTrue(entries.all { it.saved && it.failed == null && !it.sending && it.clientId == null })
        // A web-lookup card can't be answered without the house.
        assertNull(entries[1].m.stats?.lookup_card)
        assertNull(awaySavedEntries(savedCopy().read(house), 99, "dev-1"))
    }

    @Test(timeout = 30_000) fun aMessageWrittenOfflineIntoASavedChatWaitsInTheOutboxWithThatThreadAndIsNotSent() = runBlocking {
        val kept = AwayKeptStore(File(tmp.root, "outbox"), sealer, { "pin" })
        val row = awaySavedList(savedCopy().read(house))!!.threads.single()
        val entry = AwayEntry(LiveMessage("user", "and eggs"), clientId = "id-1", text = "and eggs")
        entry.sending = true

        val message = awayKeptFor(house, entry, row.id, row.title, System.currentTimeMillis())
        assertEquals(7L, message.chatId)
        assertTrue(kept.keep(message))

        // The house can't be reached: every try is Unreachable, nothing is ever taken.
        val tries = mutableListOf<String>()
        val outbox = AwayOutbox<AwayEntry>(this, attempt = { tries += it.clientId!!; AwayAttempt.Unreachable }, gaveUp = { }, pause = { awaitCancellation() })
        outbox.enqueue(entry)
        repeat(5_000) { if (tries.isEmpty()) yield() }
        repeat(300) { yield() }
        assertEquals(listOf("id-1"), tries)
        assertEquals(1, outbox.waiting.value)
        outbox.close()

        // Sealed on the phone for that thread; shown again as unsent, with Send now, never queued.
        val again = mutableListOf<AwayEntry>()
        awayRestoreKept(again, 7L, awayReadKept(kept, house, 7L))
        assertEquals(listOf("id-1"), again.map { it.clientId })
        assertTrue(again.single().failed != null && again.single().retryable)
        assertTrue(kept.forChat(house, null).isEmpty())
    }
}
