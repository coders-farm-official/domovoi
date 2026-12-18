package com.domovoi.app.friendhouses

import com.domovoi.app.net.ApiClient
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonPrimitive
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.io.File
import java.util.concurrent.CopyOnWriteArrayList

/**
 * The background sync's Friend Houses tick against a fake dashboard: the
 * notification per alert level (inbox: none; sender: the name only; read:
 * the name and the text, cut and cleaned), when it asks the server at all,
 * and that no name or message ever reaches a log line.
 */
class FriendHouseAlertsTest {
    private lateinit var server: MockWebServer
    private lateinit var url: String
    private lateinit var alerts: FriendHouseAlerts

    private val answers = HashMap<String, String>()
    private val asked = CopyOnWriteArrayList<String>()
    private val logs = CopyOnWriteArrayList<String>()
    private val statuses = CopyOnWriteArrayList<FhAvailability>()

    private val smiths = "ab".repeat(32)
    private val patels = "cd".repeat(32)
    private val hostileName = "The Smiths‮\u0007"
    private val hostileBody = "http://x <b>y</b> **z**\u0000\u001B[31m\nsecond line"

    private class Sink : FhSink {
        var allowed = true
        val posts = CopyOnWriteArrayList<FhNote>()
        val withdrawn = CopyOnWriteArrayList<String>()
        override fun canPost() = allowed
        override fun post(serverKey: String, note: FhNote) { posts += note }
        override fun withdraw(serverKey: String, house: String) { withdrawn += house }
    }

    private class Store : FhSeenStore {
        val map = HashMap<String, FhSeen>()
        override suspend fun read(serverKey: String) = map[serverKey]
        override suspend fun write(serverKey: String, seen: FhSeen) { map[serverKey] = seen }
    }

    private val sink = Sink()
    private val store = Store()

