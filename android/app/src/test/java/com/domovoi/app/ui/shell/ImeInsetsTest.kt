package com.domovoi.app.ui.shell

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Guards the soft-keyboard fix, read straight from the module's sources.
 *
 * This is a LAYOUT bug: the real proof is a screenshot with the keyboard up,
 * and those live with the run evidence. What a JVM test CAN do is stop the
 * fix being quietly undone, and there is a specific way that would happen —
 * see [theFixIsNotTheContentWindowInsetsNoOp] and [noModalBottomSheetGrowsATextField].
 *
 * A Compose UI test is deliberately not attempted. The module has no
 * androidTest source set and no ui-test dependency, and more to the point
 * ComposeTestRule never raises a real system IME, so `WindowInsets.ime` stays
 * zero and such a test would pass just as happily against the broken code.
 */
class ImeInsetsTest {

    /** Gradle runs unit tests from the module directory; fall back to the
     *  android/ root in case the runner starts one level up. */
    private fun moduleFile(rel: String): File =
        listOf(File(rel), File("app/$rel")).firstOrNull { it.isFile }
            ?: error("cannot find $rel from ${File(".").absolutePath}")

    private fun source(rel: String): String =
        moduleFile("src/main/java/com/domovoi/app/$rel").readText()

    /** Never a vacuous pass: if neither path resolves, say so loudly. */
    private fun sourceRoot(): File =
        listOf(
            File("src/main/java/com/domovoi/app"),
            File("app/src/main/java/com/domovoi/app"),
        ).firstOrNull { it.isDirectory }
            ?: error("cannot find the source root from ${File(".").absolutePath}")

    private val kotlinSources: List<Pair<File, String>> by lazy {
        sourceRoot().walkTopDown()
            .filter { it.isFile && it.extension == "kt" }
            .map { it to it.readText() }
            .toList()
            .also { assertTrue("no sources under ${sourceRoot().absolutePath}", it.size > 50) }
    }

    private val appShell by lazy { source("ui/shell/AppShell.kt") }

    // ---- the shells -------------------------------------------------------

    @Test fun bothCompactScaffoldsRouteTheirBottomBarThroughBottomChrome() {
        // BottomChrome is what makes the bottomBar slot exactly as tall as the
        // keyboard, which is what Scaffold uses as the body's bottom padding.
        // Two Scaffolds: OfflineShell and CompactShell.
        assertEquals(appShell, 2, Regex("bottomBar = \\{\\s*\\n\\s*BottomChrome \\{").findAll(appShell).count())
        assertEquals(appShell, 2, Regex("\\bScaffold\\(").findAll(appShell).count())
    }

    @Test fun bottomChromeConsumesTheKeyboardInsetAndDropsTheChromeUnderIt() {
        val body = appShell.substringAfter("private fun BottomChrome(").substringBefore("\n}")
        assertTrue(body, body.contains("windowInsetsPadding(WindowInsets.ime)"))
        assertTrue(body, body.contains("if (!keyboardUp())"))
    }

    @Test fun theTabletShellsShrinkToo() {
        // RailShell (MEDIUM) and DrawerShell (EXPANDED) use no Scaffold at
        // all, so a Scaffold-only fix would silently miss tablet and a phone
        // in landscape. Their roots carry imePadding() instead, and their
        // docked player + navigation-bar spacer are dropped with the keyboard.
        assertEquals(appShell, 2, Regex("Row\\(Modifier\\.fillMaxSize\\(\\)\\.imePadding\\(\\)\\)").findAll(appShell).count())
        assertEquals(appShell, 2, Regex("^\\s*BottomChromeColumn\\(\\)$", RegexOption.MULTILINE).findAll(appShell).count())
        val body = appShell.substringAfter("private fun BottomChromeColumn(").substringBefore("\n}")
        assertTrue(body, body.contains("if (!keyboardUp())") && body.contains("DockedPlayer()"))
    }

