package com.domovoi.app.net

import com.domovoi.app.testing.composeTest
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.File
import java.util.concurrent.atomic.AtomicLong

/**
 * Who the phone's requests are made as (net/PersonScope.kt), and the rule
 * it carries: after ANY identity change, nothing read for the previous
 * identity is shown, not even for a frame, and a read still on its way for
 * it cannot land (privacy fix, 2026-11-29: after "this is not me", Chat
 * still listed the person's private chats for seconds).
 */
class PersonScopeTest {

    private val server = "http://192.168.1.20:6369"

    private fun key(
        server: String = this.server,
        person: Long? = 7L,
        token: String? = "household-token",
        deviceKey: String? = "device-key",
        deviceId: String = "android-1a2b",
        refused: Boolean = false,
        shared: Boolean = false,
        room: Boolean = false,
    ) = PersonScope.Key.of(server, deviceId, token, refused, deviceKey, person, shared, room)

    private val claimed = key()
    private val unclaimed = key(person = null)

    // ── The scope itself ─────────────────────────────────────────────────

    @Test fun everyPartOfTheIdentityIsAChange() {
        val variants = listOf(
            key(person = null), key(person = 8L), key(server = "http://192.168.1.30:6369"), key(server = ""),
            key(token = null), key(token = "another-token"), key(refused = true), key(deviceKey = null),
            key(deviceKey = "new-key"), key(deviceId = "android-9z9z"), key(shared = true), key(room = true),
        )
        for (v in variants) {
            val scope = PersonScope(claimed)
            val start = scope.generation.value
            assertTrue("$v is not a change", scope.update(v))
            assertEquals(start + 1, scope.generation.value)
        }
    }

    @Test fun theSameIdentityAgainClearsNothing() {
        // A registration that answers the same owner (every app start).
        var clears = 0
        val scope = PersonScope(claimed)
        val start = scope.generation.value
        scope.onChange { _, _ -> clears++ }
        assertFalse(scope.update(key()))
        assertEquals(0, clears)
        assertEquals(start, scope.generation.value)
    }

    @Test fun clearsRunBeforeTheChangeReturns() {
        val scope = PersonScope(claimed)
        val seen = mutableListOf<String>()
        val start = scope.generation.value
        scope.onChange { old, new -> seen += "clear ${old.personId}->${new.personId} at +${scope.generation.value - start}" }
        scope.update(unclaimed)
        seen += "returned"
        assertEquals(listOf("clear 7->null at +1", "returned"), seen)
    }

    @Test fun aClearThatThrowsDoesNotStopTheOthers() {
        val scope = PersonScope(claimed)
        var second = false
        scope.onChange { _, _ -> error("boom") }
        scope.onChange { _, _ -> second = true }
        scope.update(unclaimed)
        assertTrue(second)
    }

    @Test fun aTicketFromBeforeTheChangeIsStale() {
        val scope = PersonScope(claimed)
        val ticket = scope.ticket()
        assertTrue(scope.isCurrent(ticket))
        scope.update(unclaimed)
        assertFalse(scope.isCurrent(ticket))
        assertTrue(scope.isCurrent(scope.ticket()))
    }

    @Test fun secretsAreKeptOnlyAsDigests() {
        val k = key(token = "household-token-secret", deviceKey = "device-key-secret")
        assertFalse(k.toString().contains("secret"))
        assertEquals(16, k.tokenDigest.length)
        assertEquals("", key(token = null).tokenDigest)
        assertEquals("", key(token = "  ").tokenDigest)
    }

    // ── rememberApi under an identity change ─────────────────────────────