    @Before fun up() {
        server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val key = "${request.method} ${request.path}"
                asked += key
                val body = answers[key] ?: return MockResponse().setResponseCode(404).setBody("""{"detail":"Not Found"}""")
                return MockResponse().setBody(body)
            }
        }
        server.start()
        url = server.url("/").toString().trimEnd('/')
        alerts = FriendHouseAlerts(
            api = FriendHousesApi(ApiClient(baseUrlProvider = { url }, deviceTokenProvider = { "household-token-1234" })),
            store = store,
            sink = sink,
            serverUrl = { url },
            serverKey = { "k" },
            onStatus = { _, a -> statuses += a },
            log = { logs += it },
        )
    }

    @After fun down() = server.shutdown()

    private fun status(unread: Int, s: String = "on") { answers["GET /api/friend-houses"] = """{"status":"$s","unread":$unread}""" }

    private fun inbox(vararg c: Triple<String, Int, Long>, friendIds: Map<String, String?> = mapOf(smiths to "f1", patels to "f2")) {
        answers["GET /api/friend-houses/conversations"] = """{"conversations":[${c.joinToString(",") { (h, unread, last) ->
            val fid = friendIds[h]?.let { "\"$it\"" } ?: "null"
            """{"house":"$h","name":${q(if (h == smiths) hostileName else "The Patels")},"friend_id":$fid,"unread":$unread,"last_id":$last,"not_delivered":0}"""
        }}],"unread":${c.sumOf { it.second }}}"""
    }

    private fun friends(smithsAlert: String, patelsAlert: String = "inbox") {
        answers["GET /api/friend-houses/friends"] = """{"friends":[
            {"id":"f1","name":${q(hostileName)},"house":"$smiths","alert":"$smithsAlert","verified":true},
            {"id":"f2","name":"The Patels","house":"$patels","alert":"$patelsAlert","verified":false}]}"""
    }

    private fun messages(house: String, vararg m: Triple<Long, String, String>) {
        answers["GET /api/friend-houses/conversations/$house?limit=50"] = """{"messages":[${m.joinToString(",") { (id, state, body) ->
            """{"id":$id,"direction":"${if (state == "sent") "out" else "in"}","body":${q(body)},"state":"$state","sent_at":1,"created_at":"2026-11-17T18:25:33+00:00"}"""
        }}]}"""
    }

    private fun q(s: String) = Json.encodeToString(JsonPrimitive.serializer(), JsonPrimitive(s))

    /** A phone that has looked once already, with nothing unread then. */
    private fun looked(unread: Int = 0, ids: Map<String, Long> = emptyMap()) { store.map["k"] = FhSeen(unread, ids) }

    // ---- the decision per alert level --------------------------------------

    @Test fun inboxMakesNoNotification() = runBlocking {
        looked()
        status(1); inbox(Triple(smiths, 1, 10)); friends("inbox")
        messages(smiths, Triple(10, "unread", "Dinner at six?"))
        assertEquals(FhTick.QUIET, alerts.backgroundTick(onLan = true))
        assertTrue(sink.posts.isEmpty())
        // The friend's level said "inbox": the messages weren't even fetched.
        assertTrue(asked.none { it.contains("?limit=") })
        assertEquals(FhSeen(1, mapOf(smiths to 10L)), store.map["k"])
    }

    @Test fun senderSaysWhoItIsFromWithNoText() = runBlocking {
        looked()
        status(2); inbox(Triple(smiths, 2, 11)); friends("sender")
        messages(smiths, Triple(10, "unread", hostileBody), Triple(11, "unread", "second"))
        assertEquals(FhTick.NOTIFIED, alerts.backgroundTick(onLan = true))
        val n = sink.posts.single()
        assertEquals("A message from The Smiths", n.title)
        assertNull(n.text)
        assertEquals(2, n.count)
        assertEquals(smiths, n.house)
        assertEquals(11L, n.newestId)
    }

    @Test fun readShowsTheNameAndTheTextCutAndCleaned() = runBlocking {
        looked()
        val long = "a".repeat(150) + "\u0007‮" + "b".repeat(150)
        status(1); inbox(Triple(smiths, 1, 12)); friends("read")
        messages(smiths, Triple(9, "read", "old"), Triple(12, "unread", long))
        alerts.backgroundTick(onLan = true)
        val n = sink.posts.single()
        assertEquals("The Smiths", n.title)
        assertEquals("a".repeat(150) + "b".repeat(50) + "…", n.text)
    }

    @Test fun anAlertLevelThisBuildDoesntKnowIsNeverLouder() {
        assertNull(FhNotify.noteFor("shout", smiths, "x", "y", 1, 1))
        assertNull(FhNotify.noteFor(null, smiths, "x", "y", 1, 1))
        assertNull(FhNotify.noteFor("inbox", smiths, "x", "y", 1, 1))
        assertNull(FhNotify.noteFor("read", smiths, "x", "y", 0, 1))
    }

    @Test fun notificationTextKeepsLineBreaksAndDropsControlCharacters() {
        val n = FhNotify.noteFor("read", smiths, hostileName, hostileBody, 1, 1)!!
        assertEquals("The Smiths", n.title)
        assertEquals("http://x <b>y</b> **z**[31m\nsecond line", n.text)
        assertTrue(n.text!!.none { it.code < 0x20 && it != '\n' })
        // Bidi controls and C1 controls go too; tabs become spaces.
        assertEquals("a b c", FhNotify.cleanText("a⁦\tb\u0085 c‏"))
        // A name is one line.
        assertEquals("A message from Two lines", FhNotify.noteFor("sender", smiths, "Two\nlines", null, 1, 1)!!.title)
        assertEquals("A message from a friend house", FhNotify.noteFor("sender", smiths, "\u0007", null, 1, 1)!!.title)
    }

    @Test fun zeroWidthFormatAndSeparatorCharactersGoToo() {
        val sneaky = "a\u200Bb\u200Cc\u200Dd\u2060e\u2061f\u2064g\uFEFFh\u00ADi\u2028j\u2029k" +
            String(Character.toChars(0xE0041)) + String(Character.toChars(0xE007F)) + "l"
        assertEquals("abcdefghijkl", FhNotify.cleanText(sneaky))
        // Line breaks stay; every format (Cf) or separator character is gone.
        val kept = FhNotify.cleanText("one\ntwo\u202Ethree\u2066")
        assertEquals("one\ntwothree", kept)
        for (c in listOf(0x200B, 0x200C, 0x200D, 0x2060, 0x2064, 0xFEFF, 0x2028, 0x2029, 0xE0001, 0xE0020, 0x202A, 0x061C)) {
            assertTrue(Integer.toHexString(c), FhNotify.isUnsafe(c))
        }
        assertTrue(!FhNotify.isUnsafe('a'.code) && !FhNotify.isUnsafe(0x1F600))
        // The same for a name in a notification's title.
        val n = FhNotify.noteFor("sender", smiths, "The\u200B Smi\uFEFFths\u2028", null, 1, 1)!!
        assertEquals("A message from The Smiths", n.title)
        val r = FhNotify.noteFor("read", smiths, "\u2060The Patels", "hi\u200D there", 1, 1)!!
        assertEquals("The Patels", r.title)
        assertEquals("hi there", r.text)
    }

    @Test fun aRoomPostsNothingAndAsksNothing() = runBlocking {
        looked()
        status(1); inbox(Triple(smiths, 1, 10)); friends("read")
        messages(smiths, Triple(10, "unread", "x"))
        val room = FriendHouseAlerts(
            FriendHousesApi(ApiClient(baseUrlProvider = { url }, deviceTokenProvider = { "household-token-1234" })),
            store, sink, serverUrl = { url }, serverKey = { "k" }, roomMode = { true },
        )
        assertEquals(FhTick.ROOM_MODE, room.backgroundTick(onLan = true))
        assertTrue(asked.isEmpty())
        assertTrue(sink.posts.isEmpty())
    }

    @Test fun enteringRoomModeTakesBackOnlyOurNotifications() {
        assertEquals(
            listOf("friend_house:k:$smiths", "friend_house:z:$patels"),
            FriendHouseNotifier.ours(listOf("timer_fire:k", null, "friend_house:k:$smiths", "help_delivery:k", "friend_house:z:$patels", "friend_house:k:$smiths")),
        )
        assertTrue(FriendHouseNotifier.tag("k", smiths).startsWith(FriendHouseNotifier.TAG_PREFIX))
        // Wired: begin() takes them back, the notifier and the gate stand
        // down in a room, and leaving starts the gate again.
        val repo = File(System.getProperty("domovoi.repo.dir") ?: error("domovoi.repo.dir is not set"))
        fun src(rel: String) = File(repo, "android/app/src/main/java/com/domovoi/app/$rel").readText()
        val begin = src("roommode/RoomSetupActivity.kt").substringAfter("private fun begin(").substringBefore("startActivity(")
        assertTrue("begin() withdraws them", "friendHouses.pauseForRoomMode()" in begin)
        val leave = src("roommode/RoomModeActivity.kt").substringAfter("private fun leave(").substringBefore("startActivity(")
        assertTrue("leave() starts the gate again", "friendHouses.start()" in leave)
        val fh = src("friendhouses/FriendHouses.kt")
        assertTrue("post() refuses in a room", fh.substringAfter("override fun post(").substringBefore("val public").contains("HouseholdLock.roomModeActive"))
        assertTrue("the tick stands down in a room", "roomMode = { HouseholdLock.roomModeActive }" in fh)
        assertTrue("the gate asks nothing in a room", fh.substringAfter("private suspend fun read()").substringBefore("fun refresh()").contains("HouseholdLock.roomModeActive"))
    }

    @Test fun theCutNeverSplitsACharacter() {
        val emoji = "😀"
        val cut = FhNotify.cut(emoji.repeat(250))
        assertEquals(emoji.repeat(200) + "…", cut)
        assertEquals("short", FhNotify.cut("short"))
        assertEquals("x".repeat(200), FhNotify.cut("x".repeat(200)))
    }

    // ---- when it asks, and what -------------------------------------------

    @Test fun theFirstLookIsABaselineNotANotification() = runBlocking {
        status(3); inbox(Triple(smiths, 3, 40)); friends("read")
        messages(smiths, Triple(40, "unread", "old news"))
        assertEquals(FhTick.BASELINE, alerts.backgroundTick(onLan = true))
        assertTrue(sink.posts.isEmpty())
        assertEquals(FhSeen(3, mapOf(smiths to 40L)), store.map["k"])
        // Then one new message: notified.
        status(4); inbox(Triple(smiths, 4, 41))
        messages(smiths, Triple(40, "unread", "old news"), Triple(41, "unread", "new"))
        assertEquals(FhTick.NOTIFIED, alerts.backgroundTick(onLan = true))
        assertEquals("new", sink.posts.single().text)
        assertEquals(1, sink.posts.single().count)
    }

    @Test fun anUnchangedUnreadCountAsksNothingMore() = runBlocking {
        looked(unread = 2, ids = mapOf(smiths to 10L))
        status(2)
        assertEquals(FhTick.QUIET, alerts.backgroundTick(onLan = true))
        assertEquals(listOf("GET /api/friend-houses"), asked)
    }

    @Test fun everythingReadTakesTheNotificationsBack() = runBlocking {
        looked(unread = 2, ids = mapOf(smiths to 10L, patels to 4L))
        status(0)
        assertEquals(FhTick.QUIET, alerts.backgroundTick(onLan = true))
        assertEquals(setOf(smiths, patels), sink.withdrawn.toSet())
        assertEquals(listOf("GET /api/friend-houses"), asked)
        assertEquals(0, store.map["k"]!!.unread)
    }

    @Test fun eachConversationFollowsItsOwnFriendsLevel() = runBlocking {
        looked(ids = mapOf(smiths to 5L, patels to 5L))
        status(2); inbox(Triple(smiths, 1, 6), Triple(patels, 1, 7)); friends(smithsAlert = "sender", patelsAlert = "inbox")
        messages(smiths, Triple(6, "unread", "x"))
        messages(patels, Triple(7, "unread", "y"))
        alerts.backgroundTick(onLan = true)
        assertEquals(listOf(smiths), sink.posts.map { it.house })
        assertTrue(asked.none { it.contains(patels) })
    }

    @Test fun aFormerFriendsMessagesNotifyNothing() = runBlocking {
        looked()
        status(1); inbox(Triple(smiths, 1, 6), friendIds = mapOf(smiths to null)); friends("read")
        messages(smiths, Triple(6, "unread", "x"))
        assertEquals(FhTick.QUIET, alerts.backgroundTick(onLan = true))
        assertTrue(sink.posts.isEmpty())
    }

    @Test fun offOrNotOfferedAsksNothingMore() = runBlocking {
        looked()
        status(5, s = "off")
        assertEquals(FhTick.HIDDEN, alerts.backgroundTick(onLan = true))
        assertEquals(listOf("GET /api/friend-houses"), asked)
        assertEquals(FhAvailability.Hidden, statuses.single())
        answers.remove("GET /api/friend-houses") // a server before Friend Houses: 404
        assertEquals(FhTick.HIDDEN, alerts.backgroundTick(onLan = true))
        assertTrue(sink.posts.isEmpty())
    }

    @Test fun offWifiNotificationsOffOrNoServerAsksNothing() = runBlocking {
        status(1)
        assertEquals(FhTick.OFF_LAN, alerts.backgroundTick(onLan = false))
        sink.allowed = false
        assertEquals(FhTick.NOTIFICATIONS_OFF, alerts.backgroundTick(onLan = true))
        assertTrue(asked.isEmpty())
        val none = FriendHouseAlerts(
            FriendHousesApi(ApiClient(baseUrlProvider = { "" })), store, sink, serverUrl = { "" }, serverKey = { "k" },
        )
        assertEquals(FhTick.NO_SERVER, none.backgroundTick(onLan = true))
    }

    @Test fun theStatusAnswerFeedsTheInAppGate() = runBlocking {
        looked(unread = 1)
        status(1)
        alerts.backgroundTick(onLan = true)
        assertEquals(1, (statuses.single() as FhAvailability.Shown).status.unread)
    }

    // ---- nothing logs a name or a message -----------------------------------

    @Test fun noLogLineCarriesANameOrAMessage() = runBlocking {
        looked()
        status(1); inbox(Triple(smiths, 1, 12)); friends("read")
        messages(smiths, Triple(12, "unread", hostileBody))
        alerts.backgroundTick(onLan = true)
        // And a failure part-way: the friends list is broken JSON.
        status(2); inbox(Triple(smiths, 2, 13))
        answers["GET /api/friend-houses/friends"] = """{"friends":[{"name":${q(hostileBody)},"alert":"""
        messages(smiths, Triple(13, "unread", hostileBody))
        assertEquals(FhTick.UNREACHABLE, alerts.backgroundTick(onLan = true))
        assertTrue(logs.isNotEmpty())
        logs.forEach { line ->
            listOf("Smiths", "http://x", "<b>", "**z**", "second line", "Patels").forEach { bit ->
                assertTrue("\"$line\" carries \"$bit\"", !line.contains(bit))
            }
        }
    }

    /** The Android side logs nothing it was handed from another house: every
     *  Log call in the friendhouses package names fixed words, a count, or an
     *  exception's class, never its message. */
    @Test fun theAndroidSideLogsNoText() {
        val repo = File(System.getProperty("domovoi.repo.dir") ?: error("domovoi.repo.dir is not set"))
        val dir = File(repo, "android/app/src/main/java/com/domovoi/app/friendhouses")
        val calls = dir.listFiles()!!.filter { it.extension == "kt" }.flatMap { f ->
            f.readLines().filter { "Log." in it || "log(" in it || "log =" in it }
        }
        assertTrue(calls.isNotEmpty())
        calls.forEach { line ->
            listOf(".message", ".body", ".name", ".title", ".text", "lastError", "detail").forEach { bad ->
                assertTrue("\"${line.trim()}\" may log $bad", !line.contains(bad))
            }
        }
    }

    // ---- photos and files (1.6.0): the share events ------------------------

    private val offerId = "0a".repeat(16)
    private val arrivedId = "1b".repeat(16)

    private val withShares by lazy {
        val client = ApiClient(baseUrlProvider = { url }, deviceTokenProvider = { "household-token-1234" })
        FriendHouseAlerts(
            api = FriendHousesApi(client),
            shareApi = FriendSharesApi(client),
            store = store,
            sink = sink,
            serverUrl = { url },
            serverKey = { "k" },
            log = { logs += it },
        )
    }

    private fun sharesStatus(total: Int, unread: Int = 0) {
        answers["GET /api/friend-houses"] =
            """{"status":"on","unread":$unread,"shares_unread":{"offers":$total,"arrived":0,"total":$total}}"""
    }

    private fun events(vararg e: Pair<String, String>) {
        answers["GET /api/friend-houses/shares/events"] = """{"events":[${e.joinToString(",") { (id, kind) ->
            """{"kind":"$kind","id":"$id","friend_id":"f1","friend_name":${q(hostileName)},"sender_name":"Ana","count":2,
               "album":false,"at":"2026-12-08T10:00:00+00:00","text":${q(if (kind == "share_offer") "Ana at The Smiths wants to share 2 photos" else "2 photos from The Smiths arrived")}}"""
        }}],"unread":{"offers":0,"arrived":0,"total":${e.size}}}"""
    }

    private fun seen(vararg e: Pair<String, String>, total: Int = e.size) =
        FhSeen(sharesTotal = total, shareKinds = e.toMap())

    @Test fun aShareOfferNotifiesItsTextOnceAndNoMore() = runBlocking {
        store.map["k"] = FhSeen(sharesTotal = 0)
        friends("read")
        sharesStatus(1); events(offerId to "share_offer")
        assertEquals(FhTick.NOTIFIED, withShares.backgroundTick(onLan = true))
        val n = sink.posts.single()
        assertEquals("Friend houses", n.title)
        assertEquals("Ana at The Smiths wants to share 2 photos", n.text)
        assertEquals("share:$offerId", n.house)
        assertTrue(n.share)
        assertEquals(seen(offerId to "share_offer"), store.map["k"])
        // Asked again, the same events: nothing more is posted (and the
        // friends aren't read again: nothing new needs a level).
        asked.clear()
        assertEquals(FhTick.QUIET, withShares.backgroundTick(onLan = true))
        assertEquals(listOf("GET /api/friend-houses", "GET /api/friend-houses/shares/events"), asked)
        // Another arrives: only the new one is notified.
        sharesStatus(2); events(offerId to "share_offer", arrivedId to "share_arrived")
        assertEquals(FhTick.NOTIFIED, withShares.backgroundTick(onLan = true))
        assertEquals(listOf("share:$offerId", "share:$arrivedId"), sink.posts.map { it.house })
        assertEquals("2 photos from The Smiths arrived", sink.posts.last().text)
        // The tick never marks anything seen: that is someone looking.
        assertTrue(asked.none { it.startsWith("POST") })
    }

    /** Testing N-2: an accepted offer that arrives leaves the count alone,
     *  yet its "arrived" is posted in place of the offer (the same tag). */
    @Test fun anAcceptedOfferThatArrivesReplacesItsOfferNotification() = runBlocking {
        friends("read")
        store.map["k"] = seen(offerId to "share_offer")
        sharesStatus(1); events(offerId to "share_arrived")
        assertEquals(FhTick.NOTIFIED, withShares.backgroundTick(onLan = true))
        val n = sink.posts.single()
        assertEquals("share:$offerId", n.house)
        assertEquals("2 photos from The Smiths arrived", n.text)
        assertTrue(sink.withdrawn.isEmpty())
        assertEquals(seen(offerId to "share_arrived"), store.map["k"])
    }

    /** Testing N-2: one offer answered, another came: the count is back
     *  where it was, and the new one is still notified, the old one taken back. */
    @Test fun aNewOfferIsNotifiedWhenTheCountReturnsToAValueSeenBefore() = runBlocking {
        friends("read")
        store.map["k"] = seen(offerId to "share_offer")
        sharesStatus(1); events(arrivedId to "share_offer")
        assertEquals(FhTick.NOTIFIED, withShares.backgroundTick(onLan = true))
        assertEquals(listOf("share:$arrivedId"), sink.posts.map { it.house })
        assertEquals(listOf("share:$offerId"), sink.withdrawn.toList())
        assertEquals(seen(arrivedId to "share_offer"), store.map["k"])
    }

    /** Accepted and moving: it leaves the events, so the offer goes; when
     *  it arrives, "arrived" is posted. */
    @Test fun anOfferMovingIsTakenBackAndItsArrivalPostedLater() = runBlocking {
        friends("read")
        store.map["k"] = seen(offerId to "share_offer")
        sharesStatus(0)
        assertEquals(FhTick.QUIET, withShares.backgroundTick(onLan = true))
        assertEquals(listOf("share:$offerId"), sink.withdrawn.toList())
        assertEquals(FhSeen(sharesTotal = 0), store.map["k"])
        sharesStatus(1); events(offerId to "share_arrived")
        assertEquals(FhTick.NOTIFIED, withShares.backgroundTick(onLan = true))
        assertEquals("2 photos from The Smiths arrived", sink.posts.single().text)
    }

    /** Testing N-1: the friend's alert level governs shares as messages. */
    @Test fun aSharesNotificationFollowsTheFriendsLevel() = runBlocking {
        store.map["k"] = FhSeen(sharesTotal = 0)
        friends("inbox")
        sharesStatus(1); events(offerId to "share_offer")
        assertEquals(FhTick.QUIET, withShares.backgroundTick(onLan = true))
        assertTrue(sink.posts.isEmpty())
        // Dealt with all the same: a later level change doesn't bring it up.
        assertEquals(seen(offerId to "share_offer"), store.map["k"])

        store.map["k"] = FhSeen(sharesTotal = 0)
        friends("sender")
        assertEquals(FhTick.NOTIFIED, withShares.backgroundTick(onLan = true))
        val n = sink.posts.single()
        assertEquals("Friend houses", n.title)
        assertEquals("An offer of photos from The Smiths", n.text)
        assertTrue("no person", !n.text!!.contains("Ana"))
        sharesStatus(1); events(offerId to "share_arrived")
        assertEquals(FhTick.NOTIFIED, withShares.backgroundTick(onLan = true))
        assertEquals("Photos from The Smiths arrived", sink.posts.last().text)

        // A former friend (no level): nothing, and an older notification
        // for that share goes.
        store.map["k"] = seen(offerId to "share_offer")
        sink.posts.clear()
        answers["GET /api/friend-houses/friends"] = """{"friends":[]}"""
        assertEquals(FhTick.QUIET, withShares.backgroundTick(onLan = true))
        assertTrue(sink.posts.isEmpty())
        assertEquals(listOf("share:$offerId"), sink.withdrawn.toList())
    }

    @Test fun answeredOrSeenSharesTakeTheirNotificationsBack() = runBlocking {
        store.map["k"] = seen(offerId to "share_offer", arrivedId to "share_arrived")
        sharesStatus(1); events(arrivedId to "share_arrived")
        assertEquals(FhTick.QUIET, withShares.backgroundTick(onLan = true))
        assertEquals(listOf("share:$offerId"), sink.withdrawn.toList())
        sharesStatus(0)
        asked.clear()
        assertEquals(FhTick.QUIET, withShares.backgroundTick(onLan = true))
        assertEquals(listOf("share:$offerId", "share:$arrivedId"), sink.withdrawn.toList())
        // Nothing waits: the events aren't even asked for.
        assertEquals(listOf("GET /api/friend-houses"), asked)
        assertEquals(FhSeen(sharesTotal = 0), store.map["k"])
        // Nothing waits and nothing shown: nothing more asked, nothing withdrawn.
        asked.clear()
        assertEquals(FhTick.QUIET, withShares.backgroundTick(onLan = true))
        assertEquals(listOf("GET /api/friend-houses"), asked)
        assertEquals(2, sink.withdrawn.size)
    }

    /** An id an older build stored without its kind matches either kind:
     *  the upgrade posts nothing twice. */
    @Test fun anOlderBuildsSharesAreNotNotifiedAgain() = runBlocking {
        friends("read")
        store.map["k"] = seen(offerId to "")
        sharesStatus(1); events(offerId to "share_offer")
        assertEquals(FhTick.QUIET, withShares.backgroundTick(onLan = true))
        assertTrue(sink.posts.isEmpty())
        assertEquals(seen(offerId to "share_offer"), store.map["k"])
        // ...and its arrival later is news.
        events(offerId to "share_arrived")
        assertEquals(FhTick.NOTIFIED, withShares.backgroundTick(onLan = true))
    }

    @Test fun theFirstShareCountIsABaseline() = runBlocking {
        // A phone that looked before the server had shares (or never).
        looked()
        sharesStatus(1); events(offerId to "share_offer")
        assertEquals(FhTick.QUIET, withShares.backgroundTick(onLan = true))
        assertTrue(sink.posts.isEmpty())
        assertEquals(seen(offerId to "share_offer"), store.map["k"])
        store.map.clear()
        assertEquals(FhTick.BASELINE, withShares.backgroundTick(onLan = true))
        assertTrue(sink.posts.isEmpty())
        assertEquals(seen(offerId to "share_offer"), store.map["k"])
    }

    @Test fun anOlderServerOrAnUnknownKindNotifiesNothing() = runBlocking {
        looked()
        status(0)
        assertEquals(FhTick.QUIET, withShares.backgroundTick(onLan = true))
        assertTrue(asked.none { it.contains("shares") })
        store.map["k"] = FhSeen(sharesTotal = 0)
        friends("read")
        sharesStatus(1); events(offerId to "share_party")
        assertEquals(FhTick.QUIET, withShares.backgroundTick(onLan = true))
        assertTrue(sink.posts.isEmpty())
    }

    @Test fun messagesAndSharesNotifyInOneTick() = runBlocking {
        looked()
        store.map["k"] = FhSeen(sharesTotal = 0)
        answers["GET /api/friend-houses"] = """{"status":"on","unread":1,"shares_unread":{"offers":1,"arrived":0,"total":1}}"""
        inbox(Triple(smiths, 1, 12)); friends("sender"); messages(smiths, Triple(12, "unread", "x"))
        events(offerId to "share_offer")
        assertEquals(FhTick.NOTIFIED, withShares.backgroundTick(onLan = true))
        assertEquals(listOf(smiths, "share:$offerId"), sink.posts.map { it.house })
        assertEquals("An offer of photos from The Smiths", sink.posts.last().text)
        assertEquals(FhSeen(1, mapOf(smiths to 12L), 1, mapOf(offerId to "share_offer")), store.map["k"])
        // The friends' levels are read once a tick, for both.
        assertEquals(1, asked.count { it == "GET /api/friend-houses/friends" })
        logs.forEach { line -> assertTrue(line, !line.contains("Smiths") && !line.contains("Ana")) }
    }
}
