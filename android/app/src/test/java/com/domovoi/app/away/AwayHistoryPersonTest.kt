package com.domovoi.app.away

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Test
import java.util.Base64

/** `chat.history`'s `person_id`, read through the real [AwayClient] page loop. */
class AwayHistoryPersonTest {
    private fun page(id: Int, person: String?, more: Boolean) =
        """{"thread":{"id":7},"messages":[{"id":$id,"role":"user","content":"m$id"}],"more":$more""" +
            (if (person == null) "" else ""","person_id":$person""") + "}"

    private fun read(vararg pages: String): AwayHistoryRead = runBlocking {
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
                s.client.historyPages(7, maxPages = pages.size)
            } finally {
                s.stopNow().join()
            }
        }
    }

    @Test fun absentNullAndAnIdAreEachRead() {
        assertEquals(AwayListPerson.Absent, read(page(2, null, false)).person)
        assertEquals(AwayListPerson.Nobody, read(page(2, "null", false)).person)
        assertEquals(AwayListPerson.Person(12), read(page(2, "12", false)).person)
    }

    @Test fun pagesThatAgreeKeepTheirPersonAndJoinOldestFirst() {
        val r = read(page(5, "12", true), page(2, "12", false))
        assertEquals(AwayListPerson.Person(12), r.person)
        assertEquals(2, r.messages.size)
    }

    @Test fun pagesThatDisagreeReadAsMixed() {
        assertEquals(AwayListPerson.Mixed, read(page(5, "12", true), page(2, "13", false)).person)
        assertEquals(AwayListPerson.Mixed, read(page(5, "12", true), page(2, null, false)).person)
        assertEquals(AwayListPerson.Mixed, read(page(5, null, true), page(2, "12", false)).person)
        assertEquals(AwayListPerson.Mixed, read(page(5, "null", true), page(2, "12", false)).person)
    }
}
