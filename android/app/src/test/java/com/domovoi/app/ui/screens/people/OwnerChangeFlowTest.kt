package com.domovoi.app.ui.screens.people

import com.domovoi.app.assistant.PhoneChats
import com.domovoi.app.net.DeviceOwner
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

/**
 * Owner decisions 2026-11-30: every path a person here takes away from the
 * phone's person is warned (a first claim is not); when the phone holds
 * on-phone chats the warning asks keep or delete (Cancel calls the change
 * off); only that "Delete" ever deletes them, never a change nobody here
 * made.
 */
class OwnerChangeFlowTest {
    @get:Rule val tmp = TemporaryFolder()

    private val sam = DeviceOwner(7L, "Sam")

    @Test fun onlyAChangeAwayFromAPersonIsWarned() {
        assertTrue("not me", ownerChangeWarned(sam, null))
        assertTrue("it's Alex's instead / someone else picked in Settings", ownerChangeWarned(sam, 8L))
        assertFalse("a first claim on a nobody's phone", ownerChangeWarned(null, 7L))
        assertFalse("nobody stays nobody", ownerChangeWarned(null, null))
        assertFalse("the same person again", ownerChangeWarned(sam, 7L))
        assertEquals(NOT_ME_TITLE, ownerChangeTitle(null))
        assertEquals("Make this phone Alex’s", ownerChangeTitle("Alex"))
    }

    private class Run(chats: Boolean) {
        val went = mutableListOf<Boolean>()
        var cancelled = 0
        val flow = OwnerChangeFlow(chatsHeld = { chats }, go = { went += it }, cancel = { cancelled++ })
    }

    @Test fun noChatsNoQuestion() = runBlocking {
        val r = Run(chats = false)
        assertEquals(OwnerChangeFlow.Step.Warn, r.flow.step)
        r.flow.continueAfterWarning()
        assertEquals(listOf(false), r.went)
        assertEquals(OwnerChangeFlow.Step.Done, r.flow.step)
    }

    @Test fun withChatsTheQuestionComesAndEachAnswerDoesWhatItSays() = runBlocking {
        val keep = Run(chats = true)
        keep.flow.continueAfterWarning()
        assertEquals(OwnerChangeFlow.Step.Chats, keep.flow.step)
        assertTrue("nothing yet", keep.went.isEmpty())
        keep.flow.keep()
        assertEquals(listOf(false), keep.went)

        val delete = Run(chats = true)
        delete.flow.continueAfterWarning()
        delete.flow.delete()
        assertEquals(listOf(true), delete.went)

        val cancel = Run(chats = true)
        cancel.flow.continueAfterWarning()
        cancel.flow.cancelAll()
        assertTrue("Cancel calls the whole change off", cancel.went.isEmpty())
        assertEquals(1, cancel.cancelled)
        cancel.flow.delete()
        assertTrue("nothing after it ends", cancel.went.isEmpty())
    }

    @Test fun cancelOnTheWarningChangesNothing() = runBlocking {
        val r = Run(chats = true)
        r.flow.cancelAll()
        r.flow.continueAfterWarning()
        assertTrue(r.went.isEmpty())
        assertEquals(1, r.cancelled)
    }

    // ── The chats themselves ─────────────────────────────────────────────

    private fun filesWithChats(): File {
        val files = tmp.newFolder("files")
        val store = PhoneChats.conversations(files)
        store.dir.mkdirs()
        store.save(store.create(1_000L))
        File(files, "chat-docs/attachments/c-1/a.pdf").apply { parentFile!!.mkdirs(); writeText("x") }
        File(files, "chat-docs/drafts/c-1/d/draft.json").apply { parentFile!!.mkdirs(); writeText("{}") }
        PhoneChats.reports(files).save(com.domovoi.app.assistant.ReplyReport(id = "r-1-a", created = 1, question = "q", answer = "a", note = "n"))
        return files
    }