    @Test fun afterNotMeTheChatListIsEmptyAtOnceBeforeAnyRefetch() = composeTest {
        val person = PersonScope(claimed)
        val first = CompletableDeferred<List<String>>()
        val second = CompletableDeferred<List<String>>() // never answers here
        val answers = listOf(first, second)
        var calls = 0
        val shown = mutableListOf<List<String>?>()
        var state: ApiState<List<String>>? = null
        setContent {
            state = rememberScopedApi(person, server, arrayOf("chat-threads")) { answers[calls++].await() }
            shown += state!!.data
        }
        settle()
        first.complete(listOf("private: my diary"))
        settle()
        assertEquals(listOf("private: my diary"), state!!.data)
        val before = shown.size

        person.update(unclaimed) // "this is not me"
        settle()

        // The very first composition after the change shows nothing, and so
        // does every one after it while the new read is still out.
        assertTrue(shown.size > before)
        assertTrue("the old list was drawn after the change", shown.drop(before).all { it == null })
        assertNull(state!!.data)
        assertNull(state!!.error)
        assertTrue(state!!.loading)
        assertEquals("it reads again under the new identity", 2, calls)
    }

    @Test fun aReadStartedForThePreviousPersonIsDroppedWhenItLands() = composeTest {
        val person = PersonScope(claimed)
        val oldRead = CompletableDeferred<List<String>>()
        val newRead = CompletableDeferred<List<String>>()
        val answers = listOf(oldRead, newRead)
        var calls = 0
        val shown = mutableListOf<List<String>?>()
        var state: ApiState<List<String>>? = null
        setContent {
            state = rememberScopedApi(person, server, arrayOf("chat-threads")) { answers[calls++].await() }
            shown += state!!.data
        }
        settle()
        assertEquals(1, calls)

        // Identity B now; A's answer arrives before the screen has even
        // recomposed.
        person.update(key(person = 8L))
        oldRead.complete(listOf("private: A's chat"))
        settle()
        assertFalse("A's answer was shown to B", shown.any { it == listOf("private: A's chat") })
        assertNull(state!!.data)

        newRead.complete(listOf("private: B's chat"))
        settle()
        assertEquals(listOf("private: B's chat"), state!!.data)
    }

    @Test fun aFailureForThePreviousPersonIsDroppedToo() = composeTest {
        val person = PersonScope(claimed)
        val oldRead = CompletableDeferred<List<String>>()
        val newRead = CompletableDeferred<List<String>>()
        val answers = listOf(oldRead, newRead)
        var calls = 0
        var state: ApiState<List<String>>? = null
        setContent { state = rememberScopedApi(person, server, arrayOf("k")) { answers[calls++].await() } }
        settle()
        person.update(unclaimed)
        oldRead.completeExceptionally(java.io.IOException("403 Forbidden: not your chat"))
        settle()
        assertNull(state!!.error)
    }

    @Test fun aServerSwitchOrAnUnpairClearsToo() {
        for ((what, next) in listOf(
            "server switch" to key(server = "http://192.168.1.30:6369"),
            "forget the house" to key(server = "", person = null, token = null, deviceKey = null, deviceId = ""),
            "unpair" to key(token = null),
            "new household token" to key(token = "new-household-token"),
            "token refused" to key(refused = true),
            "room mode" to key(room = true),
        )) composeTest {
            val person = PersonScope(claimed)
            val first = CompletableDeferred<List<String>>()
            val pending = CompletableDeferred<List<String>>()
            val answers = listOf(first, pending)
            var calls = 0
            var state: ApiState<List<String>>? = null
            setContent { state = rememberScopedApi(person, server, arrayOf("lists")) { answers[calls++].await() } }
            settle()
            first.complete(listOf("private list"))
            settle()
            assertEquals(listOf("private list"), state!!.data)
            person.update(next)
            settle()
            assertNull("$what kept the old data", state!!.data)
        }
    }

    @Test fun theSameIdentityAgainKeepsWhatIsShown() = composeTest {
        val person = PersonScope(claimed)
        var calls = 0
        var state: ApiState<List<String>>? = null
        setContent { state = rememberScopedApi(person, server, arrayOf("k")) { calls++; listOf("rows") } }
        settle()
        person.update(key())
        settle()
        assertEquals(listOf("rows"), state!!.data)
        assertEquals(1, calls)
    }

    // ── The client drops a read that straddled the change ────────────────

