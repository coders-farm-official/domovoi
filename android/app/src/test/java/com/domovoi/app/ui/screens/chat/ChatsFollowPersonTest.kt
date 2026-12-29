package com.domovoi.app.ui.screens.chat

import com.domovoi.app.net.AskKind
import com.domovoi.app.net.Capabilities
import com.domovoi.app.net.DeviceOwner
import com.domovoi.app.net.DeviceRow
import com.domovoi.app.net.DomovoiJson
import com.domovoi.app.net.APPROVAL_SHOWS_CHATS
import com.domovoi.app.net.APPROVAL_ADMIN_CHATS
import com.domovoi.app.net.approvalAdminChats
import com.domovoi.app.net.approvalDetail
import com.domovoi.app.net.approvalRequests
import com.domovoi.app.net.approvalShowsChats
import com.domovoi.app.net.decode
import com.domovoi.app.net.ownerAnswer
import com.domovoi.app.net.personDevices
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * "Chats follow the person" (owner decision 2026-12-28; server V133, web
 * #418): the wire fields decode with defaults on an older house, the words
 * are the dashboard's, and a house without `chats_follow_person` keeps the
 * one-device wording.
 */
class ChatsFollowPersonTest {

    private fun obj(json: String): JsonObject = DomovoiJson.parseToJsonElement(json) as JsonObject
    private fun thread(json: String): ThreadRow = DomovoiJson.parseToJsonElement(json).decode()

    // ── Decoding, with and without the fields ────────────────────────────

    @Test fun aThreadDecodesWithAndWithoutFollows() {
        assertTrue(thread("""{"id":1,"shared":false,"follows":true}""").follows)
        assertFalse(thread("""{"id":1,"shared":false,"follows":false}""").follows)
        assertFalse("an older house sends no field", thread("""{"id":1,"shared":false}""").follows)
    }

    @Test fun theAccessFieldsOfANewerReadCarryFollows() {
        val was = thread("""{"id":1,"shared":false,"mine":true,"follows":true}""")
        val now = thread("""{"id":1,"shared":false,"mine":true,"follows":false}""")
        assertFalse(was.withAccessOf(now).follows)
        assertTrue(now.withAccessOf(was).follows)
    }

    @Test fun aDeviceRowDecodesChatsFollowOrLeavesItUnknown() {
        assertEquals(true, obj("""{"device_id":"d","chats_follow":true}""").decode<DeviceRow>().chatsFollow)
        assertEquals(false, obj("""{"device_id":"d","chats_follow":false}""").decode<DeviceRow>().chatsFollow)
        assertNull(obj("""{"device_id":"d"}""").decode<DeviceRow>().chatsFollow)
    }

    @Test fun theOwnerAnswerKeepsChatsFollow() {
        val on = ownerAnswer(obj("""{"owner_person_id":4,"owner_person_name":"Sam","chats_follow":true}"""), null, null)!!
        assertEquals(true, on.owner!!.chatsFollow)
        val off = ownerAnswer(obj("""{"owner_person_id":4,"owner_person_name":"Sam","chats_follow":false}"""), null, null)!!
        assertEquals(false, off.owner!!.chatsFollow)
        val older = ownerAnswer(obj("""{"owner_person_id":4,"owner_person_name":"Sam"}"""), null, null)!!
        assertNull("an older house doesn't say", older.owner!!.chatsFollow)
    }

    @Test fun aPersonsDeviceRowsSayWhichShowTheirChats() {
        val rows = personDevices(
            DomovoiJson.parseToJsonElement(
                """[{"device_id":"a","name":"Phone","chats_follow":true},{"device_id":"b","name":"Tab"}]""",
            ),
        )
        assertTrue(rows[0].chatsFollow)
        assertFalse("absent reads as not showing them", rows[1].chatsFollow)
    }

    @Test fun theManifestListsTheFlagOrNot() {
        val on = obj("""{"api_features":["house_id","chats_follow_person"]}""").decode<Capabilities>()
        assertTrue(on.chatsFollowPerson)
        assertFalse(obj("""{"api_features":["house_id"]}""").decode<Capabilities>().chatsFollowPerson)
        assertFalse("an older house has no list", obj("""{"features":{"ai":true}}""").decode<Capabilities>().chatsFollowPerson)
        assertFalse(Capabilities.EMPTY.chatsFollowPerson)
    }

    // ── The words, with the flag on and off ──────────────────────────────

    @Test fun theHeaderLineIsTheDashboardsForAFollowedChat() {
        assertEquals("Private · only you and the house's admins can see it", privacyLine(false, false, follows = true, mine = true))
        assertEquals("Private · only its owner and the house's admins can see it", privacyLine(false, false, follows = true, mine = false))
        assertEquals("Private · only this device and the house's admins can see it", privacyLine(false, false))
        assertEquals("Shared with the household", privacyLine(true, false, follows = true, mine = true))
        assertEquals(CHAT_SHARED_SCREEN_LINE, privacyLine(false, true, follows = true, mine = true))
    }

    @Test fun aChatReadsAsFollowingByTheServersFieldAlone() {
        val t = thread("""{"id":1,"shared":false,"mine":true,"follows":true}""")
        assertTrue(t.followsNow())
        assertEquals(CHAT_FOLLOWS_LINE, privacyLine(false, false, t.followsNow(), t.mine == true))
        assertEquals(CHAT_UNSHARE_FOLLOWS_ASK, unshareAsk(t.followsNow()))
        assertEquals(CHAT_UNSHARED_FOLLOWS_TOAST, unsharedToast(t.followsNow()))
        // A thread the server doesn't call following: today's wording, exactly.
        val plain = thread("""{"id":1,"shared":false,"mine":true}""")
        assertFalse(plain.followsNow())
        assertEquals(CHAT_PRIVATE_LINE, privacyLine(false, false, plain.followsNow(), plain.mine == true))
        assertEquals(CHAT_UNSHARE_ASK, unshareAsk(plain.followsNow()))
        assertEquals(CHAT_UNSHARED_TOAST, unsharedToast(plain.followsNow()))
    }

    @Test fun afterASpokenTurnTheOldRowShowsThePlainLineUntilTheListLands() {
        val t = thread("""{"id":1,"shared":false,"mine":true,"follows":true}""")
        assertTrue(t.followsNow(micPending = false))
        assertFalse(t.followsNow(micPending = true))
        assertEquals(CHAT_PRIVATE_LINE, privacyLine(false, false, t.followsNow(micPending = true), t.mine == true))
        // Only a read that says the chat stopped following clears it: an old
        // read bringing follows=true back (or no row yet) does not.
        assertFalse("an old read still says it follows", micClears(true))
        assertFalse("no row yet", micClears(null))
        assertTrue(micClears(false))
    }

    private fun repoFile(rel: String): File = listOf("../../$rel", "../$rel").map(::File).first { it.isFile }

    @Test fun conversationPaneReachesOnVoiceTurnAndTheServerPlaceRefreshesTheList() {
        val pane = repoFile("android/app/src/main/java/com/domovoi/app/ui/screens/chat/ChatScreen.kt").readText()
        // The mic's close asks for the read, on the rule, and marks the row untrusted until it lands.
        val close = pane.substringAfter("VoiceView(open.id, transcript, onClose = {").substringBefore("reporting?.let")
        assertTrue(close.contains("reloadsAfterMic(micOnEmpty, transcript.any { it.source == \"voice\" })"))
        assertTrue(close.contains("micPending = current?.follows != false"))
        assertTrue(close.contains("onVoiceTurn()"))
        assertTrue(pane.contains("open.followsNow(micPending)"))
        // The stop-sharing question agrees with the header, and the wait is per chat.
        assertTrue(pane.contains("unshareAsk(current?.followsNow(micPending) == true)"))
        assertTrue(pane.contains("var micPending by remember(current?.id)"))
        assertTrue(pane.contains("micPending = current?.follows != false"))
        assertTrue(pane.contains("micClears(current?.follows)"))
        val place = repoFile("android/app/src/main/java/com/domovoi/app/ui/screens/chat/ServerChatPlace.kt").readText()
        assertTrue(place.contains("onVoiceTurn = { threads.refresh() }"))
    }

    @Test fun theListNoteIsHiddenWhileTheKeyWaitsForReconnecting() {
        val on = DeviceOwner(4, "Sam", chatsFollow = true)
        assertNull(chatFollowNote(true, false, on, keyPending = false, reconnectNeeded = true))
        assertTrue(chatFollowNote(true, false, on, keyPending = false, reconnectNeeded = false) != null)
    }

    @Test fun theChatListIsReadAgainWhenTheSignInIsConfirmedOrNot() {
        val server = "http://192.168.1.20:6369"
        fun reader(c: Boolean?) = chatReader(server, mapOf(server to DeviceOwner(4, "Sam", chatsFollow = c)), "t", emptyMap())
        assertFalse(reader(true) == reader(false))
        assertFalse(reader(true) == reader(null))
        assertEquals(reader(true), reader(true))
    }

    @Test fun theWiringReachesTheNoteTheCardAndTheDetails() {
        val home = repoFile("android/app/src/main/java/com/domovoi/app/ui/screens/chat/ChatHome.kt").readText()
        val call = home.substringAfter("chatFollowNote(").substringBefore("\n    )")
        assertTrue(call.contains("keyPending = followKeyPending["))
        assertTrue(call.contains("hasKey = serverKeyed"))
        assertTrue(call.contains("reconnectNeeded = reconnectNote"))
        assertTrue(home.contains("app.prefs.reconnectNeededAt(serverUrl)"))
        val ui = repoFile("android/app/src/main/java/com/domovoi/app/ui/screens/people/ClaimApprovalUi.kt").readText()
        assertTrue(ui.contains("showsChats = com.domovoi.app.net.approvalShowsChats(q, caps.chatsFollowPerson, owner)"))
        assertTrue(ui.contains("adminChats = com.domovoi.app.net.approvalAdminChats(q, caps.chatsFollowPerson, owner, liveAdmin)"))
        val screen = repoFile("android/app/src/main/java/com/domovoi/app/ui/screens/chat/ChatScreen.kt").readText()
        assertTrue(screen.contains("readNothing = readNothing(doc?.sources.orEmpty().map { it.text })"))
    }

    @Test fun theStopSharingQuestionAndToastForAFollowedChat() {
        assertEquals(
            "Stop sharing? Other people's phones and browsers won't see this chat any more, including anything they wrote in it.",
            unshareAsk(true),
        )
        assertEquals(
            "Stop sharing? Other phones and browsers won't see this chat any more, including anything they wrote in it.",
            unshareAsk(false),
        )
        assertEquals("private again", unsharedToast(true))
        assertEquals("private to this device again", unsharedToast(false))
    }

    // ── The note under the list ──────────────────────────────────────────

    @Test fun theListNoteSaysWhetherChatsFollowHere() {
        val on = DeviceOwner(4, "Sam", chatsFollow = true)
        val off = DeviceOwner(4, "Sam", chatsFollow = false)
        assertEquals(
            "New chats you type while signed in as Sam also show on Sam's other confirmed phones and browsers. " +
                "Older chats, chats made by voice and chats made without signing in stay where they are.",
            chatFollowNote(true, false, on, keyPending = false),
        )
        val notConfirmed = chatFollowNote(true, false, off, keyPending = false)!!
        assertTrue(notConfirmed, notConfirmed.startsWith("This phone doesn't show Sam's chats from other devices."))
        // The real button names, as the People page has them.
        assertTrue(notConfirmed.contains("“not me”"))
        assertTrue(notConfirmed.contains("“this is me”"))
    }

    @Test fun theListNoteStaysQuietWhereItWouldMislead() {
        val on = DeviceOwner(4, "Sam", chatsFollow = true)
        val off = DeviceOwner(4, "Sam", chatsFollow = false)
        assertNull("no flag: today's list", chatFollowNote(false, false, on, false))
        assertNull("a shared screen", chatFollowNote(true, true, on, false))
        assertNull("nobody's phone", chatFollowNote(true, false, null, false))
        assertNull("the house didn't say", chatFollowNote(true, false, DeviceOwner(4, "Sam"), false))
        assertNull("waiting for its key says so itself", chatFollowNote(true, false, off, keyPending = true))
        assertNull("no device key for this house", chatFollowNote(true, false, on, keyPending = false, hasKey = false))
        assertNull("no device key, not confirmed either", chatFollowNote(true, false, off, keyPending = false, hasKey = false))
        assertEquals(true, chatFollowNote(true, false, on, keyPending = true) != null)
    }

    // ── The approval card ────────────────────────────────────────────────

    private fun request(kind: String, person: Long = 4, code: String? = "1234"): com.domovoi.app.net.ApprovalRequest =
        approvalRequests(
            DomovoiJson.parseToJsonElement(
                """[{"id":"cr_0123456789abcdef01234567","kind":"$kind","person_id":$person,"match_code":${code?.let { "\"$it\"" }}}]""",
            ),
        ).single()

    @Test fun theClaimCardSaysYesShowsTheirChatsOnlyWhenConfirmedAndAClaim() {
        val confirmed = DeviceOwner(4, "Sam", chatsFollow = true)
        val claim = request("claim")
        assertEquals(AskKind.Claim, claim.kind)
        assertTrue(approvalShowsChats(claim, chatsFollowPerson = true, owner = confirmed))
        assertEquals(
            "$APPROVAL_SHOWS_CHATS It should show the code 1234.",
            approvalDetail(claim, showsChats = true),
        )
        assertEquals(
            "Saying yes lets it see and write in the new chats you type while signed in.",
            APPROVAL_SHOWS_CHATS,
        )
        // Not confirmed, another person's, no flag, or not a claim: the old card.
        assertFalse(approvalShowsChats(claim, true, DeviceOwner(4, "Sam", chatsFollow = false)))
        assertFalse(approvalShowsChats(claim, true, DeviceOwner(4, "Sam")))
        assertFalse(approvalShowsChats(claim, true, DeviceOwner(5, "Kim", chatsFollow = true)))
        assertFalse(approvalShowsChats(claim, false, confirmed))
        assertFalse(approvalShowsChats(request("new_person"), true, confirmed))
        assertEquals("It should show the code 1234.", approvalDetail(claim))
        assertEquals("It should show the code 1234.", approvalDetail(request("new_person"), showsChats = true))
        assertEquals(APPROVAL_SHOWS_CHATS, approvalDetail(request("claim", code = null), showsChats = true))
    }

    @Test fun theAdminSentenceOnAClaimCardOnlyForALiveAdminWhoseYesWouldConfirm() {
        val confirmed = DeviceOwner(4, "Sam", chatsFollow = true)
        val notConfirmed = DeviceOwner(4, "Sam", chatsFollow = false)
        val claim = request("claim")
        assertEquals(
            "If none of their phones or browsers shows their chats yet, saying yes lets this one see and write " +
                "in the new chats they type while signed in.",
            APPROVAL_ADMIN_CHATS,
        )
        // A claim, not confirmed for that person, an admin live: the admin sentence.
        assertTrue(approvalAdminChats(claim, true, notConfirmed, liveAdmin = true))
        assertTrue(approvalAdminChats(claim, true, null, liveAdmin = true))
        assertTrue("another person's phone", approvalAdminChats(claim, true, DeviceOwner(5, "Kim", chatsFollow = true), true))
        assertEquals(
            "$APPROVAL_ADMIN_CHATS It should show the code 1234.",
            approvalDetail(claim, liveAdmin = true, adminChats = true),
        )
        // Not for: confirmed (it has its own sentence), no live admin, no flag, not a claim.
        assertFalse(approvalAdminChats(claim, true, confirmed, liveAdmin = true))
        assertFalse(approvalAdminChats(claim, true, notConfirmed, liveAdmin = false))
        assertFalse(approvalAdminChats(claim, false, notConfirmed, liveAdmin = true))
        assertFalse(approvalAdminChats(request("new_person"), true, notConfirmed, liveAdmin = true))
        assertEquals("It should show the code 1234.", approvalDetail(claim, liveAdmin = true))
        // Both flags never double up: the confirmed sentence wins.
        assertEquals(
            "$APPROVAL_SHOWS_CHATS It should show the code 1234.",
            approvalDetail(claim, showsChats = true, adminChats = true),
        )
    }

    // ── A mic turn in a new chat ─────────────────────────────────────────

    @Test fun aSpokenTurnInANewChatReadsTheListAgain() {
        assertTrue(reloadsAfterMic(openedEmpty = true, spoke = true))
        assertFalse("nothing was said", reloadsAfterMic(openedEmpty = true, spoke = false))
        assertFalse("a chat that already had messages keeps following", reloadsAfterMic(openedEmpty = false, spoke = true))
    }

    // ── Reply details ────────────────────────────────────────────────────

    private fun facts(role: String?, model: String? = "m1", vm: String? = null, readNothing: Boolean = false) = MessageFacts(
        id = 1, threadId = 1, role = "assistant", content = "x", createdAt = null, model = model,
        error = null, imageNames = emptyList(), stats = ChatStats(model_role = role, vision_model = vm),
        readNothing = readNothing,
    )

    @Test fun theDetailsWordsMatchTheDashboards() {
        assertEquals("m1 (chat model)", modelRow(facts("chat")))
        assertEquals("m1 (vision model: images attached)", modelRow(facts("vision")))
        assertEquals("m1 (chosen for this message)", modelRow(facts("override")))
        assertEquals("m1 (chat model: answered from the attached documents)", modelRow(facts("documents")))
        assertEquals("m1 (chat model: answered from what was looked up)", modelRow(facts("lookup")))
        assertEquals("m1 (chat model: wrote the draft)", modelRow(facts("draft")))
        assertEquals("m1 (chat model: about the video)", modelRow(facts("video")))
        assertEquals("m1", modelRow(facts(null)))
    }

    @Test fun aLetterPhotoNamesBothModelsOrOnlyTheReaderWhenNothingWasRead() {
        assertEquals("v1 (vision model: read the picture) · m1 (chat model: explained it)", modelRow(facts("letter", vm = "v1")))
        assertEquals("v1 (vision model: read the picture)", modelRow(facts("letter", vm = "v1", readNothing = true)))
        assertEquals("m1 (vision model: letter photo, not finished)", modelRow(facts("letter")))
        // Like the dashboard: no reply model, no row (even with a reader).
        assertNull(modelRow(facts("letter", model = null, vm = "v1")))
    }

    @Test fun noWordsReadMeansEveryReadSourceIsEmpty() {
        assertTrue(readNothing(listOf("", "  ")))
        assertFalse("nothing was read at all", readNothing(emptyList()))
        assertFalse(readNothing(listOf("", "Dear Sam")))
    }
}
