package com.domovoi.app.assistant.drafts

/**
 * A draft's markdown as the blocks a template draws, the twin of the
 * server's `domovoi/drafts/blocks.py`: `# Name` is the title, `## Section` a
 * heading, `- item` a bullet, a line bold as a whole a bold line, anything
 * else a body line. Lines next to each other stay separate lines (a letter's
 * address); a blank line ends a paragraph; inline marks are dropped.
 */
data class DraftBlock(val style: String, val lines: MutableList<String> = mutableListOf())

object DraftBlocks {
    private val WHOLE_BOLD = Regex("^(?:\\*\\*|__)(.+?)(?:\\*\\*|__)$")
    private val RULE = Regex("^\\s*(?:-{3,}|\\*{3,}|_{3,})\\s*$")
    private val FENCE = Regex("^\\s*```")
    private val BOLD = Regex("(\\*\\*|__)(.+?)\\1")
    private val CODE = Regex("`([^`]*)`")
    private val ESCAPE = Regex("\\\\([\\\\`*_{}\\[\\]()#+\\-.!])")
    private val SPACES = Regex("[ \\t\u00a0]+")

    /*
     * Links, italics, headings and bullets are read by hand: as patterns they
     * took quadratic or cubic time on a long line (a draft may be 200,000
     * characters). Each gives what its pattern gave (DraftLinearTest), as the
     * server's blocks.py does.
     */

    /** `[label](target)` replaced by its label: what
     *  `\[([^\]]*)\]\([^)]*\)` -> `$1` gives, in one pass. */
    internal fun stripLinks(text: String): String {
        val out = StringBuilder()
        var done = 0 // copied up to here
        var pos = 0 // the next "[" is looked for from here
        var close = -1 // the "]" and ")" last found (each the first after where it was looked for)
        var paren = -1
        while (true) {
            val start = text.indexOf('[', pos)
            if (start < 0) break
            if (close < start) {
                close = text.indexOf(']', start + 1)
                if (close < 0) break // none after any later "[" either
            }
            if (close + 1 < text.length && text[close + 1] == '(') {
                if (paren < close + 2) {
                    paren = text.indexOf(')', close + 2)
                    if (paren < 0) break
                }
                out.append(text, done, start).append(text, start + 1, close)
                done = paren + 1
                pos = done
            } else {
                pos = close + 1 // every later "[" before this "]" fails on it too
            }
        }
        return out.append(text, done, text.length).toString()
    }

    /** What can't touch the outside of an italic mark ("a_b" and "2*3" aren't italic). */
    private fun wordish(c: Char): Boolean =
        c in 'a'..'z' || c in 'A'..'Z' || c in '0'..'9' || c == '_' || c == '*'

    /** `*word*` and `_word_` replaced by what is inside: the places a mark can
     *  close are listed once, and each opening mark takes the next one. */
    internal fun stripItalics(text: String): String {
        val n = text.length
        val marks = charArrayOf('*', '_')
        val closers = Array(2) { m ->
            var found = IntArray(8)
            var size = 0
            var j = text.indexOf(marks[m], 1)
            while (j >= 0) {
                if (text[j - 1] != ' ' && text[j - 1] != '\t' && (j + 1 == n || !wordish(text[j + 1]))) {
                    if (size == found.size) found = found.copyOf(size * 2)
                    found[size++] = j
                }
                j = text.indexOf(marks[m], j + 1)
            }
            found.copyOf(size)
        }
        if (closers[0].isEmpty() && closers[1].isEmpty()) return text
        val at = IntArray(2)
        val out = StringBuilder()
        var done = 0
        var i = 0
        var newline = -1 // the first line break at or after the opening mark
        while (i < n - 2) {
            val mark = text[i]
            if ((mark != '*' && mark != '_') || (i > 0 && wordish(text[i - 1])) ||
                text[i + 1] == ' ' || text[i + 1] == '\t'
            ) {
                i++
                continue
            }
            val m = if (mark == '*') 0 else 1
            val found = closers[m]
            var k = at[m]
            while (k < found.size && found[k] < i + 2) k++ // something must be inside
            at[m] = k
            if (newline <= i) {
                newline = text.indexOf('\n', i + 1)
                if (newline < 0) newline = n
            }
            if (k == found.size || found[k] > newline) {
                i++
                continue
            }
            out.append(text, done, i).append(text, i + 1, found[k])
            done = found[k] + 1
            i = done
        }
        return out.append(text, done, n).toString()
    }

