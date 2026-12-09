package com.domovoi.app.ui.screens.files

import com.domovoi.app.net.DomovoiJson
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Files from friend houses (1.6.0, P3) in the app's Files view: the
 * browse entry's received mark (files.py BrowseEntry `from_friend`,
 * `flag_text`), the badge's words (the web's FilesFromFriend), and "Make
 * my own copy" only on a received server file where this phone may write.
 */
class FilesReceivedTest {
    private val browse = """{"library_id":"core:documents","path":"From The Smiths","editable":true,"importable":false,
        "doc_editing":true,"breadcrumb":["From The Smiths"],"entries":[
        {"name":"setup.exe","rel":"From The Smiths/setup.exe","is_dir":false,"size":10,"mtime":1.0,"kind":"other",
         "from_friend":"The Smiths","flag":"program","flag_text":"A program: only open it if you trust it."},
        {"name":"notes.txt","rel":"From The Smiths/notes.txt","is_dir":false,"size":3,"mtime":1.0,"kind":"doc-text",
         "from_friend":"The Smiths","flag":null,"flag_text":null},
        {"name":"ours.txt","rel":"ours.txt","is_dir":false,"size":3,"mtime":1.0,"kind":"doc-text"},
        {"name":"Trip","rel":"Trip","is_dir":true,"kind":"folder","from_friend":null}]}"""

    @Test fun receivedFilesCarryTheirBadge() {
        val (program, notes, ours, folder) = DomovoiJson.decodeFromString(FileBrowse.serializer(), browse).entries
        // The pill says who; the flag is its own line (a pill is one line
        // and cut it off, Testing), shown in bold.
        assertEquals("From The Smiths", receivedBadge(program))
        assertEquals("A program: only open it if you trust it.", receivedFlag(program))
        assertEquals("From The Smiths", receivedBadge(notes))
        assertNull(receivedFlag(notes))
        assertNull(receivedBadge(ours))
        assertNull(receivedFlag(ours.copy(flagText = "A program")))
        assertNull(receivedBadge(folder))
    }

    /** The library picker never says "core" (Testing): a kind only where
     *  it tells something, and read-only. */
    @Test fun theLibraryPickerSaysWhatKindOfLibraryInWords() {
        assertNull(libraryNote(FileLibrary(id = "core:music", kind = "core", editable = true)))
        assertEquals("read-only", libraryNote(FileLibrary(id = "core:music", kind = "core", editable = false)))
        assertEquals("removable drive", libraryNote(FileLibrary(id = "usb:1", kind = "removable", editable = true)))
        assertEquals("from a plugin · read-only", libraryNote(FileLibrary(id = "p:x", kind = "plugin", editable = false)))
        assertNull(libraryNote(FileLibrary(id = "x", kind = "", editable = true)))
    }

    @Test fun makeMyOwnCopyOnlyOnAReceivedServerFileWhereThisPhoneMayWrite() {
        val (program, _, ours, folder) = DomovoiJson.decodeFromString(FileBrowse.serializer(), browse).entries
        assertTrue(offersOwnCopy(program, onPhone = false, canWrite = true))
        assertFalse(offersOwnCopy(program, onPhone = false, canWrite = false))
        assertFalse(offersOwnCopy(program, onPhone = true, canWrite = true))
        assertFalse(offersOwnCopy(ours, onPhone = false, canWrite = true))
        assertFalse(offersOwnCopy(folder.copy(fromFriend = "The Smiths"), onPhone = false, canWrite = true))
    }

    @Test fun aProgramIsAskedAboutFirstAndNothingElseIs() {
        val (program, notes, ours, folder) = DomovoiJson.decodeFromString(FileBrowse.serializer(), browse).entries
        assertEquals("program", program.flag)
        assertTrue(isReceived(program))
        assertTrue(isReceived(notes))
        assertFalse(isReceived(ours))
        assertFalse(isReceived(folder.copy(fromFriend = "The Smiths")))
        assertTrue(asksBeforeOpening(program))
        assertFalse(asksBeforeOpening(notes))
        assertFalse(asksBeforeOpening(notes.copy(flag = "locked")))
        // The house's own program, with no received mark: no question.
        assertFalse(asksBeforeOpening(ours.copy(flag = "program")))
    }

