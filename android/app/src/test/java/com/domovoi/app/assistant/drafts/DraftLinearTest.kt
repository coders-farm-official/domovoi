package com.domovoi.app.assistant.drafts

import com.domovoi.app.ui.components.MdBlock
import com.domovoi.app.ui.components.parseMarkdown
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import kotlin.random.Random

/**
 * The linear readers against the patterns and loops they replaced (the same
 * output on random input), and hostile text at the longest draft the app
 * keeps ([CAP]) in good time.
 */
class DraftLinearTest {
    private val repo = listOf("../..", "..").map(::File).first { File(it, "domovoi/drafts/shared_cases.json").isFile }
    private val fonts = HashMap<String, DraftFont>()
    private fun font(stem: String) = fonts.getOrPut(stem) {
        DraftFont.parse(stem, File(repo, "domovoi/drafts/fonts/$stem.ttf").readBytes())
    }
    private fun template(id: String) = DraftTemplates.parse(File(repo, "domovoi/drafts/templates/$id.json").readText())

    private fun random(r: Random, pieces: List<String>, most: Int): String =
        buildString { repeat(r.nextInt(most)) { append(pieces[r.nextInt(pieces.size)]) } }

    private fun same(pieces: List<String>, old: (String) -> Any?, new: (String) -> Any?, rounds: Int = 20_000) {
        val r = Random(7)
        repeat(rounds) {
            val s = random(r, pieces, 24)
            assertEquals("input: " + s.replace("\n", "\\n").replace("\t", "\\t"), old(s), new(s))
        }
    }

    @Test fun linksAsThePatternHadThem() {
        val link = Regex("\\[([^\\]]*)\\]\\([^)]*\\)")
        same(listOf("[", "]", "(", ")", "a", " ", "](", "\n"), { link.replace(it, "$1") }, DraftBlocks::stripLinks)
    }

    @Test fun italicsAsThePatternHadThem() {
        val italic = Regex("(?<![A-Za-z0-9_*])([*_])(?![ \\t])(.+?)(?<![ \\t])\\1(?![A-Za-z0-9_*])")
        same(listOf("*", "_", "a", "1", " ", "\t", ".", "é", "😀", "\n"),
            { italic.replace(it, "$2") }, DraftBlocks::stripItalics)
    }

    @Test fun headingsAsThePatternHadThem() {
        val heading = Regex("^(#{1,6})\\s+(.*?)\\s*#*\\s*$")
        same(listOf("#", "#", " ", " ", "\t", "a", "b.", "*"),
            { s -> heading.matchEntire(s)?.let { it.groupValues[1].length to it.groupValues[2] } }, DraftBlocks::splitHeading)
    }

    @Test fun bulletsAsThePatternHadThem() {
        val bullet = Regex("^\\s*(?:[-*+]|\u2022)\\s+(.*)$")
        same(listOf("-", "*", "+", "\u2022", " ", " ", "\t", "a", "."),
            { bullet.matchEntire(it)?.groupValues?.get(1) }, DraftBlocks::bulletText)
    }

    /** The wrap as it was: every candidate and every shorter prefix measured. */
    private fun oldWrap(text: String, f: DraftFont, size: Int, room: Int): List<String> {
        val words = text.split(" ").filter { it.isNotEmpty() }
        if (words.isEmpty()) return emptyList()
        val lines = mutableListOf<String>()
        var cur = ""
        for (w in words) {
            val cand = if (cur.isEmpty()) w else "$cur $w"
            if (DraftLayout.fits(cand, f, size, room)) {
                cur = cand
                continue
            }
            if (cur.isNotEmpty()) lines += "$cur "
            cur = w
            while (!DraftLayout.fits(cur, f, size, room) && cur.codePointCount(0, cur.length) > 1) {
                val cps = cur.codePoints().toArray()
                var n = cps.size - 1
                while (n > 1 && !DraftLayout.fits(String(cps, 0, n), f, size, room)) n--
                lines += String(cps, 0, n)
                cur = String(cps, n, cps.size - n)
            }
        }
        lines += cur
        return lines
    }

    @Test fun wrappingAsItWas() {
        val f = font("LiberationSerif-Regular")
        val r = Random(11)
        val pieces = listOf("a", "i", "W", "m", ".", " ", "é", "\u200B", "\u0301", "😀", "-")
        repeat(3_000) {
            val text = random(r, pieces, 120)
            val size = 800 + r.nextInt(2000)
            val room = r.nextInt(-100, 30_000)
            assertEquals("size $size room $room: $text", oldWrap(text, f, size, room), DraftLayout.wrap(text, f, size, room))
        }
    }

    private fun inTime(name: String, work: () -> Unit) {
        val from = System.nanoTime()
        work()
        val ms = (System.nanoTime() - from) / 1_000_000
        assertTrue("$name took $ms ms", ms < BUDGET_MS)
    }

    /** [unit] over and over, to the cap. */
    private fun full(unit: String, head: String = "", tail: String = ""): String {
        val room = CAP - head.length - tail.length
        return head + unit.repeat(room / unit.length) + tail
    }

    private val hostile: Map<String, String> = mapOf(
        "open brackets" to full("["),
        "labels with no target" to full("[a]("),
        "stars that never close" to full(" *a"),
        "underscores that never close" to full(" _a"),
        "stars" to full("*"),
        "a heading of spaces" to full(" ", "# a", "#x"),
        "closing hashes" to full("#", "# a ", "x"),
        "a bullet of spaces" to full(" ", "- ", "x\u2028y"),
        "a rule of spaces" to full(" ", "---", "x"),
        "blank lines" to full("\n", "a", "b"),
        "one word" to full("W"),
        "letters with no width" to full("\u200B".repeat(999) + " "),
        "bold marks" to full("**a "),
    )

    @Test fun hostileTextIsReadInTime() {
        for ((name, md) in hostile) inTime(name) { DraftBlocks.parse(md) }
    }

    @Test fun hostileTextIsLaidOutInTime() {
        val t = template("letter-personal")
        for ((name, md) in hostile) inTime(name) { DraftLayout.layout(md, t) { font(it) } }
    }

    @Test fun hostileTextIsRevisedAndCleanedInTime() {
        for ((name, md) in hostile) inTime(name) { DraftRevise.passes(md, "shorter") }
        inTime("blank lines around a reply") { assertEquals("x", DraftPrompts.clean(full("\n", tail = "x"))) }
    }

    @Test fun aHostileHeadingIsDrawnInTime() {
        val md = full(" ", "# a", "#x")
        inTime("heading") { assertTrue(parseMarkdown(md).single() is MdBlock.Heading) }
    }

    private companion object {
        /** AssistantController.MAX_DRAFT_CHARS, the server's MAX_BODY_CHARS. */
        const val CAP = 200_000
        /** Generous for a loaded CI machine; the patterns took minutes. */
        const val BUDGET_MS = 5_000L
    }
}
