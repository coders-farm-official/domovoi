package com.domovoi.app.assistant.drafts

import java.text.Normalizer

/** One laid-out line (hundredths of a point; [y] is the baseline from the
 *  page's top). */
data class DraftLine(
    val style: String,
    val font: String,
    val size: Int,
    val x: Int,
    val y: Int,
    val text: String,
    val marker: String = "",
    val markerX: Int = 0,
)

data class DraftLaidOut(val width: Int, val height: Int, val pages: List<List<DraftLine>>) {
    /** The text as drawn: page by page, a line per line. */
    fun text(): String = pages.joinToString("\u000c") { p ->
        p.joinToString("\n") { (if (it.marker.isNotEmpty()) it.marker + " " else "") + it.text }
    }
}

/**
 * Pages and lines for a draft in a template, the twin of the server's
 * `domovoi/drafts/layout.py` (held to it by shared_cases.json): NFKC first
 * (the fonts have no ff/ffi/ffl ligature glyphs), our own greedy line
 * breaking in integer arithmetic with the font's own advance widths, an
 * explicit space kept at every wrap (so a text extractor reads "if I", never
 * "ifI"), and the same pagination. Both PDF renderers draw exactly these
 * lines, which is what makes a template's PDF text identical from the server
 * and the phone.
 */
object DraftLayout {
    const val SCALE = 100
    private val KEEP_WITH_NEXT = setOf("title", "heading", "strong")

    /** Points as hundredths of a point (Python's round() on values with at
     *  most two decimals). */
    fun cpt(points: Double): Int = Math.round(points * SCALE).toInt()

    /** NFKC, one space for any run of spaces and tabs, "?" for a character
     *  [font] can't draw. */
    fun prepare(text: String, font: DraftFont): String {
        val s = Normalizer.normalize(text, Normalizer.Form.NFKC)
        val out = StringBuilder()
        var space = false
        var i = 0
        while (i < s.length) {
            val cp = s.codePointAt(i)
            i += Character.charCount(cp)
            if (cp == ' '.code || cp == '\t'.code || cp == '\n'.code || cp == '\r'.code) {
                space = true
                continue
            }
            if (space && out.isNotEmpty()) out.append(' ')
            space = false
            if (font.has(cp)) out.appendCodePoint(cp) else out.append('?')
        }
        return out.toString()
    }

    fun fits(text: String, font: DraftFont, size: Int, room: Int): Boolean =
        fitsUnits(font.widthUnits(text), font, size, room)

    private fun fitsUnits(units: Long, font: DraftFont, size: Int, room: Int): Boolean =
        units * size <= room.toLong() * font.unitsPerEm

    /** A word wider than the line, cut between letters (no space): each
     *  piece as long as fits, at least one letter. The widths are summed once
     *  (measuring every shorter prefix again was cubic). The last piece is
     *  what starts the next line. */
    private fun cutWord(word: String, font: DraftFont, size: Int, room: Int): List<String> {
        val cps = word.codePoints().toArray()
        val upTo = LongArray(cps.size + 1)
        for (i in cps.indices) upTo[i + 1] = upTo[i] + font.advance(cps[i])
        val widest = Math.floorDiv(room.toLong() * font.unitsPerEm, maxOf(size, 1).toLong())
        val pieces = mutableListOf<String>()
        var start = 0
        while (cps.size - start > 1 && upTo[cps.size] - upTo[start] > widest) {
            // The first end in [start, size) past the line, less one.
            var lo = start
            var hi = cps.size
            while (lo < hi) {
                val mid = (lo + hi) ushr 1
                if (upTo[mid] > upTo[start] + widest) hi = mid else lo = mid + 1
            }
            val cut = maxOf(start + 1, lo - 1)
            pieces += String(cps, start, cut - start)
            start = cut
        }
        pieces += String(cps, start, cps.size - start)
        return pieces
    }

    /** [text] (prepared) broken into lines that fit [room]; every line but
     *  the last that was broken at a space ends with that space. */
    fun wrap(text: String, font: DraftFont, size: Int, room: Int): List<String> {
        val words = text.split(" ").filter { it.isNotEmpty() }
        if (words.isEmpty()) return emptyList()
        val lines = mutableListOf<String>()
        val space = font.advance(' '.code).toLong()
        // The line being filled and its width, kept rather than measured
        // again for every word (letters with no width make long lines).
        val cur = StringBuilder()
        var width = 0L
        for (w in words) {
            val wide = font.widthUnits(w)
            val cand = if (cur.isEmpty()) wide else width + space + wide
            if (fitsUnits(cand, font, size, room)) {
                if (cur.isNotEmpty()) cur.append(' ')
                cur.append(w)
                width = cand
                continue
            }
            if (cur.isNotEmpty()) lines += "$cur "
            cur.setLength(0)
            var rest = w
            width = wide
            if (!fitsUnits(wide, font, size, room)) {
                val pieces = cutWord(w, font, size, room)
                lines += pieces.subList(0, pieces.size - 1)
                rest = pieces.last()
                width = font.widthUnits(rest)
            }
            cur.append(rest)
        }
        lines += cur.toString()
        return lines
    }

    fun layout(markdown: String, template: DraftTemplate, fonts: (String) -> DraftFont): DraftLaidOut {
        val width = cpt(template.width)
        val height = cpt(template.height)
        val margin = cpt(template.margin)
        val bottom = height - margin
        val content = width - 2 * margin
        val parsed = DraftBlocks.parse(markdown)
        val pages = mutableListOf(mutableListOf<DraftLine>())
        var cursor = margin
        for ((i, block) in parsed.withIndex()) {
            val st = template.styles.getValue(block.style)
            val font = fonts(template.fontFile(st.font))
            val size = cpt(st.size)
            val leading = cpt(st.leading)
            val indent = if (block.style == "bullet") cpt(st.indent) else 0
            val room = content - indent
            val wrapped = block.lines.map { wrap(prepare(it, font), font, size, room) }
            val count = wrapped.sumOf { it.size }
            if (count == 0) continue
            var before = if (cursor > margin) cpt(st.before) else 0
            var need = before + leading * count
            if (block.style in KEEP_WITH_NEXT && i + 1 < parsed.size) {
                val nxt = template.styles.getValue(parsed[i + 1].style)
                need += cpt(st.after) + cpt(nxt.before) + cpt(nxt.leading)
            }
            if (cursor + need > bottom && cursor > margin) {
                pages += mutableListOf<DraftLine>()
                cursor = margin
                before = 0
            }
            cursor += before
            var first = true
            for (src in wrapped) {
                for (text in src) {
                    if (cursor + leading > bottom && cursor > margin) {
                        pages += mutableListOf<DraftLine>()
                        cursor = margin
                    }
                    val marker = if (block.style == "bullet" && first) st.marker else ""
                    pages.last() += DraftLine(
                        style = block.style, font = font.stem, size = size, x = margin + indent,
                        y = cursor + size, text = text, marker = marker, markerX = if (marker.isNotEmpty()) margin else 0,
                    )
                    cursor += leading
                    first = false
                }
            }
            cursor += cpt(st.after)
        }
        if (pages.size > 1 && pages.last().isEmpty()) pages.removeAt(pages.lastIndex)
        return DraftLaidOut(width, height, pages)
    }
}
