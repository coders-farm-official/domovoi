package com.domovoi.app.away

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Test
import java.util.Base64

/** `chat.history`'s `person_id`, read from the real [AwayClient]'s replies, joined as the chat screen does. */
class AwayHistoryPersonTest {
    private fun page(id: Int, person: String?, more: Boolean) =
        """{"thread":{"id":7},"messages":[{"id":$id,"role":"user","content":"m$id"}],"more":$more""" +
            (if (person == null) "" else ""","person_id":$person""") + "}"

    /** What the screen does with each reply: the real client's replies, fed to [AwayHistoryReads]
     *  as the screen does (the first the newest page, the rest older: before = the oldest id so far). */
    private fun obj(s: String) = kotlinx.serialization.json.Json.parseToJsonElement(s) as kotlinx.serialization.json.JsonObject

    /** The real client's replies, fed to [AwayHistoryReads] as the screen does: the first is the
     *  newest page, the rest older ones. */
    private fun read(vararg pages: String): AwayListPerson = runBlocking {
        val answers = ArrayDeque(pages.toList())
        FakeHouse { c ->
            while (true) {
                val m = c.next(10_000) ?: return@FakeHouse
                if (m.kind != AwayWire.REQ) continue
                c.send(AwayWire.RESP, m.req, answers.removeFirst())
            }
        }.use { fake ->
            val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
            val e = AwayEnrolment(
                torPrivate = Base64.getEncoder().encodeToString(Curve25519.newPrivate()),
                noisePrivate = Base64.getEncoder().encodeToString(Curve25519.newPrivate()),
                onion = "a".repeat(56) + ".onion", port = 80,
                houseNoisePub = AwayKeys.b64url(fake.housePublic), proto = 1,
            )
            val s = AwaySession(AwaySessionTest.Loop(fake), { e }, "1.5.0", scope)
            s.acquire()
            try {
                val reads = AwayHistoryReads()
                var before: Long? = null
                var said: AwayListPerson = AwayListPerson.Absent
                for (i in pages.indices) {
                    said = reads.onPage(before, s.client.history(7, before))
                    before = 1L
                }
                said
            } finally {
                s.stopNow().join()
            }
        }
    }

    @Test fun absentNullAndAnIdAreEachRead() {
        assertEquals(AwayListPerson.Absent, read(page(2, null, false)))
        assertEquals(AwayListPerson.Nobody, read(page(2, "null", false)))
        assertEquals(AwayListPerson.Person(12), read(page(2, "12", false)))
    }

    @Test fun pagesThatAgreeKeepTheirPerson() {
        assertEquals(AwayListPerson.Person(12), read(page(5, "12", true), page(2, "12", false)))
    }

    @Test fun pagesThatDisagreeReadAsMixed() {
        assertEquals(AwayListPerson.Mixed, read(page(5, "12", true), page(2, "13", false)))
        assertEquals(AwayListPerson.Mixed, read(page(5, "12", true), page(2, null, false)))
        assertEquals(AwayListPerson.Mixed, read(page(5, null, true), page(2, "12", false)))
        assertEquals(AwayListPerson.Mixed, read(page(5, "null", true), page(2, "12", false)))
    }

    @Test fun aNewestPageStartsANewRead() {
        val reads = AwayHistoryReads()
        assertEquals(AwayListPerson.Person(5), reads.onPage(null, obj(page(5, "5", true))))
        assertEquals(AwayListPerson.Mixed, reads.onPage(3L, obj(page(2, "6", false))))
        // The newest page read again (a reply came) forgets the old read.
        assertEquals(AwayListPerson.Person(6), reads.onPage(null, obj(page(7, "6", false))))
        assertEquals(AwayListPerson.Person(6), reads.onPage(3L, obj(page(2, "6", false))))
    }
}