    /**
     * Every file that reads the keyboard inset, and the ONLY functions in each
     * that are allowed to. A read is an invalidation scope: `WindowInsets.ime`
     * is snapshot state that Compose rewrites on every frame of the ~250ms IME
     * animation, so a read in a screen body recomposes that screen — caret and
     * all — about 15 times per animation. Every one of these is a leaf that
     * composes only chrome.
     */
    private val insetLeavesByFile = mapOf(
        "ui/shell/AppShell.kt" to
            setOf("BottomChrome", "BottomChromeColumn", "TopChrome", "keyboardCrowdsTheWindow", "keyboardUp"),
        "ui/components/Kit.kt" to setOf("PageHeader"),
        "ui/screens/documents/DocumentsEditor.kt" to setOf("MarkdownToolbar", "EditorHeader"),
        "ui/screens/chat/ChatScreen.kt" to setOf("ThreadTitleRow", "ChatPaneGutter"),
        "ui/screens/satellites/SatelliteDetail.kt" to setOf("CardHeader", "CardTabStrip"),
    )

    @Test fun theKeyboardReadsSitInLeafComposablesNotInTheShellBodies() {
        // keyboardUp() reads a snapshot state Compose updates on every frame of
        // the IME animation, so its READ SITE is the invalidation scope. Called
        // inline in RailShell/DrawerShell it invalidated the whole shell —
        // rail/drawer item lambdas and the ScreenRouter call site — about 15
        // times per animation. Every read must live in a small leaf.
        //
        // This walks the screen files too, not just the shell: the landscape
        // fix now lives as much in PageHeader, MarkdownToolbar, EditorHeader,
        // ThreadTitleRow, ChatPaneGutter, CardHeader and CardTabStrip as it
        // does in TopChrome, and a read leaking out of any of them costs the
        // same recompositions.
        val offenders = mutableSetOf<String>()
        for ((rel, leaves) in insetLeavesByFile) {
            var enclosing = "<file>"
            for (line in source(rel).lines()) {
                Regex("fun (\\w+)\\(").find(line)?.let { enclosing = it.groupValues[1] }
                val reads = line.contains("keyboardUp()") ||
                    line.contains("keyboardCrowdsTheWindow()") ||
                    line.contains("WindowInsets.ime")
                if (reads && !line.trimStart().startsWith("//") && !line.trimStart().startsWith("*")) {
                    if (enclosing !in leaves) offenders.add("$rel $enclosing: ${line.trim()}")
                }
            }
        }
        assertEquals("a keyboard-inset read escaped into a screen or shell body", emptySet<String>(), offenders)
    }

    @Test fun everyChromeCollapseThatBuysLandscapeItsPixelsIsStillThere() {
        // MEASURED, landscape phone, 1080px tall, IME top 394 — the shell hands
        // a screen 320px and these collapses are what put a caret in it:
        //
        //   PageHeader       16 screens' title+sub block
        //   MarkdownToolbar  editor body 63px -> line 01 visible
        //   EditorHeader     editor body 139px -> 238px, and the document
        //                    finally scrolls by gesture (line 60 reachable)
        //   ThreadTitleRow   chat composer squashed below its own minimum and
        //                    drawing NO TEXT -> composer renders, list gets 147px
        //   ChatPaneGutter   84px of whitespace round a composer with no room
        //   CardHeader       satellite announce field ABSENT from the dump ->
        //   CardTabStrip     field 205..352 with 'send' visible
        //
        // None of them is guarded by behaviour anywhere: deleting the one line
        // from PageHeader or MarkdownToolbar used to leave all 117 tests green
        // while landscape silently went back to unusable. Each looks like a
        // surprising side effect in a title component, which is exactly how it
        // gets tidied away.
        val collapses = listOf(
            Triple("ui/components/Kit.kt", "PageHeader", "if (keyboardCrowdsTheWindow()) return"),
            Triple("ui/screens/documents/DocumentsEditor.kt", "MarkdownToolbar", "if (keyboardCrowdsTheWindow()) return"),
            Triple("ui/screens/documents/DocumentsEditor.kt", "EditorHeader", "if (keyboardCrowdsTheWindow()) {"),
            Triple("ui/screens/chat/ChatScreen.kt", "ThreadTitleRow", "if (keyboardCrowdsTheWindow()) return"),
            // Chat's header in every place (One Chat): the phone chat's too.
            Triple("ui/screens/chat/ChatHome.kt", "ChatHeader", "if (keyboardCrowdsTheWindow()) return"),
            Triple("ui/screens/chat/ChatScreen.kt", "ChatPaneGutter", "if (keyboardCrowdsTheWindow())"),
            Triple("ui/screens/satellites/SatelliteDetail.kt", "CardHeader", "if (keyboardCrowdsTheWindow()) return"),
            Triple("ui/screens/satellites/SatelliteDetail.kt", "CardTabStrip", "if (keyboardCrowdsTheWindow()) return"),
        )
        for ((rel, fn, needle) in collapses) {
            val body = composableBody(fn) ?: error("$rel: fun $fn( is gone")
            assertTrue("$rel: $fn no longer collapses in a crowded window", body.contains(needle))
        }
        // …and the screens still CALL them. A leaf nobody composes collapses
        // nothing, and inlining the title row back into the pane is exactly
        // the shape of the bug it was extracted to fix.
        val chat = source("ui/screens/chat/ChatScreen.kt")
        assertTrue(chat, chat.contains("ThreadTitleRow(title, frame, shareChat)"))
        assertEquals(chat, 2, Regex("^\\s*ChatPaneGutter\\(\\)$", RegexOption.MULTILINE).findAll(chat).count())
        // The pane's own vertical padding moved INTO ChatPaneGutter; left on
        // the Column it is 84px of a 320px window spent on whitespace.
        assertTrue(chat, chat.contains("Column(Modifier.fillMaxSize().padding(horizontal = 16.dp))"))
        val sat = source("ui/screens/satellites/SatelliteDetail.kt")
        // 1.5.0: the room screen (satellites inside their room) passes the room.
        assertTrue(sat, sat.contains("CardHeader(shownRoom, row, roomId, onClose)") && sat.contains("CardTabStrip(tabs, shown)"))
        assertTrue(source("ui/screens/documents/DocumentsEditor.kt"), source("ui/screens/documents/DocumentsEditor.kt").contains("EditorHeader("))
    }

