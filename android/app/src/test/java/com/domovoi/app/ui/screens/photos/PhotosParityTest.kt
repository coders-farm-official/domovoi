package com.domovoi.app.ui.screens.photos

import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.Dispatcher
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.delay
import com.domovoi.app.ui.screens.people.PeopleAdminApi
import com.domovoi.app.net.PersonScope
import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.ApiException
import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.net.ServerChangedException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okio.Buffer
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException
import java.time.YearMonth

/** The order, "Same person?", the face pictures, the small pictures and the
 *  server's notice (PhotosParity.kt). */
class PhotosParityTest {

    private fun json(s: String): JsonElement = DomovoiJson.parseToJsonElement(s)

    private val home = HouseKey("http://home:6369", 1)
    private val cabin = HouseKey("http://cabin:6369", 2)

    // ─── order ───────────────────────────────────────────────────────────

    @Test fun onlyOldestIsSentAndAnUnknownKeptOrderIsNewest() {
        assertEquals(PhotosSort.Newest, PhotosSort.of(null))
        assertEquals(PhotosSort.Newest, PhotosSort.of("sideways"))
        assertEquals(PhotosSort.Oldest, PhotosSort.of("oldest"))
        assertEquals("/api/photos/timeline", timelinePath(null, PhotosSort.Newest))
        assertEquals("/api/photos/timeline?sort=oldest", timelinePath(null, PhotosSort.Oldest))
        assertEquals("/api/photos/timeline?month=2024-07&sort=oldest", timelinePath(YearMonth.of(2024, 7), PhotosSort.Oldest))
        assertEquals(listOf("Newest first", "Oldest first"), PhotosSort.entries.map { it.label })
    }

    // ─── the server's words ──────────────────────────────────────────────

    @Test fun serverTextIsOnePlainCappedLine() {
        assertEquals("a b c", serverText("  a\n\tb\u0007\u202E\u200B c  "))
        assertNull(serverText("\n\u202E "))
        assertNull(serverText(null))
        val long = serverText("x".repeat(5000))!!
        assertEquals(SERVER_TEXT_MAX + 1, long.length)
        assertTrue(long.endsWith("…"))
        // Never half of a surrogate pair.
        assertEquals("😀😀…", serverText("😀".repeat(9), max = 2))
    }

    @Test fun aNoticeIsReadOnlyFromAString() {
        assertEquals("some were kept", noticeFrom(json("""{"notice":"some\nwere kept","faces":2}""")))
        assertNull(noticeFrom(JsonNull))
        assertNull(noticeFrom(json("""{"faces":2}""")))
        assertNull(noticeFrom(json("""{"notice":5}""")))
        assertNull(noticeFrom(json("""{"notice":{"a":"b"}}""")))
        assertNull(noticeFrom(json("""{"notice":""}""")))
    }

    // ─── the forget's warning ────────────────────────────────────────────

    @Test fun confirmMergedGoesOnlyWithTheWarningTheDialogShowed() {
        val yes = json("""{"confirm_merged":true}""")
        val none = JsonObject(emptyMap())
        val ask = ForgetAsk(home, mine = false, name = "Sam", warning = "includes Alex")
        assertEquals(yes, forgetRequest(ask, "includes Alex"))
        assertEquals(none, forgetRequest(ask, "includes Alex and Jo"))
        assertEquals(none, forgetRequest(ask, null))
        assertEquals(none, forgetRequest(ask.copy(warning = null), "includes Alex"))
        assertTrue("includes Alex" in forgetBody("Sam", "includes Alex"))
        assertFalse("includes Alex" in forgetBody("Sam"))
        assertEquals(
            "includes Alex",
            DomovoiJson.decodeFromString(FacePerson.serializer(), """{"id":1,"merged_warning":"includes Alex"}""").merged_warning,
        )
    }

    // ─── small pictures ──────────────────────────────────────────────────