    @Test fun deleteRemovesEveryOnPhoneChatAndKeepLeavesThem() {
        val files = filesWithChats()
        assertTrue(PhoneChats.held(files))
        // Keep (or Cancel): nothing is touched.
        assertEquals(1, PhoneChats.conversations(files).list().size)
        assertEquals(1, PhoneChats.reports(files).list().size)
        assertTrue(PhoneChats.deleteAll(files))
        assertFalse(PhoneChats.held(files))
        assertFalse(File(files, "chat-docs/attachments/c-1").exists())
        assertFalse(File(files, "chat-docs/drafts").exists())
        // R7F-ANDROID-ID-2: the saved reports of its replies go too.
        assertTrue(PhoneChats.reports(files).list().isEmpty())
        assertFalse("none: no question", PhoneChats.held(tmp.newFolder("empty")))
    }

    // ── Wiring: every warned path, and who may delete ───────────────────

    private fun repoFile(rel: String): File =
        listOf("../../$rel", "../$rel").map(::File).first { it.isFile }

    private fun src(rel: String) = repoFile("android/app/src/main/java/com/domovoi/app/$rel").readText()

    @Test fun everyPathAwayFromAPersonGoesThroughTheWarning() {
        val phone = src("ui/screens/people/ThisPhone.kt")
        val section = phone.substringAfter("internal fun ThisPhoneSection(").substringBefore("\n}\n")
        assertTrue(section.contains("PhoneAction.NotMe -> OutlinedButton(enabled = !busy, onClick = { change(null, null) })"))
        assertTrue(section.contains("PhoneAction.ItsTheirsInstead -> OutlinedButton(enabled = !busy, onClick = { change(person.id, person.name) })"))
        assertTrue(section.contains("onClick = { change(person.id, person.name) },"))
        assertTrue(section.contains("if (from != null && ownerChangeWarned(from, pid))"))
        assertTrue(section.contains("ask?.let { OwnerChangeDialogs(it) { ask = null } }"))
        val history = phone.substringAfter("internal fun ListeningHistorySection(")
        assertTrue("this is me on someone else's phone", history.contains("if (from != null && ownerChangeWarned(from, person.id))"))
        assertTrue(history.contains("ownerAsk?.let { OwnerChangeDialogs(it) { ownerAsk = null } }"))
        val panel = src("ui/screens/settings/ConnectionPanel.kt")
        assertTrue("picking another person or nobody in Settings",
            panel.contains("if (from != null && com.domovoi.app.ui.screens.people.ownerChangeWarned(from, person?.id))"))
        assertTrue(panel.contains("OwnerChangeDialogs(it) { ownerAsk = null }"))
    }

    @Test fun onlyAPersonsDeleteEverDeletesOnPhoneChats() {
        val root = repoFile("android/app/src/main/java/com/domovoi/app/AppContainer.kt").parentFile!!
        val callers = root.walkTopDown().filter { it.isFile && it.extension == "kt" }
            .filter { it.readText().contains("deletePhoneChats()") }.map { it.name }.toSet()
        // Claim approval: the same Delete, given before the claim, goes with
        // the ask (collected in AppContainer) or the admin's claim
        // (ClaimApprovalUi), and lands only with the change.
        assertEquals(setOf("AppContainer.kt", "ThisPhone.kt", "ClaimApprovalUi.kt"), callers)
        val app = src("AppContainer.kt")
        assertEquals("defined there, and called only for a collected ask", 2, Regex("""deletePhoneChats\(\)""").findAll(app).count())
        assertTrue(app.contains("if (state.deleteChats) deletePhoneChats()"))
        val admin = src("ui/screens/people/ClaimApprovalUi.kt").substringAfter("internal suspend fun adminClaimHere(").substringBefore("\n}\n")
        val taken = admin.indexOf("rememberDeviceAnswer(app.prefs, server, it)")
        assertTrue("only once the admin's claim is taken", taken in 0 until admin.indexOf("if (deleteChats) app.deletePhoneChats()"))
        val claim = src("ui/screens/people/ThisPhone.kt").substringAfter("internal suspend fun claimHere(").substringBefore("\n}\n")
        assertTrue("only once the change is taken, and only on Delete", claim.contains("if (it.ok && deleteChats) app.deletePhoneChats()"))
        assertNull("PhoneChats.deleteAll only behind deletePhoneChats",
            root.walkTopDown().filter { it.isFile && it.extension == "kt" && it.name !in setOf("AppContainer.kt", "PhoneChats.kt") }
                .firstOrNull { it.readText().contains("PhoneChats.deleteAll") }?.name)
    }
}
