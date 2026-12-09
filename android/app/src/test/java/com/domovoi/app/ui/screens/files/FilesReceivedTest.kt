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
        assertEquals("From The Smiths · A program: only open it if you trust it.", receivedBadge(program))
        assertEquals("From The Smiths", receivedBadge(notes))
        assertNull(receivedBadge(ours))
        assertNull(receivedBadge(folder))
    }

    @Test fun makeMyOwnCopyOnlyOnAReceivedServerFileWhereThisPhoneMayWrite() {
        val (program, _, ours, folder) = DomovoiJson.decodeFromString(FileBrowse.serializer(), browse).entries
        assertTrue(offersOwnCopy(program, onPhone = false, canWrite = true))
        assertFalse(offersOwnCopy(program, onPhone = false, canWrite = false))
        assertFalse(offersOwnCopy(program, onPhone = true, canWrite = true))
        assertFalse(offersOwnCopy(ours, onPhone = false, canWrite = true))
        assertFalse(offersOwnCopy(folder.copy(fromFriend = "The Smiths"), onPhone = false, canWrite = true))
    }

    /** No "Send to a friend" in the phone's Files at all (sending files is
     *  the dashboard's in 1.6.0), so never one on a received file. */
    @Test fun theFilesViewOffersNoSendToAFriend() {
        val repo = java.io.File(System.getProperty("domovoi.repo.dir") ?: error("domovoi.repo.dir is not set"))
        val src = java.io.File(repo, "android/app/src/main/java/com/domovoi/app/ui/screens/files/FilesScreen.kt").readText()
        assertFalse(src.contains("send-to-friend") || src.contains("Send to a friend") || src.contains("FhShareWords.SEND"))
    }
}
