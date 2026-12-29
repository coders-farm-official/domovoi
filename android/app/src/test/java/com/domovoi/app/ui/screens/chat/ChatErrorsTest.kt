package com.domovoi.app.ui.screens.chat

import com.domovoi.app.net.decode
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Pictures in chat when the vision model isn't installed (2026-10-11: a
 * picture got "Client error '404 Not Found' for url 'http://localhost:
 * 11434/api/chat'" in red): the paperclip explains instead of opening the
 * picker, and a reply's coded error reads as the same plain sentence the
 * server and the dashboard use (web/static/chat_details.js).
 */
class ChatErrorsTest {

    private val missing = ChatModelsInfo(
        installed = listOf("llama3.2:3b", "qwen2.5:7b", "qwen3:8b"),
        vision_model = "qwen2.5vl:7b",
        vision_installed = false,
    )

    @Test fun theVisionRefusalNamesNoModel() {
        assertEquals(
            "Pictures can't be read here yet. An admin can turn this on in Settings → Chat & AI → Models.",
            PICTURES_OFF_TEXT,
        )
        assertFalse(PICTURES_OFF_TEXT.contains("vision model"))
    }

    @Test fun theServerSaysWhetherAPictureWouldBeRefused() {
        assertTrue(visionMissing(missing))
        assertFalse(visionMissing(missing.copy(vision_installed = true)))
        // Not read yet: leave it to the send.
        assertFalse(visionMissing(null))
    }

    @Test fun anOlderServerIsJudgedByItsList() {
        val old = missing.copy(vision_installed = null)
        assertTrue(visionMissing(old))
        assertFalse(visionMissing(old.copy(installed = old.installed + "qwen2.5vl:7b")))
        // Ollama names an untagged model ":latest", and case doesn't count.
        assertFalse(visionMissing(old.copy(vision_model = "LLaVA", installed = listOf("llava:latest"))))
        // An empty list is Ollama not answering, not "nothing installed".
        assertFalse(visionMissing(old.copy(installed = emptyList())))
        // No vision model set at all.
        assertTrue(visionMissing(old.copy(vision_model = "")))
    }

    @Test fun thePaperclipExplainsBeforeItOpensThePicker() {
        assertEquals(AttachAction.ExplainVision, attachAction(missing, attached = 0))
        // The explanation wins over the cap: no picture can go anyway.
        assertEquals(AttachAction.ExplainVision, attachAction(missing, attached = MAX_CHAT_IMAGES))
        val ok = missing.copy(vision_installed = true)
        assertEquals(AttachAction.Pick, attachAction(ok, attached = 0))
        assertEquals(AttachAction.AtCap, attachAction(ok, attached = MAX_CHAT_IMAGES))
        // Unknown (Ollama down, or the read not back yet): the picker opens.
        assertEquals(AttachAction.Pick, attachAction(null, attached = 0))
    }

    @Test fun theAcceptedFilesAreSpelledOut() {
        assertEquals(
            "Chat takes text, pictures and documents, up to 4 of each a message. Pictures: PNG, JPEG, GIF, WebP " +
                "or BMP, and phone photos in HEIC or AVIF, which this phone turns into a JPEG first. Documents: " +
                "PDF, Word (.docx), OpenDocument (.odt), Excel (.xlsx), CSV, text or markdown.",
            CHAT_ACCEPTS,
        )
        assertEquals(4, MAX_CHAT_IMAGES)
        assertEquals(4, MAX_CHAT_DOCUMENTS)
    }

    @Test fun aVisionRefusalRendersAsTheExplanation() {
        val view = chatErrorView("The vision model qwen2.5vl:7b isn't installed", "vision_model_missing")!!
        assertEquals(PICTURES_OFF_TEXT, view.text)
        assertEquals("vision_model_missing", view.code)
        assertFalse("a member is offered no Models link", view.models)
    }

    // ── Member and admin, as the dashboard words them (chat_details.js) ──

    @Test fun aMemberNeverReadsAModelNameInAnError() {
        fun member(code: String, role: String?) = chatErrorView("The model m isn't installed.", code, admin = false, modelRole = role)!!.text
        assertEquals("Chat can't answer here yet. An admin can fix this in Settings → Chat & AI → Models.", member("model_missing", "chat"))
        assertEquals("Chat can't answer here yet. An admin can fix this in Settings → Chat & AI → Models.", member("model_missing", null))
        assertEquals(PICTURES_OFF_TEXT, member("model_missing", "letter"))
        assertEquals(PICTURES_OFF_TEXT, member("model_missing", "vision"))
        assertEquals(PICTURES_OFF_TEXT, member("vision_unsupported", "vision"))
        assertEquals(PICTURES_OFF_TEXT, member("vision_model_missing", "vision"))
        assertEquals(
            "This picture couldn't be read: there isn't enough memory free right now. Try again in a few minutes.",
            member("model_memory", "vision"),
        )
        assertEquals(PICTURE_MEMORY_TEXT, member("model_memory", "letter"))
        assertEquals(
            "There isn't enough memory free to answer right now. Try again in a few minutes.",
            member("model_memory", "documents"),
        )
    }