    @Test fun smallPicturesSayTheDashboardsLines() {
        val s = SmallPictures(done = 1200, total = 2000)
        assertTrue(smallShown(s) && smallPolls(s))
        assertEquals("Preparing small pictures: ${count(1200)} of ${count(2000)}", smallLine(s))
        assertEquals("So Photos opens quickly. It waits while the house is busy.", smallReason(s))
        assertEquals("Waiting while music is playing.", smallReason(s.copy(waiting = "music")))
        assertEquals("Waiting while a video is being watched.", smallReason(s.copy(waiting = "video")))
        assertEquals("Waiting while the house is busy with other work.", smallReason(s.copy(waiting = "busy")))
        val paused = s.copy(paused = true, waiting = "music")
        assertEquals("Preparing small pictures is paused.", smallLine(paused))
        assertEquals("So Photos opens quickly. It waits while the house is busy.", smallReason(paused))
        assertEquals("Resume pictures", smallButton(paused))
        assertEquals("Pause pictures", smallButton(s))
        assertTrue(smallShown(paused))
        assertFalse(smallPolls(paused))
        assertFalse(smallShown(SmallPictures(done = 5, total = 5)))
        assertFalse(smallShown(null))
        assertNull(DomovoiJson.decodeFromString(MediaUnderstanding.serializer(), """{"small_pictures":null}""").small_pictures)
    }

    // ─── "Same person?" ──────────────────────────────────────────────────

    private fun side(id: Long, person: Long? = null, name: String? = null) =
        FaceSide(group_id = id, person_id = person, name = name, cover = FaceRow(face_id = id * 10))

    private val pair = FaceSuggestion(side(1), side(2))

    @Test fun onlyUnnamedPairsAreAskedAndEachOnce() {
        val named = FaceSuggestion(side(3, person = 9, name = "Sam"), side(4))
        val alsoNamed = FaceSuggestion(side(5), side(6, name = "Jo"))
        val list = listOf(pair, FaceSuggestion(side(2), side(1)), pair, named, alsoNamed,
            FaceSuggestion(side(7), side(7)), FaceSuggestion(side(0), side(8)))
        assertEquals(listOf(pair), askable(list))
        assertEquals("""{"into":1,"groups":[2]}""", mergeBody(1, 2).toString())
        assertEquals("""{"faces":[10,20]}""", notSameBody(pair).toString())
        assertNull(notSameBody(FaceSuggestion(side(1), side(2).copy(cover = null))))
        assertEquals("abc", undoId(json("""{"undo":"abc"}""")))
        assertNull(undoId(json("""{"undo":""}""")))
        assertNull(undoId(json("""{"undo":7}""")))
        assertNull(undoId(json("""{"undo":"${"x".repeat(65)}"}""")))
    }

    private class House(start: HouseKey) {
        var key = start
        var clock = 1_000L
        val sent = mutableListOf<Triple<String, String, String>>()
        var answer = CompletableDeferred<String>()
        var changed = 0
        val same = SamePerson(
            keyNow = { key },
            now = { clock },
            launch = { block -> CoroutineScope(Dispatchers.Unconfined).launch { block() } },
            send = { path, body, at ->
                sent.add(Triple(path, body.toString(), at))
                DomovoiJson.parseToJsonElement(answer.await())
            },
        )
        fun reply(body: String) {
            val a = answer
            answer = CompletableDeferred()
            a.complete(body)
        }
    }

    @Test fun nothingIsPutTogetherBeforeTheAnswerAndUndoGoesToThatHouse() {
        val h = House(home)
        h.same.yes(pair) { h.changed++ }
        assertTrue(h.same.busy)
        assertNull(h.same.said)
        assertNull(h.same.undo)
        h.same.yes(pair) { h.changed++ }
        assertEquals(1, h.sent.size)
        h.reply("""{"undo":"u1"}""")
        assertEquals("put together", h.same.said)
        assertEquals("u1", h.same.undo?.id)
        assertFalse(h.same.busy)
        assertEquals(1, h.changed)
        h.same.undoMerge { h.changed++ }
        assertNull(h.same.undo)
        h.reply("""{}""")
        assertEquals("undone", h.same.said)
        assertEquals(Triple(MERGE_UNDO_PATH, """{"undo":"u1"}""", home.server), h.sent.last())
    }

