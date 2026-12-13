package com.domovoi.app.friendhouses

import com.domovoi.app.net.ApiClient
import com.domovoi.app.net.DomovoiJson
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.CopyOnWriteArrayList

/**
 * Photos and files between friend houses (1.6.0, P2/P3) on the phone: the
 * server's shapes (domovoi/friend_houses/shares.py `_row`, `_public`,
 * `events`, `unread`), the card's controls from its flags alone, the
 * "Send to a friend" gate, the paths and bodies the phone sends, and the
 * notice and counts read from the status.
 */
class FriendSharesTest {
    private val sid = "0a".repeat(16)
    private val sid2 = "1b".repeat(16)

    /** An offer as the core lists it to a linked adult (not an admin). */
    private val offerRow = """{"id":"$sid","direction":"in","purpose":"photos","friend_id":"fthem","friend_name":"The Smiths",
        "album":true,"space_id":"${"cc".repeat(16)}","person":null,"sender_name":"Ana","state":"offered","reason":null,
        "item_count":12,"items_done":0,"total_bytes":41943040,"bytes_done":0,"note":"From the beach","resize":true,
        "album_name":null,"album_id":null,"left_out":0,"accepted_by":null,"declined_by":null,"cancelled_by":null,
        "created_at":"2026-12-08T10:00:00+00:00","updated_at":"2026-12-08T10:00:00+00:00","finished_at":null,
        "expires_at":"2026-12-22T10:00:00+00:00","live":true,"held":0,"ready":true,"new":false,
        "text":"Ana at The Smiths wants to share 12 photos (40 MB)","data_cap_line":"This uses about 6% of what's left this month.",
        "size_text":"40 MB","needs_sender_ok":true,"sender_question":"Allow Ana at The Smiths to send photos and files here?",
        "default_album_name":"From The Smiths: Beach","can_cancel":true,"can_answer":true,"can_allow_sender":false}"""

    private val outRow = """{"id":"$sid2","direction":"out","purpose":"files","friend_id":"fthem","friend_name":"The Smiths",
        "album":false,"state":"moving","item_count":4,"items_done":1,"total_bytes":4096,"bytes_done":1024,"live":true,
        "new":false,"text":"Sending 4 files to The Smiths","can_cancel":true,"can_approve":false}"""

    @Test fun aListParsesAsTheCoreSendsIt() {
        val list = DomovoiJson.decodeFromString(FhShares.serializer(),
            """{"shares":[$offerRow,$outRow],"next_cursor":"2026-12-08T10:00:00+00:00_$sid","can_accept":true,"admin":false}""")
        val (offer, out) = list.shares
        assertEquals("The Smiths", offer.friendName)
        assertTrue(offer.canAnswer && offer.needsSenderOk && !offer.canAllowSender)
        assertEquals("From The Smiths: Beach", offer.defaultAlbumName)
        assertEquals("This uses about 6% of what's left this month.", offer.dataCapLine)
        assertEquals("files", out.purpose)
        assertFalse(out.canAnswer)
        assertEquals("2026-12-08T10:00:00+00:00_$sid", list.nextCursor)
        assertTrue(list.canAccept)
    }