    @Test fun aSignedInAdminReadsTheServersSentenceAndTheModelToInstall() {
        val sentence = "The model llama3.2:3b isn't installed."
        assertEquals(sentence, chatErrorView(sentence, "model_missing", admin = true, modelRole = "chat")!!.text)
        assertEquals(sentence, chatErrorView(sentence, "model_memory", admin = true, modelRole = "vision")!!.text)
        assertEquals(sentence, chatErrorView(sentence, "vision_unsupported", admin = true, modelRole = "vision")!!.text)
        val vision = chatErrorView("x", "vision_model_missing", admin = true, model = "qwen2.5vl:7b")!!
        assertEquals(
            "Pictures need the vision model qwen2.5vl:7b, which isn't installed on this Domovoi. " +
                "An admin can install it in Settings → Chat & AI → Models, or pick another vision model there.",
            vision.text,
        )
        assertEquals(
            "Pictures need a vision model, and none is set on this Domovoi. " +
                "An admin can pick one in Settings → Chat & AI → Models.",
            visionMissingText("", admin = true),
        )
        assertEquals(PICTURES_OFF_TEXT, visionMissingText("qwen2.5vl:7b", admin = false))
        assertTrue(vision.models)
    }

    @Test fun aCallMeantForAnotherHouseNeverCarriesTheAdminToken() {
        val here = "http://192.168.1.20:6369"
        assertTrue(adminTokenMayGo(true, null, here))
        assertTrue(adminTokenMayGo(true, "$here/", here))
        assertFalse(adminTokenMayGo(true, "http://192.168.1.21:6369", here))
        assertFalse(adminTokenMayGo(false, null, here))
        val call = java.io.File("../../android/app/src/main/java/com/domovoi/app/ui/screens/chat/ChatAsAdmin.kt").readText()
        assertTrue(call.contains("if (adminTokenMayGo(adminHere("))
    }

    @Test fun anAdminSessionForAnotherHouseIsNotAnAdminHere() {
        val here = "http://192.168.1.20:6369"
        val signedIn = com.domovoi.app.net.AdminSession.State.SignedIn(here, null)
        assertTrue(adminHere(signedIn, here))
        assertTrue("normalized: a trailing slash", adminHere(signedIn, "$here/"))
        assertFalse(adminHere(signedIn, "http://192.168.1.21:6369"))
        assertFalse(adminHere(com.domovoi.app.net.AdminSession.State.SignedOut, here))
        // A day kept for later is not a live session: no admin until it is resumed.
        assertFalse(adminHere(com.domovoi.app.net.AdminSession.State.Kept(here, 1L), here))
        val dir = "../../android/app/src/main/java/com/domovoi/app/ui/screens/chat/"
        val place = java.io.File(dir + "ServerChatPlace.kt").readText()
        assertTrue(place.contains("val asAdmin = adminHere(adminState, adminServer)"))
        assertFalse(place.contains("adminState is AdminSession.State.SignedIn"))
        val call = java.io.File(dir + "ChatAsAdmin.kt").readText()
        assertTrue(call.contains("adminHere(app.admin.state.value, app.prefs.serverUrl.value)"))
        assertFalse(call.contains("app.admin.signedIn"))
        // A member's view can never offer the Models link, and an admin's does.
        for (code in listOf("vision_model_missing", "model_missing", "vision_unsupported", "model_memory")) {
            assertFalse(code, chatErrorView("x", code, admin = false)!!.models)
            assertTrue(code, chatErrorView("x", code, admin = true)!!.models)
        }
        val src = java.io.File("../../android/app/src/main/java/com/domovoi/app/ui/screens/chat/ChatScreen.kt")
            .takeIf { it.isFile }!!.readText()
        assertTrue(src.contains("val chatAdmin = adminHere(chatAdminState, app.prefs.serverUrl.value)"))
        assertTrue(src.contains("val chatAdmin = adminHere(bubbleAdminState, app.prefs.serverUrl.value)"))
    }

    @Test fun otherErrorsAreTheSameForMembersAndAdmins() {
        for (admin in listOf(false, true)) {
            assertEquals("Domovoi couldn't reach it.", chatErrorView("Domovoi couldn't reach it.", "model_unreachable", admin)!!.text)
        }
    }