    @Test fun aStaleUndoIsNeitherShownNorSentAtAnotherHouseOrForAnotherPerson() {
        for (moved in listOf(cabin, home.copy(generation = 2))) {
            val h = House(home)
            h.same.yes(pair) {}
            h.reply("""{"undo":"u1"}""")
            h.key = moved
            assertNull(h.same.undo)
            assertNull(h.same.said)
            h.same.undoMerge {}
            assertEquals(1, h.sent.size)
        }
    }

    @Test fun anAnswerThatArrivesAtAnotherHouseClaimsNothing() {
        val h = House(home)
        h.same.yes(pair) { h.changed++ }
        h.key = cabin
        assertFalse(h.same.busy)
        h.reply("""{"undo":"u1"}""")
        assertNull(h.same.said)
        assertNull(h.same.undo)
        assertEquals(0, h.changed)
        // The new house is not blocked by the old answer.
        h.same.yes(pair) {}
        assertEquals(cabin.server, h.sent.last().third)
    }

    @Test fun aFailureNeverSaysSuccessAndUndoRunsOut() {
        val h = House(home)
        h.same.yes(pair) {}
        h.answer.completeExceptionally(ApiException(403, "403", body = """{"detail":"only an admin\ncan"}"""))
        assertEquals("not done: only an admin can", h.same.said)
        assertNull(h.same.undo)
        h.answer = CompletableDeferred()
        h.same.yes(pair) {}
        h.reply("""{"undo":"u2"}""")
        h.clock += UNDO_WINDOW_MS
        assertNull(h.same.undo)
        h.same.dismiss()
        assertNull(h.same.said)
    }

    // ─── face pictures ───────────────────────────────────────────────────

    private class Pictures(start: HouseKey) {
        var key = start
        val asked = mutableListOf<Pair<Long, String>>()
        val answers = mutableListOf<CompletableDeferred<String?>>()
        val crops = FaceCrops<String>(
            CoroutineScope(Dispatchers.Unconfined),
            { key },
            // Not cancellable: the drop must hold even when the fetch lands.
            { id, server ->
                asked.add(id to server)
                val a = CompletableDeferred<String?>()
                answers.add(a)
                withContext(NonCancellable) { a.await() }
            },
            max = 3,
        )
    }

    @Test fun aFaceIsAskedOnceAndKept() {
        val p = Pictures(home)
        p.crops.want(1, 0)
        p.crops.want(1, 0)
        assertEquals(1, p.asked.size)
        p.answers[0].complete("one")
        assertEquals("one", p.crops.picture(1))
        p.crops.want(1, 1)
        assertEquals(1, p.asked.size)
    }

    @Test fun aFetchInFlightNeverPutsADroppedPictureBack() {
        val p = Pictures(home)
        p.crops.want(1, 0)
        val before = p.crops.epoch
        p.crops.clear()
        assertTrue(p.crops.epoch > before)
        p.answers[0].complete("old")
        assertNull(p.crops.picture(1))
        assertFalse(p.crops.knows(1))
    }

    @Test fun anotherHouseSeesNoneOfTheseAndAnOldAnswerLandsNowhere() {
        val p = Pictures(home)
        p.crops.want(1, 0)
        p.answers[0].complete("home face")
        p.crops.want(2, 0)
        p.key = cabin
        assertNull(p.crops.picture(1))
        p.answers[1].complete("late")
        p.crops.want(1, 0)
        assertNull(p.crops.picture(2))
        assertEquals(1L to cabin.server, p.asked.last())
    }