    @Test fun theCardsControlsFollowTheFlagsOnly() {
        val list = DomovoiJson.decodeFromString(FhShares.serializer(), """{"shares":[$offerRow,$outRow]}""").shares
        // A first sender, and this phone isn't an admin: no Accept to press,
        // the question and "an admin answers" said instead; Decline and
        // Later stay; no Cancel while it can be answered.
        val a = FhCardActions.of(list[0])
        assertTrue(a.answer && a.adminMustAllow && !a.allowSenderBox && a.albumName)
        assertFalse(a.canAccept(allowTicked = true))
        assertFalse(a.cancel)
        // An admin: the tick-box, and Accept once it is ticked.
        val admin = FhCardActions.of(list[0].copy(canAllowSender = true))
        assertTrue(admin.allowSenderBox && !admin.adminMustAllow)
        assertFalse(admin.canAccept(allowTicked = false))
        assertTrue(admin.canAccept(allowTicked = true))
        // A known sender: Accept straight away.
        assertTrue(FhCardActions.of(list[0].copy(needsSenderOk = false)).canAccept(allowTicked = false))
        // A child or a shared screen (can_answer false): nothing to answer.
        val child = FhCardActions.of(list[0].copy(canAnswer = false, canCancel = false))
        assertFalse(child.answer || child.cancel || child.canAccept(true))
        // Out, moving: Cancel, no answer, approve only when the server says.
        val out = FhCardActions.of(list[1])
        assertTrue(out.cancel && !out.answer && !out.approve)
        assertTrue(FhCardActions.of(list[1].copy(canApprove = true, state = "checking")).approve)
        assertFalse(FhCardActions.of(list[1].copy(canCancel = false)).cancel)
    }

    @Test fun theAcceptBodyCarriesOnlyWhatTheServerAskedFor() {
        val s = DomovoiJson.decodeFromString(FhShare.serializer(), offerRow)
        assertEquals("""{"album_name":"Beach here"}""", fhAcceptBody(s, "  Beach here ", allowSender = true).toString())
        assertEquals("""{"album_name":"Beach here","allow_sender":true}""",
            fhAcceptBody(s.copy(canAllowSender = true), "Beach here", allowSender = true).toString())
        assertEquals("{}", fhAcceptBody(s.copy(album = false, needsSenderOk = false), "ignored", allowSender = true).toString())
        assertEquals("x".repeat(80), fhAcceptBody(s, "x".repeat(200), false)["album_name"]!!.let { (it as JsonPrimitive).content })
    }

    @Test fun theListSplitsAndOnlyNewArrivalsAreMarkedSeen() {
        val done = FhShare(id = sid2, direction = "in", state = "done", new = true)
        val offer = FhShare(id = sid, direction = "in", state = "offered", canAnswer = true)
        val bad = FhShare(id = "nope", direction = "in", state = "done", new = true)
        val (waiting, rest) = fhShareSplit(listOf(done, offer, bad))
        assertEquals(listOf(offer), waiting)
        assertEquals(listOf(done), rest)
        assertEquals(listOf(sid2), fhNewIds(listOf(done, offer, bad, done.copy(direction = "out", id = sid))))
    }

    @Test fun sendToAFriendOnlyWithCanShareAndNeverOnAReceivedPhoto() {
        val yes = FhShareAvailable(canShare = true, friends = listOf(FhShareFriend("f1", "The Smiths", ready = true), FhShareFriend("f2", "The Patels", ready = false)))
        assertTrue(fhMaySendPhoto(yes, received = false))
        assertFalse(fhMaySendPhoto(yes, received = true))
        assertFalse(fhMaySendPhoto(yes.copy(canShare = false), received = false))
        assertFalse(fhMaySendPhoto(null, received = false))
        assertEquals(listOf("f1"), fhReadyFriends(yes).map { it.id })
    }