    @Test fun everyShellRoutesItsTopBarThroughTopChrome() {
        // A phone in landscape is width class EXPANDED with ~150dp left above
        // the keyboard; a breadcrumb bar in that costs the caret its line. All
        // four shells (OfflineShell, CompactShell, RailShell, DrawerShell) hand
        // their top chrome to TopChrome, which drops it in a window that short.
        assertEquals(appShell, 4, Regex("TopChrome \\{").findAll(appShell).count())
        val body = appShell.substringAfter("private fun TopChrome(").substringBefore("\n}")
        assertTrue(body, body.contains("if (keyboardCrowdsTheWindow())"))
        // Dropped, but not INTO the status bar: the slot keeps that inset, both
        // because Scaffold falls back to its own insets for an empty topBar and
        // because nothing else consumes statusBars in the tablet shells.
        assertTrue(body, body.contains("windowInsetsPadding(WindowInsets.statusBars)"))
        val crowds = appShell.substringAfter("fun keyboardCrowdsTheWindow(").substringBefore("\n}")
        assertTrue(crowds, crowds.contains("WindowInsets.ime.getBottom"))
        assertTrue(crowds, crowds.contains("screenHeightDp"))
        assertTrue(crowds, crowds.contains("CONTENT_FLOOR"))
    }

    @Test fun theToastHostConsumesTheKeyboardInset() {
        // The toast Column is a SIBLING of the shells, so their consumption
        // cannot reach it: without this, "saved" / "save failed" renders 96dp
        // up the window — behind the keyboard — and auto-dismisses unseen,
        // which is precisely the message you need while typing.
        assertTrue(appShell, appShell.contains("Modifier.align(Alignment.BottomCenter).imePadding()"))
    }

    @Test fun theFixIsNotTheContentWindowInsetsNoOp() {
        // The obvious-looking fix, `contentWindowInsets = systemBars.union(ime)`
        // on the shell Scaffolds, moves ZERO pixels here and reads as correct
        // in review. material3 1.3.1's ScaffoldLayout computes the body's
        // bottom padding as
        //     if (bottomBarPlaceables.isEmpty() || bottomBarHeight == null)
        //         contentWindowInsets.calculateBottomPadding()
        //     else bottomBarHeight.toDp()
        // and these shells always have a bottomBar, so the inset's bottom
        // component is discarded. If someone "simplifies" the fix into that,
        // this fails. (The comment in AppShell.kt says all this too, which is
        // why only real code lines are searched.)
        val code = appShell.lines()
            .filterNot { it.trimStart().startsWith("//") || it.trimStart().startsWith("*") }
            .joinToString("\n")
        assertFalse(code, code.contains("contentWindowInsets"))
    }

    // ---- the screens the shells cannot reach ------------------------------