    @Test fun a204WaitsForThePushAndAFailureIsNotRetried() {
        val p = Pictures(home)
        p.crops.want(1, 0)
        p.answers[0].complete(null)
        p.crops.want(1, 0)
        assertEquals(1, p.asked.size)
        p.crops.want(1, 1)
        assertEquals(2, p.asked.size)
        p.answers[1].completeExceptionally(IOException("offline"))
        repeat(5) { p.crops.want(1, 1) }
        assertEquals(2, p.asked.size)
    }

    @Test fun aPushThatCameWhileAskingIsNotLost() {
        val p = Pictures(home)
        p.crops.want(1, 0)
        p.crops.want(1, 1)
        p.answers[0].complete(null)
        assertEquals(2, p.asked.size)
        p.answers[1].complete(null)
        assertEquals(2, p.asked.size)
    }

    @Test fun theOldestPictureMakesRoom() {
        val p = Pictures(home)
        for (id in 1L..4L) {
            p.crops.want(id, 0)
            p.answers.last().complete("f$id")
        }
        assertNull(p.crops.picture(1))
        assertEquals("f4", p.crops.picture(4))
    }

    @Test fun thePushNamesAFace() {
        val payload = json("""{"items":[{"kind":"face","library_id":"","path":"42"}]}""")
        assertEquals(listOf(faceIdent(42)), readyIdents(payload))
        assertEquals("/api/faces/face/42/thumb", facePicturePath(42))
    }

    @Test fun aPictureIsNullFor204AndGoesOnlyToItsHouse() {
        val mock = MockWebServer()
        mock.start()
        try {
            val base = mock.url("").toString().trimEnd('/')
            val api = ApiClient({ base })
            mock.enqueue(MockResponse().setResponseCode(204))
            mock.enqueue(MockResponse().setBody(Buffer().write(byteArrayOf(1, 2, 3))))
            mock.enqueue(MockResponse().setBody("x".repeat(20)))
            mock.enqueue(MockResponse().setResponseCode(404))
            runBlocking {
                assertNull(api.picture(facePicturePath(1), base))
                assertArrayEquals(byteArrayOf(1, 2, 3), api.picture(facePicturePath(1), base))
                assertThrows(IOException::class.java) { runBlocking { api.picture(facePicturePath(1), base, maxBytes = 10) } }
                assertThrows(ApiException::class.java) { runBlocking { api.picture(facePicturePath(1), base) } }
                assertThrows(ServerChangedException::class.java) {
                    runBlocking { api.picture(facePicturePath(1), "http://other:6369") }
                }
            }
            assertEquals(4, mock.requestCount)
        } finally {
            mock.shutdown()
        }
    }

    // ─── a person delete's notice ────────────────────────────────────────

    private fun identity(owner: Long?, shared: Boolean = false, room: Boolean = false) = PersonScope.Key.of(
        server = home.server, deviceId = "phone", token = "t", tokenRefused = false, deviceKey = null,
        personId = owner, sharedScreen = shared, roomMode = room,
    )

    private fun shows(n: HouseNotice, scope: PersonScope) = noticeShows(n, home.server, scope.generation.value, scope.key)

