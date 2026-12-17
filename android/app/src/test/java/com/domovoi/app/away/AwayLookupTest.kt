package com.domovoi.app.away

import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

/**
 * 1.6.0: answering a web-lookup card from away (`chat.lookup`): the request
 * carries exactly its keys, the reply streams like a send's, the one-reply
 * lock holds for it, and each refusal has its own plain line.
 */
class AwayLookupTest {
    private val phone = Curve25519.newPrivate()

    private suspend fun connect(house: FakeHouse) =
        AwayConnection.open(house.stream(), phone, house.housePublic, "1.6.0", timeoutMs = 5_000)

    @Test fun theRequestCarriesExactlyItsKeys() {
        val r = AwayWire.lookup(12, 34, "once")
        assertEquals(setOf("op", "chat_id", "message_id", "decision"), r.keys)
        assertEquals("chat.lookup", r["op"]!!.jsonPrimitive.content)
        assertEquals("34", r["message_id"]!!.jsonPrimitive.content)
        for (d in listOf("once", "chat", "no")) assertEquals(d, AwayWire.lookup(1, 2, d)["decision"]!!.jsonPrimitive.content)
        assertTrue(runCatching { AwayWire.lookup(1, 2, "always") }.isFailure)
    }

    @Test fun theReplyStreamsLikeASend() = runBlocking {
        val seen = LinkedBlockingQueue<String>()
        FakeHouse { c ->
            val m = c.next()!!
            seen.add(m.text)
            c.send(AwayWire.RESP, m.req, """{"chat_id":12,"message_id":34}""")
            c.send(AwayWire.EVENT, m.req, """{"type":"delta","text":"Tides are "}""")
            c.send(AwayWire.EVENT, m.req, """{"type":"delta","text":"caused by the moon."}""")
            c.send(AwayWire.EVENT, m.req, """{"type":"done","message":{"id":35,"role":"assistant","content":"Tides are caused by the moon."}}""")
            c.next()
        }.use { house ->
            val conn = connect(house)
            val client = AwayClient { conn }
            val updates = client.lookup(12, 34, "chat").toList()
            val stored = updates.first() as SendUpdate.Stored
            assertEquals(12L, stored.chatId)
            assertEquals(34L, stored.messageId)
            assertEquals("Tides are caused by the moon.", updates.filterIsInstance<SendUpdate.Delta>().joinToString("") { it.text })
            assertTrue(updates.last() is SendUpdate.Done)
            assertFalse(client.replyHeld)
            assertTrue(seen.poll(5, TimeUnit.SECONDS)!!.contains("\"decision\":\"chat\""))
        }
    }

    @Test fun eachRefusalHasItsOwnPlainLine() = runBlocking {
        for (code in listOf("already_answered", "not_found", "busy", "ai_off")) {
            FakeHouse { c ->
                val m = c.next()!!
                c.send(AwayWire.ERR, m.req, """{"code":"$code","detail":""}""")
                c.next()
            }.use { house ->
                val conn = connect(house)
                val client = AwayClient(log = {}) { conn }
                val r = client.lookup(1, 2, "once").toList().single() as SendUpdate.Refused
                assertEquals(code, r.code)
                assertFalse(client.replyHeld)
            }
        }
        assertEquals("That was already answered.", AwayText.forLookupErr("already_answered"))
        assertEquals("That question isn't there any more.", AwayText.forLookupErr("not_found"))
        assertEquals(AwayText.BUSY, AwayText.forLookupErr("busy"))
        assertEquals(AwayText.AI_OFF, AwayText.forLookupErr("ai_off"))
        assertEquals("The house's own sentence.", AwayText.forLookupErr("ai_off", "The house's own sentence."))
        assertEquals(AwayText.WRONG, AwayText.forLookupErr("something_new"))
    }

    @Test fun theButtonsShowOnlyOnAHouseThatTakesTheAnswer() {
        // An older house (no lookup_cards): the card says it works at home.
        assertEquals(AwayText.LOOKUP_AT_HOME, AwayText.lookupUnanswerable(lookupCards = false, writable = true))
        // A chat this phone only reads: no buttons that can't act.
        assertEquals(AwayText.LOOKUP_READ_ONLY, AwayText.lookupUnanswerable(lookupCards = true, writable = false))
        assertNull(AwayText.lookupUnanswerable(lookupCards = true, writable = true))
        assertEquals("allowed_once", AwayText.lookupState("once"))
        assertEquals("allowed_chat", AwayText.lookupState("chat"))
        assertEquals("declined", AwayText.lookupState("no"))
    }

    /** The carrier names the house of the connection that carried the request. */
    @Test fun aCarrierTakesTheConnectionsHouseForSendStreamAndLookup() = runBlocking {
        FakeHouse { c ->
            while (true) {
                val m = c.next() ?: break
                c.send(AwayWire.RESP, m.req, """{"chat_id":1,"message_id":2}""")
                c.send(AwayWire.EVENT, m.req, """{"type":"done","message":{"id":3,"role":"assistant","content":"ok"}}""")
            }
        }.use { house ->
            val conn = connect(house).also { it.house = "A" }
            val client = AwayClient(log = {}) { conn }
            val sent = AwayCarrier()
            client.send(1, "hi", via = sent).toList()
            assertEquals("A", sent.house)
            val streamed = AwayCarrier()
            client.stream(1, streamed).toList()
            assertEquals("A", streamed.house)
            val looked = AwayCarrier()
            client.lookup(1, 2, "once", looked).toList()
            assertEquals("A", looked.house)
        }
    }

    @Test fun aRequestThatNeverGotAConnectionLeavesTheCarrierNull() = runBlocking {
        val client = AwayClient(log = {}) { throw AwayDropped(null) }
        val via = AwayCarrier()
        assertEquals(listOf(SendUpdate.Dropped(null)), client.send(1, "hi", via = via).toList())
        assertEquals(listOf(SendUpdate.Dropped(null)), client.stream(1, via).toList())
        assertEquals(listOf(SendUpdate.Dropped(null)), client.lookup(1, 2, "once", via).toList())
        assertNull(via.house)
    }
}