    @Test fun theScreenOutsideEveryShellCarriesItsOwnKeyboardInset() {
        // PairingScreen renders behind an early return in ShellContent, before
        // any Scaffold exists. Without this it centres its content in a box
        // that is still the full window height AND its verticalScroll has a
        // range of zero, so scrolling to reveal the field is a genuine no-op.
        // (The server picker used to be the second such screen; it now lives
        // in ConnectionDialog, a dialog window the keyboard resizes itself.)
        val src = source("ui/screens/settings/PairingScreen.kt")
        assertTrue(src, src.contains("Box(Modifier.fillMaxSize().imePadding(), contentAlignment = Alignment.Center)"))
        assertTrue(appShell, appShell.contains("PairingScreen("))
        assertFalse(appShell, appShell.contains("StartupScreen()"))
    }

    @Test fun chatRepinsItsListOnTheSettledViewportNotOnAKeyboardBoolean() {
        // Shrinking the body shortens the message list. Re-running the
        // autoscroll on a keyboard-up BOOLEAN does NOT fix it: the inset goes
        // non-zero at the START of the IME animation, so the scroll happens
        // while the body is still full height and nothing re-runs after the
        // shrink — measured, with 16 messages, as 15 and 16 never rendered and
        // 14 clipped to 5px. The viewport is the settled fact.
        val chat = source("ui/screens/chat/ChatScreen.kt")
        assertTrue(chat, chat.contains("info.viewportEndOffset"))
        assertTrue(chat, chat.contains("distinctUntilChanged()"))
        val chatCode = chat.lines()
            .filterNot { it.trimStart().startsWith("//") || it.trimStart().startsWith("*") }
            .joinToString("\n")
        assertFalse("chat is keyed on a keyboard boolean again", chatCode.contains("WindowInsets.ime"))
    }

    @Test fun chatRepinsOnlyOnAShrinkAndOnlyForAReaderWhoWasAtTheNewest() {
        // The price of the re-pin, and both halves are load-bearing:
        //
        //  * WITHOUT the shrink test, the keyboard CLOSING re-pins too — growth
        //    emits from the same flow — so dismissing the keyboard to read more
        //    of the thread throws you back to the newest message.
        //  * WITHOUT the at-the-newest test, scrolling back to re-read
        //    something and tapping the composer yanks the list to the end.
        //
        // And the flag has to be decided on the emissions where the viewport
        // did NOT change. Asking "is the last item visible?" AFTER the shrink
        // always answers no — the tail sliding out is the shrink — so a naive
        // guard there makes the whole re-pin inert and quietly brings back the
        // measured 15-and-16-never-rendered bug.
        val chat = source("ui/screens/chat/ChatScreen.kt")
        val effect = chat.substringAfter("LaunchedEffect(listState) {").substringBefore("\n    }")
        assertTrue(effect, effect.contains("var lastEnd"))
        assertTrue(effect, effect.contains("var readerAtNewest"))
        assertTrue("the shrink test is gone: closing the keyboard will yank the list", effect.contains("end < lastEnd"))
        assertTrue(
            "the reader-position test is gone: tapping the composer will yank a scrolled-back thread",
            effect.contains("readerAtNewest = lastVisible >= transcript.size - 1"),
        )
        assertTrue(
            "readerAtNewest must be decided while the viewport is UNCHANGED, or the re-pin goes inert",
            effect.contains("if (end == lastEnd)"),
        )
        // Exactly one re-pin, and it is behind both guards.
        assertEquals(effect, 1, Regex("scrollToItem\\(").findAll(effect).count())
        assertTrue(effect, effect.contains("if (shrank && readerAtNewest && transcript.isNotEmpty())"))
    }

    @Test fun theSheetGridKeepsSlackUnderABroughtIntoViewCell() {
        // The shell ends the grid at the keyboard; LazyColumn's bring-into-view
        // then lands a tapped cell as the last row, and that row GROWS ~50px as
        // it takes focus, which put the caret on the IME's top pixel.
        // contentPadding does NOT fix it — measured, the geometry was identical
        // — because bring-into-view aims at the item and contentPadding only
        // adds space after the last one. Ending the grid's VIEWPORT short does.
        val sheet = source("ui/screens/documents/SheetEditor.kt")
        assertTrue(sheet, Regex("fillMaxSize\\(\\)\\.padding\\(bottom = \\d+\\.dp\\)").containsMatchIn(sheet))
    }