    @Test fun theStatusCarriesTheShareCountsAndTheNotice() {
        fun st(extra: String) = DomovoiJson.decodeFromString(FhStatus.serializer(), """{"status":"on","unread":1$extra}""")
        assertEquals(FhSharesUnread(2, 1, 3), fhSharesUnread(st(""","shares_unread":{"offers":2,"arrived":1,"total":3}""")))
        // An older server, or a value this build can't read: none, and the status still reads.
        assertNull(fhSharesUnread(st("")))
        assertNull(fhSharesUnread(st(""","shares_unread":"lots"""")))
        assertNull(fhSharesUnread(st(""","shares_unread":{"total":"3"}""")))
        val notice = fhNotice(st(""","notice":{"kind":"unfriended","text":"The Smiths removed you as a friend.","at":"2026-12-08T10:00:00+00:00"}"""))
        assertEquals(FhNotice("unfriended", "The Smiths removed you as a friend.", "2026-12-08T10:00:00+00:00"), notice)
        assertNull(fhNotice(st(""","notice":null""")))
        assertNull(fhNotice(st(""","notice":{"kind":"unfriended","text":"  "}""")))
        // The unfriended notice is what makes the lists read again.
        assertEquals("2026-12-08T10:00:00+00:00|The Smiths removed you as a friend.", fhUnfriendedKey(notice))
        assertNull(fhUnfriendedKey(FhNotice("invite_closed", "Your friend file closed.", null)))
        assertNull(fhUnfriendedKey(null))
    }

    @Test fun anEventsNotificationIsItsTextOnly() {
        val ev = DomovoiJson.decodeFromString(FhShareEvents.serializer(), """{"events":[
            {"kind":"share_offer","id":"$sid","friend_id":"fthem","friend_name":"The Smiths","sender_name":"Ana","count":2,
             "album":false,"at":"2026-12-08T10:00:00+00:00","purpose":"files","text":"Ana at The Smiths wants to send you 2 files\u0007"},
            {"kind":"share_arrived","id":"$sid2","count":3,"text":"3 photos from The Smiths arrived"},
            {"kind":"share_party","id":"$sid","text":"something new"}],
            "unread":{"offers":1,"arrived":1,"total":2}}""")
        assertEquals(FhSharesUnread(1, 1, 2), ev.unread)
        val note = FhNotify.noteForShare(ev.events[0], "read")!!
        assertEquals("Friend houses", note.title)
        assertEquals("Ana at The Smiths wants to send you 2 files", note.text)
        assertEquals("share:$sid", note.house)
        assertTrue(note.share)
        assertEquals("files", ev.events[0].purpose)
        assertEquals("3 photos from The Smiths arrived", FhNotify.noteForShare(ev.events[1], "read")!!.text)
        // A kind this build can't say, a bad id, no words: no notification.
        assertNull(FhNotify.noteForShare(ev.events[2], "read"))
        assertNull(FhNotify.noteForShare(ev.events[1].copy(id = "../x"), "read"))
        assertNull(FhNotify.noteForShare(ev.events[1].copy(text = "\u0007"), "read"))
    }

    /** Testing N-1: the friend's alert level, as for messages. */
    @Test fun aSharesNotificationFollowsTheFriendsAlertLevel() {
        val offer = FhShareEvent(kind = "share_offer", id = sid, friendId = "fthem", friendName = "The Smiths\u202E",
            senderName = "Ana", count = 2, purpose = "files", text = "Ana at The Smiths wants to send you 2 files")
        val arrived = offer.copy(kind = "share_arrived", purpose = "photos", text = "2 photos from The Smiths arrived")
        // inbox (the default), no level, a level this build doesn't know: nothing.
        for (level in listOf("inbox", null, "shout")) {
            assertNull(level, FhNotify.noteForShare(offer, level))
            assertNull(level, FhNotify.noteForShare(arrived, level))
        }
        // sender: the house and photos or files only; no person, no count.
        val s = FhNotify.noteForShare(offer, "sender")!!
        assertEquals("Friend houses", s.title)
        assertEquals("An offer of files from The Smiths", s.text)
        assertEquals("share:$sid", s.house)
        assertEquals("Photos from The Smiths arrived", FhNotify.noteForShare(arrived, "sender")!!.text)
        // An older server with no purpose: photos.
        assertEquals("An offer of photos from The Smiths", FhNotify.noteForShare(offer.copy(purpose = null), "sender")!!.text)
        assertEquals("An offer of photos from a friend house", FhNotify.noteForShare(offer.copy(purpose = null, friendName = " "), "sender")!!.text)
        // read: the server's sentence.
        assertEquals("Ana at The Smiths wants to send you 2 files", FhNotify.noteForShare(offer, "read")!!.text)
    }

    /** Testing W-1: the cards inside a friend's conversation. */
    @Test fun aConversationShowsThatFriendsWaitingMovingOrNewShares() {
        val offer = FhShare(id = sid, friendId = "fthem", canAnswer = true, state = "offered")
        val moving = FhShare(id = sid2, friendId = "fthem", live = true, state = "moving")
        val newDone = FhShare(id = "2c".repeat(16), friendId = "fthem", new = true, state = "done")
        val oldDone = FhShare(id = "3d".repeat(16), friendId = "fthem", state = "done")
        val other = FhShare(id = "4e".repeat(16), friendId = "fother", canAnswer = true, state = "offered")
        assertEquals(listOf(offer, moving, newDone), fhConversationShares(listOf(offer, moving, newDone, oldDone, other), "fthem"))
        assertTrue(fhConversationShares(listOf(offer), null).isEmpty())
        assertTrue(fhConversationShares(listOf(offer.copy(id = "bad")), "fthem").isEmpty())
        assertEquals("/api/friend-houses/shares?friend_id=fthem", FhSharePaths.list(friendId = "fthem"))
        assertEquals("/api/friend-houses/shares?friend_id=fthem&cursor=a_b", FhSharePaths.list("a_b", "fthem"))
        assertEquals("/api/friend-houses/shares", FhSharePaths.list(friendId = "../x"))
        assertFalse(FhSharePaths.isFriendId("F1"))
    }

    @Test fun aConversationReadsOnlyThatFriendsShares() = runBlocking {
        ok("GET", "/api/friend-houses/shares?friend_id=fthem", """{"shares":[$offerRow]}""")
        assertEquals(sid, api.listFor("fthem").shares.single().id)
        assertEquals("GET /api/friend-houses/shares?friend_id=fthem", seen.single().let { "${it.method} ${it.path}" })
        assertTrue(runCatching { api.listFor("../available") }.isFailure)
    }

    /** Testing wording: plain kinds, never a MIME type. */
    @Test fun aFilesOfferSaysPlainKinds() {
        assertEquals("script", fhPlainKind("run.sh", "text/x-sh"))
        assertEquals("script", fhPlainKind("run", "text/x-sh"))
        assertEquals("picture", fhPlainKind("cat.JPG", "image/jpeg"))
        assertEquals("picture", fhPlainKind("cat", "image/heic"))
        assertEquals("PDF", fhPlainKind("letter.pdf", "application/pdf"))
        assertEquals("document", fhPlainKind("letter.docx", ""))
        assertEquals("spreadsheet", fhPlainKind("sums", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))
        assertEquals("program", fhPlainKind("setup.exe", "application/x-msdownload"))
        assertEquals("program", fhPlainKind("app", "application/vnd.android.package-archive"))
        assertEquals("archive", fhPlainKind("photos.zip", "application/zip"))
        assertEquals("text", fhPlainKind("notes.txt", "text/plain"))
        assertEquals("text", fhPlainKind("notes", "text/plain; charset=utf-8"))
        assertEquals("video", fhPlainKind("clip.mov", null))
        assertEquals("audio", fhPlainKind("song", "audio/mpeg"))
        assertEquals("web page", fhPlainKind("page.html", "text/html"))
        assertEquals("file", fhPlainKind("thing", "application/octet-stream"))
        assertEquals("file", fhPlainKind(".bashrc", ""))
        assertEquals("run.sh · script · 2 KB",
            FhShareWords.fileLine(FhShareItem(name = "run.sh", type = "text/x-sh", size = 2048)) { "${it / 1024} KB" })
    }

    /** Testing W-2: the server says Documents → From <friend>; Files lists
     *  what isn't a document in Other, in the same folder. */
    @Test fun whatIsntADocumentIsSaidToBeInOther() {
        val doc = { n: String -> n.endsWith(".pdf") || n.endsWith(".txt") }
        assertNull(FhShareWords.otherLine("Birch House", listOf("a.pdf", "b.txt"), doc))
        assertEquals("In Files, it is in Other → From Birch House.", FhShareWords.otherLine("Birch House", listOf("cat.jpg"), doc))
        assertEquals("In Files, they are in Other → From Birch House.", FhShareWords.otherLine("Birch House", listOf("cat.jpg", "dog.png"), doc))
        assertEquals("In Files, what isn’t a document is in Other → From Birch House.",
            FhShareWords.otherLine("Birch House", listOf("cat.jpg", "a.pdf"), doc))
        assertNull(FhShareWords.otherLine("Birch House", emptyList(), doc))
    }

    /** Testing wording: an arrived album named "From Birch House" says it once. */
    @Test fun anArrivedAlbumsHeaderSaysWhoOnce() {
        val s = FhShare(direction = "in", friendName = "Birch House", albumName = "From Birch House", state = "done")
        assertEquals("From Birch House", FhShareWords.header(s))
        assertEquals("From Birch House · Beach", FhShareWords.header(s.copy(albumName = "From Birch House: Beach")))
        assertEquals("From Birch House · From Birch Houses", FhShareWords.header(s.copy(albumName = "From Birch Houses")))
        assertEquals("From Birch House · Summer", FhShareWords.header(s.copy(albumName = "Summer")))
        // Out: the album is ours, named as we like.
        assertEquals("To Birch House · From Birch House", FhShareWords.header(s.copy(direction = "out")))
    }

    @Test fun theWordsAreTheWebs() {
        val s = FhShare(direction = "in", friendName = "The Smiths", albumName = "Beach", itemCount = 10, itemsDone = 3,
            totalBytes = 40, bytesDone = 12, live = true, state = "moving")
        assertEquals("From The Smiths · Beach", FhShareWords.header(s))
        assertEquals("To The Smiths", FhShareWords.header(s.copy(direction = "out", albumName = null)))
        assertEquals("3 of 10 photos · 12 B of 40 B", FhShareWords.progress(s) { "$it B" })
        assertEquals("1 of 1 file", FhShareWords.progress(s.copy(purpose = "files", itemCount = 1, itemsDone = 1, totalBytes = 0)) { "" })
        assertNull(FhShareWords.progress(s.copy(live = false, state = "declined")) { "" })
        assertEquals(0.3f, FhShareWords.fraction(s)!!, 0.001f)
        assertNull(FhShareWords.fraction(s.copy(live = false)))
        assertEquals("Sent: 3 photos. 1 waits for an admin to approve it. 1 photo came from a friend house.",
            FhShareWords.sent(FhPhotoSent(count = 3, checking = 1, leftOut = listOf("1 photo came from a friend house."))))
        assertEquals("Sent: 1 photo.", FhShareWords.sent(FhPhotoSent(count = 1)))
        assertEquals("2 photos, about 3 MB.", FhShareWords.previewLine(FhPhotoPreview(count = 2, estimateBytes = FhEstimate(3_000_000, 9_000_000)), smaller = true))
        assertEquals("From a friend house", FhShareWords.from(" "))
    }

    @Test fun onlyAShareIdGoesIntoAPath() {
        assertEquals("/api/friend-houses/shares/$sid/accept", FhSharePaths.action(sid, "accept"))
        assertEquals("/api/friend-houses/shares/$sid/later", FhSharePaths.action(sid, "later"))
        assertTrue(runCatching { FhSharePaths.one("../available") }.isFailure)
        assertTrue(runCatching { FhSharePaths.action(sid, "delete") }.isFailure)
        assertEquals("/api/friend-houses/shares?cursor=2026-12-08T10%3A00%3A00%2B00%3A00_$sid",
            FhSharePaths.list("2026-12-08T10:00:00+00:00_$sid"))
        assertEquals("/api/friend-houses/shares", FhSharePaths.list("a b&c=d"))
    }

    // ---- against a fake dashboard ---------------------------------------

    private lateinit var server: MockWebServer
    private lateinit var api: FriendSharesApi
    private val answers = HashMap<String, MockResponse>()
    private val seen = CopyOnWriteArrayList<RecordedRequest>()

    @Before fun up() {
        server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                seen += request
                return answers["${request.method} ${request.path}"]
                    ?: MockResponse().setResponseCode(404).setBody("""{"detail":"Not Found"}""")
            }
        }
        server.start()
        val url = server.url("/").toString().trimEnd('/')
        api = FriendSharesApi(ApiClient(baseUrlProvider = { url }, deviceTokenProvider = { "household-token-1234" }))
    }

    @After fun down() = server.shutdown()

    private fun ok(method: String, path: String, body: String = "{}") {
        answers["$method $path"] = MockResponse().setBody(body).setHeader("Content-Type", "application/json")
    }

    @Test fun theCardsActionsPostToTheirRoutes() = runBlocking {
        val s = DomovoiJson.decodeFromString(FhShare.serializer(), offerRow).copy(needsSenderOk = false)
        for (v in listOf("accept", "decline", "later", "cancel")) ok("POST", "/api/friend-houses/shares/$sid/$v")
        api.accept(s, "Beach", allowSender = false)
        api.decline(sid)
        api.later(sid)
        api.cancel(sid)
        assertEquals(
            listOf("accept", "decline", "later", "cancel").map { "POST /api/friend-houses/shares/$sid/$it" },
            seen.map { "${it.method} ${it.path}" },
        )
        assertEquals("""{"album_name":"Beach"}""", seen[0].body.readUtf8())
        // The household token in the header, never in the URL.
        assertTrue(seen.all { it.getHeader(com.domovoi.app.net.DEVICE_TOKEN_HEADER) == "household-token-1234" && "token" !in it.path.orEmpty() })
    }

    @Test fun seenSendsOnlyShareIdsAndNothingWhenThereAreNone() = runBlocking {
        ok("POST", "/api/friend-houses/shares/seen", """{"marked":1}""")
        api.seen(emptyList())
        assertTrue(seen.isEmpty())
        api.seen(listOf(sid, "bad"))
        val body = DomovoiJson.parseToJsonElement(seen.single().body.readUtf8()).jsonObject
        assertEquals("""["$sid"]""", body["ids"].toString())
    }

    @Test fun availableIsNullWhereTheServerHasNoShares() = runBlocking {
        // A server before shares (404): no "Send to a friend" anywhere.
        assertNull(api.available())
        ok("GET", "/api/friend-houses/shares/available",
            """{"can_share":true,"friends":[{"id":"f1","name":"The Smiths","ready":true,"why":null,"connect_note":null}],"can_accept":true,"admin":false}""")
        val a = api.available()!!
        assertTrue(a.canShare)
        assertEquals("The Smiths", a.friends.single().name)
    }

    @Test fun aReceivedFilesOwnCopyGoesBesideIt() = runBlocking {
        ok("POST", "/api/files/make-own-copy", """{"ok":true}""")
        api.ownFileCopy("core:documents", "From The Smiths/notes.pdf", "dev-1")
        val body = DomovoiJson.parseToJsonElement(seen.single().body.readUtf8()).jsonObject
        assertEquals("From The Smiths", (body["to_path"] as JsonPrimitive).content)
        assertEquals("From The Smiths/notes.pdf", (body["path"] as JsonPrimitive).content)
        assertEquals("dev-1", (body["device_id"] as JsonPrimitive).content)
        ok("POST", "/api/photos/items/42/make-own-copy")
        api.ownPhotoCopy(42)
        assertEquals("POST /api/photos/items/42/make-own-copy", seen.last().let { "${it.method} ${it.path}" })
    }
}
