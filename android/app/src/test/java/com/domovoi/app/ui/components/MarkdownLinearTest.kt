package com.domovoi.app.ui.components

import com.domovoi.app.assistant.drafts.DraftAts
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.regex.Pattern
import kotlin.random.Random

/**
 * The linear readers against the patterns and rescans they replaced (the same
 * output on random input), and hostile replies in good time. (?U) makes `\s`
 * and `\d` here what they are on a phone, where patterns know all of Unicode.
 */
class MarkdownLinearTest {
    private fun random(r: Random, pieces: List<String>, most: Int): String =
        buildString { repeat(r.nextInt(most)) { append(pieces[r.nextInt(pieces.size)]) } }

    private fun same(pieces: List<String>, old: (String) -> Any?, new: (String) -> Any?, rounds: Int = 40_000) {
        val r = Random(7)
        repeat(rounds) {
            val s = random(r, pieces, 24)
            assertEquals("input: " + s.replace("\n", "\\n").replace("\t", "\\t"), old(s), new(s))
        }
    }

    @Test fun rulesAsThePatternHadThem() {
        val rule = Pattern.compile("(?U)^\\s*([-*_])(\\s*\\1){2,}\\s*$")
        same(listOf("-", "-", "*", "_", " ", "\t", "\u00a0", "a"), { rule.matcher(it).matches() }, ::isRule)
    }

    @Test fun tableSeparatorsAsThePatternHadThem() {
        val sep = Pattern.compile("(?U)^\\s*\\|?\\s*:?-+:?\\s*(\\|\\s*:?-+:?\\s*)*\\|?\\s*$")
        same(listOf("|", "|", "-", "-", ":", " ", "\t", "\u00a0", "a"),
            { sep.matcher(it).matches() }, ::isTableSeparator)
    }

    @Test fun listLinesAsThePatternsHadThem() {
        val bullet = Pattern.compile("(?U)^(\\s*)[-*+]\\s+(.*)$")
        val numbered = Pattern.compile("(?U)^(\\s*)(\\d{1,3})[.)]\\s+(.*)$")
        fun old(s: String): ListLine? {
            val b = bullet.matcher(s)
            if (b.matches()) return ListLine(b.group(1)!!, null, b.group(2)!!)
            val n = numbered.matcher(s)
            return if (n.matches()) ListLine(n.group(1)!!, n.group(2)!!, n.group(3)!!) else null
        }
        same(listOf("-", "*", "+", "1", "2", "\u0663", ".", ")", " ", " ", "\t", "a", "\u2028", "\r"), ::old, ::listLine)
    }

    /** The inline reader as it was: a closer searched for from every opener. */
    private fun oldInline(s: String, bold: Boolean = false, italic: Boolean = false): List<MdSpan> {
        val out = mutableListOf<MdSpan>()
        val plain = StringBuilder()
        fun flush() {
            if (plain.isNotEmpty()) { out += MdSpan(plain.toString(), bold, italic); plain.clear() }
        }
        var i = 0
        while (i < s.length) {
            val c = s[i]
            if (c == '\\' && i + 1 < s.length && s[i + 1] in "\\`*_[]()#>-+.!") {
                plain.append(s[i + 1]); i += 2; continue
            }
            if (c == '`') {
                val end = s.indexOf('`', i + 1)
                if (end > i + 1) {
                    flush(); out += MdSpan(s.substring(i + 1, end), bold, italic, code = true); i = end + 1; continue
                }
            }
            if ((c == '*' || c == '_') && s.startsWith("$c$c", i)) {
                val end = s.indexOf("$c$c", i + 2)
                if (end > i + 2 && !s[i + 2].isWhitespace()) {
                    flush(); out += oldInline(s.substring(i + 2, end), true, italic); i = end + 2; continue
                }
            }
            if (c == '*' || c == '_') {
                val opens = i + 1 < s.length && !s[i + 1].isWhitespace() &&
                    (c == '*' || i == 0 || !s[i - 1].isLetterOrDigit())
                val end = if (opens) oldClosing(s, i + 1, c) else -1
                if (end > i + 1) {
                    flush(); out += oldInline(s.substring(i + 1, end), bold, true); i = end + 1; continue
                }
            }
            if (c == '[') {
                val close = s.indexOf("](", i + 1)
                val end = if (close > i) s.indexOf(')', close + 2) else -1
                if (close > i && end > close + 2) {
                    val url = webLinkOrNull(s.substring(close + 2, end))
                    flush(); out += oldInline(s.substring(i + 1, close), bold, italic).map { it.copy(link = url) }
                    i = end + 1; continue
                }
            }
            plain.append(c); i++
        }
        flush()
        return out
    }