    /** [line] as a markdown heading, its level and text, or null: what
     *  `^(#{1,6})\s+(.*?)\s*#*\s*$` gives, in one pass. */
    internal fun splitHeading(line: String): Pair<Int, String>? {
        var level = 0
        while (level < 7 && level < line.length && line[level] == '#') level++
        if (level !in 1..6 || level >= line.length || !DraftSpace.isSpace(line[level])) return null
        var from = level
        while (from < line.length && DraftSpace.isSpace(line[from])) from++
        var to = line.length
        while (to > from && DraftSpace.isSpace(line[to - 1])) to--
        while (to > from && line[to - 1] == '#') to-- // the closing "##" goes
        while (to > from && DraftSpace.isSpace(line[to - 1])) to--
        return level to line.substring(from, to)
    }

    /** The text of a bullet line, or null: what
     *  `^\s*(?:[-*+]|\u2022)\s+(.*)$` gives, in one pass. */
    internal fun bulletText(line: String): String? {
        var i = 0
        while (i < line.length && DraftSpace.isSpace(line[i])) i++
        if (i >= line.length || line[i] !in "-*+\u2022") return null
        i++
        if (i >= line.length || !DraftSpace.isSpace(line[i])) return null
        while (i < line.length && DraftSpace.isSpace(line[i])) i++
        return line.substring(i)
    }

    /** [text] without markdown's inline marks, its spaces collapsed. */
    fun inline(text: String): String {
        var s = stripLinks(text)
        s = CODE.replace(s, "$1")
        repeat(2) { s = BOLD.replace(s, "$2") }
        s = stripItalics(s)
        s = ESCAPE.replace(s) { it.groupValues[1] }
        return pyStrip(SPACES.replace(s, " "))
    }

    private fun xmlOk(c: Int): Boolean = c == 0x9 || c == 0xA || c == 0xD || c in 0x20..0xD7FF ||
        c in 0xE000..0xFFFD || c in 0x10000..0x10FFFF

    /** [text] without the characters XML 1.0 can't hold (control characters,
     *  U+FFFE/U+FFFF, lone surrogates): the server's `xml_safe`, one rule,
     *  applied on every edit and again when a file is made. */
    fun xmlSafe(text: String): String {
        val out = StringBuilder(text.length)
        var i = 0
        while (i < text.length) {
            val ch = text[i]
            if (Character.isHighSurrogate(ch) && i + 1 < text.length && Character.isLowSurrogate(text[i + 1])) {
                out.append(ch).append(text[i + 1])
                i += 2
                continue
            }
            if (!Character.isSurrogate(ch) && xmlOk(ch.code)) out.append(ch)
            i++
        }
        return out.toString()
    }

    fun parse(markdown: String): List<DraftBlock> {
        val out = mutableListOf<DraftBlock>()
        var para: DraftBlock? = null
        for (raw in xmlSafe(markdown).replace("\r\n", "\n").replace("\r", "\n").split("\n")) {
            val line = raw.trimEnd()
            if (FENCE.containsMatchIn(line) && FENCE.find(line)!!.range.first == 0 || RULE.matches(line)) {
                para = null
                continue
            }
            if (line.isBlank()) {
                para = null
                continue
            }
            val heading = splitHeading(pyStrip(line))
            if (heading != null) {
                val text = inline(heading.second)
                if (text.isNotEmpty()) out += DraftBlock(if (heading.first == 1) "title" else "heading", mutableListOf(text))
                para = null
                continue
            }
            val bullet = bulletText(line)
            if (bullet != null) {
                val text = inline(bullet)
                if (text.isNotEmpty()) out += DraftBlock("bullet", mutableListOf(text))
                para = null
                continue
            }
            val wb = WHOLE_BOLD.matchEntire(pyStrip(line))
            if (wb != null && !wb.groupValues[1].contains("**") && !wb.groupValues[1].contains("__")) {
                val text = inline(wb.groupValues[1])
                if (text.isNotEmpty()) out += DraftBlock("strong", mutableListOf(text))
                para = null
                continue
            }
            val text = inline(line)
            if (text.isEmpty()) continue
            val p = para ?: DraftBlock("body").also { out += it; para = it }
            p.lines += text
        }
        return out
    }

    /** The words a reader of the file sees, a line per line (no bullets). */
    fun plainText(blocks: List<DraftBlock>): String = blocks.flatMap { it.lines }.joinToString("\n")

    fun wordCount(markdown: String): Int = parse(markdown).sumOf { b -> b.lines.sumOf { pySplit(it).size } }

    /** Python's `str.strip()` (whitespace either end). */
    internal fun pyStrip(s: String): String = s.trim { it.isWhitespace() }

    /** Python's `str.split()` (runs of whitespace, no empty pieces). */
    internal fun pySplit(s: String): List<String> = s.split(DraftSpace.RUNS).filter { it.isNotEmpty() }
}