    @Test fun theChatHintsAndNotesSayNoVisionModel() {
        assertEquals("attach a document or a picture to ask about it", attachHint(picturesOff = false))
        assertEquals("attach a document to ask about it", attachHint(picturesOff = true))
        assertEquals("start one — attach a document or a picture to ask about it", emptyHint(listOf(ChatPlaceKind.Server), null))
        assertEquals("start one — attach a document to ask about it", emptyHint(listOf(ChatPlaceKind.Server), null, picturesOff = true))
        val src = java.io.File("../../android/app/src/main/java/com/domovoi/app/ui/screens/chat/ChatScreen.kt")
            .takeIf { it.isFile } ?: java.io.File("../android/app/src/main/java/com/domovoi/app/ui/screens/chat/ChatScreen.kt")
        val text = src.readText()
        assertFalse(text.contains("aren't set up"))
        assertTrue(text.contains("a picture (can't be read here yet)"))
        // Only a live admin is offered the Models button.
        val errors = (java.io.File("../../android/app/src/main/java/com/domovoi/app/ui/screens/chat/ChatErrors.kt")
            .takeIf { it.isFile } ?: java.io.File("../android/app/src/main/java/com/domovoi/app/ui/screens/chat/ChatErrors.kt")).readText()
        assertTrue(errors.contains("if (err.models && admin) OpenModelsButton()"))
        assertTrue(errors.contains("if (admin) OpenModelsButton()"))
        assertTrue(text.contains("chatErrorView(m.error, m.errorCode, chatAdmin, m.model, m.stats?.model_role)"))
        assertTrue(text.contains("PictureNote(visionMissingText(models.data?.vision_model, chatAdmin), chatAdmin"))
    }

    @Test fun nothingInTheAppMatchesTheCoresVideoFailureSentences() {
        // The core's video failures no longer say "vision model" or "chat model";
        // the app shows a job's own words and never compares them.
        val dir = (java.io.File("../../android/app/src/main/java/com/domovoi/app/ui/screens/chat").takeIf { it.isDirectory }
            ?: java.io.File("../android/app/src/main/java/com/domovoi/app/ui/screens/chat"))
        val all = dir.listFiles { f -> f.name.endsWith(".kt") }!!.joinToString("\n") { it.readText() }
        for (old in listOf("Looking at the pictures needs", "Writing the summary needs", "Videos can't be watched here yet", "A summary can't be written here yet")) {
            assertFalse(old, all.contains(old))
        }
    }

    @Test fun noErrorUnderAReplyNamesAModel() {
        for (code in listOf("vision_model_missing", "model_missing", "vision_unsupported", "model_memory")) {
            val view = chatErrorView("The model llama3.2:3b isn't installed. qwen2.5vl:7b too.", code)!!
            assertFalse(code, view.text.contains("llama") || view.text.contains("qwen"))
            assertFalse(code, view.models)
        }
    }

    @Test fun otherCodedErrorsKeepTheServersSentence() {
        val gone = chatErrorView("Domovoi couldn't reach its language model.", "model_unreachable")!!
        assertEquals("Domovoi couldn't reach its language model.", gone.text)
        assertFalse(gone.models)
        for (code in listOf("model_timeout", "model_error", "empty_reply")) {
            assertFalse(code, chatErrorView("x", code)!!.models)
        }
    }

    @Test fun anUncodedErrorIsShownAsItIs() {
        val own = chatErrorView("send failed (offline?)", null)!!
        assertEquals("send failed (offline?)", own.text)
        assertNull(own.code)
        assertFalse(own.models)
        assertNull(chatErrorView(null, "model_error"))
        assertNull(chatErrorView(" ", null))
    }

    @Test fun theRowsCodeAndTheModelsReadDecode() {
        val stats = Json.parseToJsonElement("""{"model_role":"vision","error_code":"vision_model_missing"}""")
            .decode<ChatStats>()
        assertEquals("vision_model_missing", stats.error_code)
        val info = Json.parseToJsonElement(
            """{"installed":["llama3.2:3b"],"default_model":"llama3.2:3b",
               "vision_model":"qwen2.5vl:7b","vision_installed":false,"extra":1}""",
        ).decode<ChatModelsInfo>()
        assertEquals(false, info.vision_installed)
        assertTrue(visionMissing(info))
        // A server that predates the field.
        val old = Json.parseToJsonElement("""{"installed":[],"vision_model":"x"}""").decode<ChatModelsInfo>()
        assertNull(old.vision_installed)
    }
}
