package com.domovoi.app.calls

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * A sheet or a full-screen dialog is its own window, over the app's Hang up
 * bar: read from the sources, each is opened through CallWindows.kt, which
 * puts the bar in it.
 */
class CallWindowsSourceTest {
    private val main: File = listOf(File("src/main/java"), File("app/src/main/java"))
        .firstOrNull { it.isDirectory } ?: error("cannot find the sources from ${File(".").absolutePath}")

    private val sources: List<File> = main.walkTopDown()
        .filter { it.extension == "kt" && it.name != "CallWindows.kt" }.toList()

    /** The argument list of the call whose "(" is at [open]. */
    private fun args(text: String, open: Int): String {
        var depth = 0
        for (i in open until text.length) {
            when (text[i]) {
                '(' -> depth++
                ')' -> if (--depth == 0) return text.substring(open, i + 1)
            }
        }
        return text.substring(open)
    }

    @Test fun everySheetCarriesHangUp() {
        val sheet = Regex("""(?<!\w)ModalBottomSheet\s*\(""")
        assertTrue(sources.size > 100)
        assertEquals(emptyList<String>(), sources.filter { sheet.containsMatchIn(it.readText()) }.map { it.name })
    }

    @Test fun everyFullScreenDialogCarriesHangUp() {
        val dialog = Regex("""(?<!\w)Dialog\s*\(""")
        val bare = sources.filter { file ->
            val text = file.readText()
            dialog.findAll(text).any { "usePlatformDefaultWidth = false" in args(text, it.range.last) }
        }
        assertEquals(emptyList<String>(), bare.map { it.name })
    }
}
