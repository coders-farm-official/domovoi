package com.domovoi.app.ui.components

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/** A full-screen page that scrolls must stay clear of the navigation bar:
 *  read from the sources, since a unit test has no window insets. */
class FullScreenPageSourceTest {
    private val main: File = listOf(File("src/main/java"), File("app/src/main/java"))
        .firstOrNull { it.isDirectory } ?: error("cannot find the sources from ${File(".").absolutePath}")

    private fun source(path: String) = File(main, "com/domovoi/app/$path").readText()

    @Test fun thePagePadsItsContentFromTheBars() {
        val page = source("ui/components/FullScreenPage.kt")
        assertTrue("decorFitsSystemWindows = false" in page)
        assertTrue("safeDrawingPadding()" in page)
    }

    @Test fun phoneBackupAndTheSourceSheetUseIt() {
        val missing = listOf("ui/screens/backup/PhoneBackupScreen.kt", "ui/screens/chat/ChatDocsUi.kt")
            .filterNot { "FullScreenPage(" in source(it) }
        assertEquals(emptyList<String>(), missing)
    }
}