    @Test fun theOpenAnywayQuestionIsPlainWords() {
        assertEquals("Open it anyway?", com.domovoi.app.friendhouses.FhShareWords.OPEN_ANYWAY_TITLE)
        val body = com.domovoi.app.friendhouses.FhShareWords.openAnywayBody("setup.exe", "The Smiths")
        assertTrue(body, body.contains("setup.exe") && body.contains("The Smiths") && body.contains("only open it if you expected it", ignoreCase = true))
        assertFalse(body.contains("program\"") || body.contains("flag"))
        assertTrue(com.domovoi.app.friendhouses.FhShareWords.openAnywayBody("x", null).contains("a friend house"))
    }

    /** A received file is never offered as "Edit": the house's editors
     *  refuse it (409 received_item), so its row opens it raw instead. */
    @Test fun aReceivedFileIsNeverEdited() {
        val (program, notes, ours, _) = DomovoiJson.decodeFromString(FileBrowse.serializer(), browse).entries
        fun verb(e: FileEntry, docEditor: Boolean) = primaryVerb(
            e.name, e.kind, e.isDir, editsInApp = true, docEditor = docEditor,
            downloadOnly = false, opensByDownload = false, received = isReceived(e),
        )
        assertEquals("Edit", verb(ours, docEditor = false))
        assertEquals("Edit", verb(ours.copy(name = "ours.md"), docEditor = true))
        assertEquals("Open", verb(notes, docEditor = false))
        assertEquals("Open", verb(notes.copy(name = "notes.md"), docEditor = true))
        assertEquals("Open", verb(notes.copy(name = "sums.csv"), docEditor = false))
        assertEquals("Open", verb(program, docEditor = false))
        assertEquals("View", verb(notes.copy(name = "cat.png", kind = "image"), docEditor = false))
    }

    @Test fun aReceivedFileIsNeitherAskedAboutInChatNorPrinted() {
        val (_, notes, ours, _) = DomovoiJson.decodeFromString(FileBrowse.serializer(), browse).entries
        assertTrue(askable(ours, phoneChats = false, serverChats = true))
        assertFalse(askable(notes, phoneChats = false, serverChats = true))
        val src = filesScreenSource()
        assertTrue(src.contains("selectedId == OTHER_LIBRARY_ID || isReceived(e)) PrintOffer.None"))
    }

    /** The tap checks for a received file before any editor is chosen. */
    @Test fun theTapAsksOrOpensRawBeforeAnyEditor() {
        val src = filesScreenSource()
        val body = src.substringAfter("fun onEntryPrimary(e: FileEntry)").substringBefore("fun doDelete(")
        val received = body.indexOf("if (asksBeforeOpening(e)) openAnywayEntry = e else openRaw(e)")
        assertTrue(received > 0)
        assertTrue(received < body.indexOf("docEditorRel = e.rel"))
        assertTrue(received < body.indexOf("textEditorRel = e.rel"))
        assertTrue(received < body.indexOf("sheetEditorRel = e.rel"))
        assertTrue(src.contains("title = FhShareWords.OPEN_ANYWAY_TITLE"))
    }

    private fun filesScreenSource(): String {
        val repo = java.io.File(System.getProperty("domovoi.repo.dir") ?: error("domovoi.repo.dir is not set"))
        return java.io.File(repo, "android/app/src/main/java/com/domovoi/app/ui/screens/files/FilesScreen.kt").readText()
    }

    /** No "Send to a friend" in the phone's Files at all (sending files is
     *  the dashboard's in 1.6.0), so never one on a received file. */
    @Test fun theFilesViewOffersNoSendToAFriend() {
        val repo = java.io.File(System.getProperty("domovoi.repo.dir") ?: error("domovoi.repo.dir is not set"))
        val src = java.io.File(repo, "android/app/src/main/java/com/domovoi/app/ui/screens/files/FilesScreen.kt").readText()
        assertFalse(src.contains("send-to-friend") || src.contains("Send to a friend") || src.contains("FhShareWords.SEND"))
    }
}