    @Test fun aGetAnsweredAfterTheChangeIsDroppedAndAWriteIsNot() = runBlocking {
        val generation = AtomicLong(1)
        val web = MockWebServer()
        web.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                // "Not me" lands while this request is with the server.
                generation.incrementAndGet()
                return MockResponse().setBody("""{"threads":[{"id":1,"title":"private"}]}""")
            }
        }
        web.start()
        try {
            val api = ApiClient(
                baseUrlProvider = { web.url("/").toString().trimEnd('/') },
                identityGeneration = { generation.get() },
            )
            try {
                api.get("/api/chat/threads")
                fail("a read made as the old identity was handed over")
            } catch (e: IdentityChangedException) {
                // dropped
            }
            // A write's answer is kept: the caller must know it landed.
            api.post("/api/chat/threads", buildJsonObject { put("title", "x") })
            Unit
        } finally {
            web.shutdown()
        }
    }

    @Test fun aGetWithNoChangeIsUntouched() = runBlocking {
        val web = MockWebServer()
        web.enqueue(MockResponse().setBody("""{"ok":true}"""))
        web.start()
        try {
            val api = ApiClient(baseUrlProvider = { web.url("/").toString().trimEnd('/') }, identityGeneration = { 5L })
            assertTrue(api.get("/api/x").toString().contains("ok"))
        } finally {
            web.shutdown()
        }
    }

    // ── The house says this phone's person changed ───────────────────────

    @Test fun deviceOwnerChangedForThisDeviceAsksAgain() {
        val mine = buildJsonObject { put("device_id", "android-1a2b") }
        val theirs = buildJsonObject { put("device_id", "browser-ffff") }
        fun asks(type: String, body: kotlinx.serialization.json.JsonElement?, from: String = server) =
            ownerChangedForThisDevice(type, body, from, "$server/", "android-1a2b")
        assertTrue(asks(DEVICE_OWNER_CHANGED_EVENT, mine))
        assertFalse(asks(DEVICE_OWNER_CHANGED_EVENT, theirs))
        // The final shape (claim approval, 1.5.0): `device_id` at the top
        // level of the message. No id, no frame: not this phone's.
        assertFalse(asks(DEVICE_OWNER_CHANGED_EVENT, buildJsonObject { put("person_id", 3) }))
        assertFalse(asks(DEVICE_OWNER_CHANGED_EVENT, null))
        assertFalse(asks(DEVICE_OWNER_CHANGED_EVENT, JsonNull))
        // Another server's socket, another event, an odd body: harmless.
        assertFalse(asks(DEVICE_OWNER_CHANGED_EVENT, mine, from = "http://192.168.1.30:6369"))
        assertFalse(asks("chat.changed", mine))
        assertFalse(asks(DEVICE_OWNER_CHANGED_EVENT, kotlinx.serialization.json.JsonPrimitive("x")))
        assertFalse(ownerChangedForThisDevice(DEVICE_OWNER_CHANGED_EVENT, mine, "", "", "android-1a2b"))
    }

    // ── Files and notifications ──────────────────────────────────────────

    @Test fun personFilesGoAndThePhonesOwnStay() {
        val cache = kotlin.io.path.createTempDirectory("person-files").toFile()
        try {
            for (name in PersonFiles.FOLDERS) File(cache, "$name/a.pdf").apply { parentFile!!.mkdirs(); writeText("x") }
            val own = File(cache, "litertlm/model.cache").apply { parentFile!!.mkdirs(); writeText("x") }
            PersonFiles.clear(cache)
            for (name in PersonFiles.FOLDERS) assertFalse("$name kept", File(cache, name).exists())
            assertTrue(own.exists())
        } finally {
            cache.deleteRecursively()
        }
    }

    @Test fun helpNotificationsAreToldApartByTag() {
        assertTrue(com.domovoi.app.alerts.isHelpTag(com.domovoi.app.alerts.helpTag("abc")))
        assertFalse(com.domovoi.app.alerts.isHelpTag("friend_house:abc:x"))
        assertFalse(com.domovoi.app.alerts.isHelpTag(null))
    }

    @Test fun roomModeTellsItsListeners() {
        var told = 0
        HouseholdLock.onChange { told++ }
        try {
            HouseholdLock.roomModeActive = true
            HouseholdLock.roomModeActive = false
        } finally {
            HouseholdLock.roomModeActive = false
        }
        assertTrue(told >= 2)
    }

    // ── "Not me" and the blocking refresh (core-0133) ───────────────────

    @Test fun onlyAPersonLeavingIsARefresh() {
        val sam = key(person = 7L)
        assertTrue("not me", PersonScope.personLeft(sam, key(person = null)))
        assertTrue("someone else's now", PersonScope.personLeft(sam, key(person = 8L)))
        assertFalse("a first claim", PersonScope.personLeft(key(person = null), sam))
        assertFalse("a server switch", PersonScope.personLeft(sam, key(server = "http://192.168.1.30:6369", person = null)))
        assertFalse("a new token", PersonScope.personLeft(sam, key(token = "new")))
        val scope = PersonScope(sam)
        val start = scope.personObserved
        scope.update(key(token = "new"))
        assertEquals("Settings stays on a token change", start, scope.personObserved)
        scope.update(key(token = "new", person = null))
        assertEquals("Settings is rebuilt on not me", start + 1, scope.personObserved)
    }

    @Test fun theWordsAreTheIphones() {
        assertEquals("Clearing Sam's things from this phone…", PersonRefresh.clearingText("Sam"))
        assertEquals(
            "This phone will stop being Sam's. Sam's private chats and other personal things will be hidden on it " +
                "until Sam claims it again. Continue?",
            com.domovoi.app.ui.screens.people.notMeWarning("Sam"),
        )
        assertEquals("Continue", com.domovoi.app.ui.screens.people.NOT_ME_CONTINUE)
        assertEquals("Cancel", com.domovoi.app.ui.screens.people.NOT_ME_CANCEL)
    }

    private fun named(k: PersonScope.Key, name: String) =
        PersonScope.Key.of(k.server, k.deviceId, "household-token", k.tokenRefused, "device-key", k.personId, k.sharedScreen, k.roomMode, name)

    @Test fun notMeHereIsCoveredBeforeTheChangeUntilTheRebuildEnds() = runBlocking {
        val scope = PersonScope(named(claimed, "Sam"))
        val seen = mutableListOf<String>()
        lateinit var refresh: PersonRefresh
        refresh = PersonRefresh(scope, launch = { error("a claim made here starts no second refresh") }) {
            seen += "rebuild under: ${refresh.line.value}"
        }
        scope.onChange { old, new -> refresh.onIdentityChange(old, new) }
        val out = refresh.around("Sam") {
            seen += "claim under: ${refresh.line.value}"
            scope.update(named(unclaimed, ""))
            "this phone isn't anyone's now"
        }
        assertEquals("this phone isn't anyone's now", out)
        assertEquals(
            listOf(
                "claim under: Clearing Sam's things from this phone…",
                "rebuild under: Clearing Sam's things from this phone…",
            ),
            seen,
        )
        assertNull("the screen comes down after the rebuild", refresh.line.value)
    }

    @Test fun aRefusedClaimRebuildsNothing() = runBlocking {
        val scope = PersonScope(claimed)
        var rebuilds = 0
        val refresh = PersonRefresh(scope, launch = {}) { rebuilds++ }
        refresh.around("Sam") { "refused" }
        assertEquals(0, rebuilds)
        assertNull(refresh.line.value)
    }

    @Test fun anAdminOrTheHouseChangingThePersonPutsItUpInTheSameCall() {
        val scope = PersonScope(named(claimed, "Sam"))
        val pending = mutableListOf<suspend () -> Unit>()
        val refresh = PersonRefresh(scope, launch = { pending += it }) {}
        scope.onChange { old, new -> refresh.onIdentityChange(old, new) }
        // A registration's answer (or device_owner_changed) says nobody now.
        scope.update(named(unclaimed, ""))
        assertEquals("Clearing Sam's things from this phone…", refresh.line.value)
        runBlocking { pending.single().invoke() }
        assertNull(refresh.line.value)
        // A first claim is not a refresh.
        scope.update(named(claimed, "Sam"))
        assertNull(refresh.line.value)
        assertEquals(1, pending.size)
    }

    // ── R7-APP-1: what was asked, and refusals ───────────────────────────

    @Test fun anotherAskNeverShowsTheLastAsksAnswer() = composeTest {
        val person = PersonScope(claimed)
        val which = androidx.compose.runtime.mutableStateOf("mine")
        val second = CompletableDeferred<String>()
        var calls = 0
        val shown = mutableListOf<String?>()
        var state: ApiState<String>? = null
        setContent {
            val k = which.value
            state = rememberScopedApi(person, server, arrayOf(k)) { calls++; if (k == "mine") "my rows" else second.await() }
            shown += state!!.data
        }
        settle()
        assertEquals("my rows", state!!.data)
        val before = shown.size
        which.value = "all"
        settle()
        assertTrue("the old ask's answer was drawn for the new one", shown.drop(before).all { it == null })
        second.complete("all rows")
        settle()
        assertEquals("all rows", state!!.data)
        // A refresh (same ask) keeps what is shown while it reads.
        val shownBefore = shown.size
        state!!.refresh()
        settle()
        assertTrue(shown.drop(shownBefore).none { it == null })
        assertEquals(3, calls)
    }

    @Test fun aHouseSwitchNeverShowsTheLastHousesRooms() = composeTest {
        // core-0190: the rooms (GET /api/rooms) of the last house are gone
        // the moment the app switches, before the new house answers.
        val person = PersonScope(claimed)
        val house = androidx.compose.runtime.mutableStateOf(server)
        val cabin = CompletableDeferred<String>()
        val shown = mutableListOf<String?>()
        var state: ApiState<String>? = null
        setContent {
            val at = house.value
            state = rememberScopedApi(person, at, arrayOf("rooms")) { if (at == server) "home rooms" else cabin.await() }
            shown += state!!.data
        }
        settle()
        assertEquals("home rooms", state!!.data)
        val before = shown.size
        house.value = "http://192.168.1.30:6369"
        settle()
        assertTrue("the last house's rooms were drawn at the new one", shown.drop(before).all { it == null })
        cabin.complete("cabin rooms")
        settle()
        assertEquals("cabin rooms", state!!.data)
    }

    @Test fun aRefusalDropsTheAnswerAndAnOutageKeepsIt() {
        for ((failure, kept) in listOf(
            ApiException(403, "403 Forbidden: not yours") to false,
            ApiException(401, "401 Unauthorized") to false,
            ApiException(404, "404 Not Found") to false,
            ApiException(500, "500 Internal Server Error") to true,
            java.io.IOException("offline") to true,
        )) composeTest {
            val person = PersonScope(claimed)
            var fail = false
            var state: ApiState<String>? = null
            setContent { state = rememberScopedApi(person, server, arrayOf("k")) { if (fail) throw failure else "rows" } }
            settle()
            assertEquals("rows", state!!.data)
            fail = true
            state!!.refresh()
            settle()
            assertEquals("${failure.message}", if (kept) "rows" else null, state!!.data)
            // The batch's words for a failed read (the house's own sentence,
            // never its status or body: core-0090), and its status beside it.
            assertEquals(loadErrorText(failure), state!!.error)
            assertEquals((failure as? ApiException)?.status, state!!.status)
        }
    }

    @Test fun theChatListIsReadAgainAsAnotherOwnerTokenOrSharedAnswer() {
        val owners = mapOf(server to DeviceOwner(7L, "Sam"))
        val base = com.domovoi.app.ui.screens.chat.chatReader(server, owners, "t", mapOf(server to false))
        assertEquals(base, com.domovoi.app.ui.screens.chat.chatReader("$server/", owners, "t", mapOf(server to false)))
        assertFalse(base == com.domovoi.app.ui.screens.chat.chatReader(server, emptyMap(), "t", mapOf(server to false)))
        assertFalse(base == com.domovoi.app.ui.screens.chat.chatReader(server, owners, "t2", mapOf(server to false)))
        assertFalse(base == com.domovoi.app.ui.screens.chat.chatReader(server, owners, null, mapOf(server to false)))
        assertFalse(base == com.domovoi.app.ui.screens.chat.chatReader(server, owners, "t", mapOf(server to true)))
        assertFalse("no token in it", base.toString().contains("token=t,"))
    }

    // ── Every identity write reaches the scope (Prefs needs a Context) ───

    private fun repoFile(rel: String): File =
        listOf("../../$rel", "../$rel").map(::File).first { it.isFile }

    private fun bodyOf(src: String, signature: String): String {
        val start = src.indexOf(signature)
        assertTrue("$signature not found", start >= 0)
        return src.substring(start).substringBefore("\n    }\n")
    }

    @Test fun everyIdentityWriteInPrefsEndsInTheScope() {
        val src = repoFile("android/app/src/main/java/com/domovoi/app/data/Prefs.kt").readText()
        for (fn in listOf(
            "fun setServerUrl(", "fun setDeviceTokenFor(", "private fun setRejected(", "fun forgetActiveServer(",
            "override fun rememberDeviceOwner(", "private fun setSharedAnswers(", "override fun rememberDeviceKey(",
            "override fun startOverAt(", "private fun forgetDeviceKey(",
        )) {
            assertTrue("$fn does not tell the identity scope", bodyOf(src, fn).contains("identityTouched()"))
        }
        val now = bodyOf(src, "private fun identityNow(")
        for (part in listOf("deviceIdFor", "tokenFor", "isTokenRejected", "deviceKeyFor", "deviceOwnerFor", "sharedHere", "roomModeActive")) {
            assertTrue("the identity leaves out $part", now.contains(part))
        }
    }

    @Test fun theScreensAndTheAppAreWiredToTheScope() {
        val router = repoFile("android/app/src/main/java/com/domovoi/app/ui/screens/ScreenRouter.kt").readText()
        assertTrue(router.contains("ForgetOnIdentityChange(personOnly = route == Route.Settings) { RouteContent("))
        val shell = repoFile("android/app/src/main/java/com/domovoi/app/ui/shell/AppShell.kt").readText()
        assertTrue("the local shell's Chat (away chat) is not reset", shell.contains("ForgetOnIdentityChange {\n            when (tabs.getOrElse(tab)"))
        val app = repoFile("android/app/src/main/java/com/domovoi/app/AppContainer.kt").readText()
        assertTrue(app.contains("prefs.personScope.onChange"))
        assertTrue(app.contains("HouseholdLock.onChange { prefs.identityTouched() }"))
        assertTrue("an outside change of person does not put the blocking refresh up", app.contains("personRefresh.onIdentityChange(old, new)"))
        assertTrue(shell.contains("refreshing?.let { IdentityRefreshCover(it) }"))
        val claim = repoFile("android/app/src/main/java/com/domovoi/app/ui/screens/people/ThisPhone.kt").readText()
        assertTrue("a claim that ends the phone being someone's skips the blocking refresh",
            bodyOf(claim, "internal suspend fun claimHere(").contains("app.refreshForPerson(before.name)"))
        val clears = bodyOf(app, "private fun clearPersonCaches(")
        for (part in listOf("AwayLinks.stopAll()", "pendingChatThread.value = null", "bus.identityChanged()", "HelpNotifier.withdrawAll", "memoryCache?.clear()", "diskCache?.clear()", "PersonFiles.clear")) {
            assertTrue("the clear leaves out $part", clears.contains(part))
        }
        val hooks = repoFile("android/app/src/main/java/com/domovoi/app/net/ApiHooks.kt").readText()
        assertTrue("rememberApi is not identity-scoped", bodyOf(hooks, "fun <T> rememberApi(").contains("rememberScopedApi(app.prefs.personScope"))
    }
}