    private fun oldClosing(s: String, from: Int, c: Char): Int {
        var j = from
        while (j < s.length) {
            val k = s.indexOf(c, j)
            if (k < 0) return -1
            val doubled = k + 1 < s.length && s[k + 1] == c
            val wordEdge = c == '*' || k + 1 >= s.length || !s[k + 1].isLetterOrDigit()
            if (!doubled && !s[k - 1].isWhitespace() && wordEdge) return k
            j = if (doubled) k + 2 else k + 1
        }
        return -1
    }

    @Test fun emphasisAsItWas() {
        same(listOf("*", "*", "_", "a", "b", " ", ".", "`", "\\"), { oldInline(it) }, { parseInline(it) }, 100_000)
    }

    @Test fun linksAsTheyWere() {
        same(listOf("[", "]", "(", ")", "](", "a", " ", "*", "_", "`", "https://x.y"),
            { oldInline(it) }, { parseInline(it) })
    }

    @Test fun aTableTooBigToDrawStaysText() {
        fun row(cells: Int, cell: String = "x") = "|" + "$cell|".repeat(cells)
        fun parsed(header: String, sep: Int, rows: List<String>) =
            parseMarkdown((listOf(header, row(sep, "-")) + rows).joinToString("\n"))

        assertTrue(parsed(row(MAX_TABLE_COLUMNS), 2, listOf(row(2))).single() is MdBlock.Table)
        assertTrue(parsed(row(MAX_TABLE_COLUMNS + 1), 2, listOf(row(2))).single() is MdBlock.Paragraph)
        assertTrue(parsed(row(10), 10, List(MAX_TABLE_CELLS / 10 - 1) { row(10) }).single() is MdBlock.Table)
        assertTrue(parsed(row(10), 10, List(MAX_TABLE_CELLS / 10) { row(10) }).single() is MdBlock.Paragraph)
        assertTrue(parsed(row(2), 2, listOf(row(1, "y".repeat(MAX_CELL_CHARS + 1)))).single() is MdBlock.Paragraph)
    }

    private fun inTime(name: String, work: () -> Unit) {
        val from = System.nanoTime()
        work()
        val ms = (System.nanoTime() - from) / 1_000_000
        assertTrue("$name took $ms ms", ms < BUDGET_MS)
    }

    private fun full(unit: String, head: String = "", tail: String = ""): String {
        val room = CAP - head.length - tail.length
        return head + unit.repeat(room / unit.length) + tail
    }

    @Test fun hostileRepliesAreReadInTime() {
        val hostile = mapOf(
            "spaced dashes" to full("- "),
            "spaced dashes, then a word" to full("- ", tail = "x"),
            "a wide separator" to full("---|", "a|b\n|"),
            "a wide table" to "|" + "a|".repeat(20_000) + "\n|" + "-|".repeat(20_000) + "\n" + "|\n".repeat(20_000),
            "a bullet of spaces" to full(" ", "- ", "x\u2028y"),
            "a number of spaces" to full(" ", "1. ", "x\u2028y"),
            "stars" to full("*"),
            "stars, an even number" to "*".repeat(CAP),
            "underscores" to "_".repeat(CAP),
            "stars that never close" to full(" *a"),
            "underscores that never close" to full(" _a"),
            "bold marks" to full("**a "),
            "stars and spaces" to full("** "),
            "open brackets" to full("["),
            "open brackets, one label end" to full("[", tail = "]("),
            "labels with no end" to full("[a]("),
            "backticks" to full("`"),
            "nested marks" to "**_*[".repeat(CAP / 10) + "a" + "](x)*_**".repeat(CAP / 10),
        )
        for ((name, md) in hostile) inTime(name) {
            for (b in parseMarkdown(md)) {
                when (b) {
                    is MdBlock.Paragraph -> parseInline(b.text)
                    is MdBlock.Heading -> parseInline(b.text)
                    is MdBlock.ListItem -> parseInline(b.text)
                    is MdBlock.Quote -> parseInline(b.text)
                    is MdBlock.Table -> (b.header + b.rows.flatten()).forEach { parseInline(it) }
                    is MdBlock.Code, MdBlock.Rule -> Unit
                }
            }
            parseInline(md)
        }
    }

    @Test fun objectHeadersAreFoundAsBeforeAndInTime() {
        val obj = Regex("(\\d+) 0 obj\\s*")
        same(listOf("1", "2", " ", " 0 obj", "0", "\n", "x"),
            { s -> obj.findAll(s).map { it.range to it.groupValues[1] }.toList() },
            { s -> DraftAts.OBJ.findAll(s).map { it.range to it.groupValues[1] }.toList() })
        inTime("digits") { DraftAts.OBJ.findAll(full("1")).count() }
    }

    private companion object {
        const val CAP = 200_000
        const val BUDGET_MS = 1_000L
    }
}