    /** The house says whose the phone is BEFORE it answers the delete of
     *  the phone's own person, and the phone registers again after. */
    @Test fun aDeletesNoticeSurvivesTheOwnerChangeThatArrivesFirst() {
        val scope = PersonScope(identity(owner = 7))
        val houseNotice = MutableStateFlow<HouseNotice?>(null)
        val said = mutableListOf<String>()
        var forgotten = 0
        val mock = MockWebServer()
        mock.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                scope.invalidate() // device_owner_changed, ahead of the answer
                return MockResponse().setBody("""{"notice":"some faces stay with Alex"}""")
            }
        }
        mock.start()
        try {
            val base = mock.url("").toString().trimEnd('/')
            val ask = DeleteAsk(home.server, scope.key.personId, personId = 7)
            val notice = runBlocking { PeopleAdminApi(ApiClient({ base })).forget(7, emptyMap(), base) }
            deleteSaid(ask, notice, "forgot Sam", home.server, scope.key, houseNotice, { said.add(it) }) { forgotten++ }
        } finally {
            mock.shutdown()
        }
        scope.update(identity(owner = null)) // the registration lands
        val held = houseNotice.value!!
        assertEquals("some faces stay with Alex", held.text)
        assertTrue(shows(held, scope))
        assertTrue(said.isEmpty())
        assertEquals(1, forgotten)
        // Someone else switches in: not theirs to read.
        scope.update(identity(owner = 9))
        assertFalse(shows(held, scope))
    }

    @Test fun aNoticeIsNeverShownToAnotherPersonOrOnASharedScreenOrRoom() {
        val n = HouseNotice(home.server, NoticeFor.Owner(3), "x")
        assertTrue(noticeShows(n, home.server, 1, identity(3)))
        assertFalse(noticeShows(n, home.server, 1, identity(4)))
        assertFalse(noticeShows(n, home.server, 1, identity(null)))
        assertFalse(noticeShows(n, cabin.server, 1, identity(3)))
        assertFalse(noticeShows(n, home.server, 1, identity(3, shared = true)))
        assertFalse(noticeShows(n, home.server, 1, identity(3, room = true)))
        assertFalse(noticeShows(n, home.server, 1, identity(3), shared = true))
        val face = n.copy(audience = NoticeFor.Asker(5))
        assertTrue(noticeShows(face, home.server, 5, identity(3)))
        assertFalse(noticeShows(face, home.server, 6, identity(3)))
    }

    @Test fun forgotIsNotSaidToSomeoneWhoSwitchedInOrAtAnotherHouse() {
        val ask = DeleteAsk(home.server, ownerAtTap = 3, personId = 7)
        val houseNotice = MutableStateFlow<HouseNotice?>(null)
        val said = mutableListOf<String>()
        fun answer(server: String, owner: Long?, notice: String? = null) =
            deleteSaid(ask, notice, "forgot Sam", server, identity(owner), houseNotice, { said.add(it) }) {}
        answer(home.server, 9)
        answer(cabin.server, 3, notice = "kept")
        assertTrue(said.isEmpty())
        assertNull(houseNotice.value)
        answer(home.server, 3)
        assertEquals(listOf("forgot Sam"), said)
        // Deleting the phone's own person: said before and after it registers again.
        val own = DeleteAsk(home.server, ownerAtTap = 7, personId = 7)
        for (owner in listOf(7L, null)) {
            deleteSaid(own, null, "forgot me", home.server, identity(owner), houseNotice, { said.add(it) }) {}
        }
        assertEquals(listOf("forgot Sam", "forgot me", "forgot me"), said)
    }

    @Test fun theAdminsOwnSignOutClearsTheNotice() = runBlocking {
        val houseNotice = MutableStateFlow<HouseNotice?>(HouseNotice(home.server, NoticeFor.Owner(null), "x"))
        var signedOut = false
        signOutByChoice(houseNotice) { signedOut = true }
        assertNull(houseNotice.value)
        assertTrue(signedOut)
    }

    @Test fun theCountIsReadOnlyWhileTheScreenIsVisible() = runBlocking {
        val visible = MutableStateFlow(false)
        var reads = 0
        val job = launch { pollWhileVisible(visible, 5) { reads++ } }
        delay(60)
        assertEquals(0, reads)
        visible.value = true
        withTimeout(5_000) { while (reads < 2) delay(5) }
        visible.value = false
        delay(30)
        val then = reads
        delay(60)
        assertEquals(then, reads)
        job.cancel()
    }

    /** The house's forget notes, several at once, are shown whole. */
    @Test fun aLongNoticeFromTheHouseIsNotCut() {
        val name = "Alexandria Montgomery-Vance"
        val note = "$name’s faces were put together with $name’s in the last day, so they are filed under $name " +
            "and were not removed. To remove them, open $name and split them off as $name, then forget $name again."
        val notice = "$note $note"
        assertTrue(notice.length in 401..SERVER_TEXT_MAX)
        assertEquals(notice, serverText(notice))
    }

    // ─── a released house (1.6.1) and a newer one ────────────────────────

    @Test fun aReleasedHouseGetsNoOrderNoSmallPicturesAndTheOldCrop() {
        // v1.6.1 web/backend/api/media_understanding.py get_state: no small_pictures key.
        val old = muFrom(json("""{"settings":{"enabled":true,"faces":true},"progress":{},"libraries":[],"excluded":[]}"""))
        assertFalse(old.current)
        assertFalse(smallShown(old.small_pictures))
        val idle = muFrom(json("""{"settings":{},"small_pictures":null}"""))
        assertTrue(idle.current)
        assertTrue(muFrom(json("""{"small_pictures":{"paused":false,"done":1,"total":2}}""")).current)

        val face = FaceRow(face_id = 5, library_id = "core:pictures", rel_path = "a b.jpg")
        val cut = faceAsk(face, serverCrops = false)
        assertTrue(cut.cut)
        assertEquals("/api/images/thumb?library_id=core%3Apictures&path=a+b.jpg&size=l", cut.path.replace("%20", "+"))
        assertEquals(thumbIdent("core:pictures", "a b.jpg", false, "l"), cut.ident)
        assertEquals(FaceAsk("/api/faces/face/5/thumb", faceIdent(5), false), faceAsk(face, serverCrops = true))
        assertNull(serverCrops(null, failed = false))
        assertEquals(false, serverCrops(null, failed = true))
        assertEquals(false, serverCrops(old.current, failed = false))
        assertEquals(true, serverCrops(idle.current, failed = true))
    }

    /** 1.6.1's forget answers without a notice, its delete with a `204`, and
     *  its People list has no merged_warning. */
    @Test fun aReleasedHouseSaysNoNoticeAndSendsNoConfirmation() {
        assertNull(noticeFrom(json("""{"person_id":3,"faces":4,"groups":1,"denylisted":1}""")))
        assertNull(noticeFrom(JsonNull))
        val p = DomovoiJson.decodeFromString(FacePerson.serializer(), """{"id":1,"name":"Sam","faces":4,"confirmed":2,"group_id":9}""")
        assertNull(p.merged_warning)
        assertEquals(JsonObject(emptyMap()), forgetRequest(ForgetAsk(home, false, "Sam", p.merged_warning), p.merged_warning))
    }

    @Test fun theOldCutStaysInsideThePhoto() {
        for (box in listOf(listOf(0.45, 0.45, 0.1, 0.1), listOf(0.0, 0.0, 0.1, 0.1), listOf(0.95, 0.95, 0.2, 0.2), emptyList())) {
            val (x, y, w, h) = faceRegion(box, 1000, 3).toList()
            assertTrue(x >= 0 && y >= 0 && w >= 1 && h >= 1 && x + w <= 1000 && y + h <= 3)
        }
    }

    @Test fun theOldCutIsHeldAndDroppedLikeTheServersOwn() {
        val p = Pictures(home)
        val answer = CompletableDeferred<String?>()
        p.crops.want(1, 0) { withContext(NonCancellable) { answer.await() } }
        p.crops.clear()
        answer.complete("cut")
        assertNull(p.crops.picture(1))
        assertTrue(p.asked.isEmpty())
    }

    @Test fun aFaceThatLeftTheScreenNoLongerEnablesAnything() {
        val drawn = DrawnFaces()
        assertFalse(drawn.any())
        drawn.shown(1, true)
        drawn.shown(2, false)
        assertTrue(drawn[1] && drawn.any())
        assertFalse(drawn.any { it != 1L })
        drawn.gone(1)
        assertFalse(drawn[1])
        assertFalse(drawn.any())
    }
}