    // ---- the one hole the root fix provably cannot reach -------------------

    /** Every form of text field in this app: 25 files use OutlinedTextField,
     *  one TextField, one BasicTextField. A regex that misses the first form
     *  misses the app. */
    private val fieldCall = Regex("\\b(Outlined|Basic)?TextField\\(")

    /**
     * The whole of the call whose name starts at [at] — argument list AND
     * trailing lambda — so a guard can ask about ONE ModalBottomSheet rather
     * than about its whole file. The trailing lambda is the part that matters
     * and the part easy to forget: `ModalBottomSheet(a, b) { body }` keeps its
     * body OUTSIDE the parens, so a paren-only slice sees no sheet content at
     * all and every sheet in the app passes. (Verified by injecting a field.)
     *
     * Parens and braces inside string literals are not tracked; an unbalanced
     * one widens the slice, which can only make the guard looser about where
     * imePadding sits, never blind to a missing one.
     */
    private fun callSlice(src: String, at: Int): String {
        val start = src.indexOf('(', at)
        if (start < 0) return ""
        var end = src.length
        var depth = 0
        for (i in start until src.length) {
            when (src[i]) {
                '(' -> depth++
                ')' -> if (--depth == 0) { end = i + 1; break }
            }
        }
        var i = end
        while (i < src.length && src[i].isWhitespace()) i++
        if (i >= src.length || src[i] != '{') return src.substring(start, end)
        depth = 0
        for (j in i until src.length) {
            when (src[j]) {
                '{' -> depth++
                '}' -> if (--depth == 0) return src.substring(start, j + 1)
            }
        }
        return src.substring(start)
    }

    /** The body of `fun <name>(` wherever in the module it is declared. */
    private fun composableBody(name: String): String? {
        for ((_, src) in kotlinSources) {
            val at = Regex("\\bfun $name\\(").find(src)?.range?.first ?: continue
            val open = src.indexOf('{', src.indexOf(')', at).coerceAtLeast(at))
            if (open < 0) continue
            var depth = 0
            for (i in open until src.length) {
                when (src[i]) {
                    '{' -> depth++
                    '}' -> if (--depth == 0) return src.substring(open, i + 1)
                }
            }
        }
        return null
    }

    @Test fun noModalBottomSheetGrowsATextField() {
        // material3's ModalBottomSheetDialogWrapper calls
        // setSoftInputMode(SOFT_INPUT_ADJUST_NOTHING) on API 30+, so a modal
        // sheet is a separate window that ignores the keyboard entirely and
        // that nothing in AppShell can reach. Today every sheet in the app is
        // a picker with no text input, which is the only reason this is not a
        // bug. If one ever grows a field it needs its OWN imePadding() on the
        // sheet content — this test is the tripwire that says so.
        //
        // Scoped to the sheet's own call, not to its file: PairingScreen.kt and
        // ServerPicker.kt already carry imePadding() on unrelated root Boxes,
        // so a file-level exemption pre-exempts them. And it follows the sheet
        // one level into the composables it names, because the app already
        // composes sheet bodies from other files (CalendarScreen's sheet
        // renders EventDetailContent, which lives in EventEditor.kt).
        val offenders = mutableListOf<String>()
        for ((f, src) in kotlinSources) {
            for (m in Regex("ModalBottomSheet\\(").findAll(src)) {
                val sheet = callSlice(src, m.range.first)
                if (sheet.contains("imePadding()")) continue
                val reach = StringBuilder(sheet)
                Regex("\\b([A-Z][A-Za-z0-9_]*)\\(").findAll(sheet)
                    .map { it.groupValues[1] }
                    .filterNot { it == "ModalBottomSheet" || fieldCall.containsMatchIn("$it(") }
                    .distinct()
                    .forEach { callee -> composableBody(callee)?.let { reach.append(it) } }
                if (fieldCall.containsMatchIn(reach) && !reach.contains("imePadding()")) {
                    offenders.add("${f.path}:${src.take(m.range.first).count { it == '\n' } + 1}")
                }
            }
        }
        assertEquals(
            "a ModalBottomSheet gained a text field: its window uses " +
                "ADJUST_NOTHING, so it must consume WindowInsets.ime itself",
            emptyList<String>(), offenders,
        )
    }
}
