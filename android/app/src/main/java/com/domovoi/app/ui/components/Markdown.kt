package com.domovoi.app.ui.components

import androidx.compose.foundation.background
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.draw.clip
import androidx.compose.foundation.border
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.LinkAnnotation
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextLinkStyles
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.withLink
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import com.domovoi.app.assistant.drafts.DraftBlocks
import com.domovoi.app.assistant.drafts.DraftSpace
import com.domovoi.app.ui.theme.Domovoi
import com.domovoi.app.ui.theme.MonoFamily
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/*
 * A small Markdown renderer for assistant replies — the subset a chat model
 * actually writes: headings, paragraphs, bullet and numbered lists, block
 * quotes, fenced code, rules, tables, and inline bold / italic / code /
 * links. No HTML and no images (yet). Parsing is pure Kotlin (unit-tested on the
 * JVM); [MarkdownText] only draws the result.
 *
 * It is rendered on every streamed delta, so it must tolerate half-written
 * input: an unclosed `**` or backtick stays literal until its closer
 * arrives, and an unclosed code fence runs to the end of the text.
 */

internal sealed interface MdBlock {
    data class Heading(val level: Int, val text: String) : MdBlock
    data class Paragraph(val text: String) : MdBlock
    /** [marker] is "•" for a bullet, or "3." for a numbered item as written. */
    data class ListItem(val marker: String, val text: String, val depth: Int) : MdBlock
    data class Quote(val text: String) : MdBlock
    data class Code(val text: String) : MdBlock
    data object Rule : MdBlock
    /** A GitHub-style table; every row is padded or cut to the header's width. */
    data class Table(val header: List<String>, val align: List<MdAlign>, val rows: List<List<String>>) : MdBlock
}

internal enum class MdAlign { Start, Center, End }

private val FENCE = Regex("""^\s*(```|~~~)""")

/*
 * Rules, table separators, list lines and emphasis are read by hand: as
 * patterns and rescans they took quadratic time on a long line, or ran out of
 * stack. Each gives what it gave before (MarkdownLinearTest).
 */

/** The longest table drawn as one; a bigger one stays text. Every row is
 *  padded to the header's width and every cell is drawn, one line each. */
internal const val MAX_TABLE_COLUMNS = 50
internal const val MAX_TABLE_CELLS = 5_000
internal const val MAX_CELL_CHARS = 2_000

/** Emphasis and links nested deeper than this stay as written (a long run
 *  of `*` nested once for every two of them). */
private const val MAX_INLINE_DEPTH = 8

private fun skipSpace(s: String, from: Int): Int {
    var i = from
    while (i < s.length && DraftSpace.isSpace(s[i])) i++
    return i
}

/** Three or more of one of `-`, `*`, `_`, with nothing but spaces between. */
internal fun isRule(line: String): Boolean {
    var i = skipSpace(line, 0)
    if (i == line.length) return false
    val mark = line[i]
    if (mark != '-' && mark != '*' && mark != '_') return false
    var count = 0
    while (i < line.length) {
        if (line[i] == mark) count++ else if (!DraftSpace.isSpace(line[i])) return false
        i++
    }
    return count >= 3
}

/** `|---|:--:|`: cells of dashes, colons at either end, outer pipes optional. */
internal fun isTableSeparator(line: String): Boolean {
    var i = skipSpace(line, 0)
    if (i < line.length && line[i] == '|') i = skipSpace(line, i + 1)
    fun cell(): Boolean {
        if (i < line.length && line[i] == ':') i++
        val dashes = i
        while (i < line.length && line[i] == '-') i++
        if (i == dashes) return false
        if (i < line.length && line[i] == ':') i++
        i = skipSpace(line, i)
        return true
    }
    if (!cell()) return false
    while (i < line.length && line[i] == '|') {
        i = skipSpace(line, i + 1)
        if (i == line.length) return true
        if (!cell()) return false
    }
    return i == line.length
}

/** A list line: [number] is null for a bullet. */
internal data class ListLine(val indent: String, val number: String?, val text: String)

/** [line] as `- item` or `3. item`, or null. */
internal fun listLine(line: String): ListLine? {
    val start = skipSpace(line, 0)
    var i = start
    if (i == line.length) return null
    var number: String? = null
    if (line[i] == '-' || line[i] == '*' || line[i] == '+') {
        i++
    } else {
        while (i < line.length && i - start < 3 && line[i].isDigit()) i++
        if (i == start || i == line.length || (line[i] != '.' && line[i] != ')')) return null
        number = line.substring(start, i)
        i++
    }
    if (i == line.length || !DraftSpace.isSpace(line[i])) return null
    i = skipSpace(line, i)
    for (k in i until line.length) if (line[k] in "\r\u0085\u2028\u2029") return null
    return ListLine(line.substring(0, start), number, line.substring(i))
}

/** The cells of one table row: outer pipes dropped, `\|` kept as a pipe. */
internal fun tableCells(line: String): List<String> {
    var t = line.trim()
    if (t.startsWith("|")) t = t.substring(1)
    if (t.endsWith("|") && !t.endsWith("\\|")) t = t.dropLast(1)
    return t.replace("\\|", "\u0000").split('|').map { it.replace('\u0000', '|').trim() }
}

/** A header row followed by a `|---|:--:|` separator row. A lone `---` is a rule, not a table. */
private fun isTableStart(lines: List<String>, i: Int): Boolean =
    i + 1 < lines.size && lines[i].contains('|') &&
        lines[i + 1].contains('|') && isTableSeparator(lines[i + 1])

/** The table of lines [from] (the header) until [to], or null when it is too
 *  big to draw. */
private fun readTable(lines: List<String>, from: Int, to: Int): MdBlock.Table? {
    val header = tableCells(lines[from])
    val width = header.size
    // The separator line isn't a row.
    if (width > MAX_TABLE_COLUMNS || width.toLong() * (to - from - 1) > MAX_TABLE_CELLS) return null
    val align = tableCells(lines[from + 1]).map {
        when {
            it.startsWith(":") && it.endsWith(":") -> MdAlign.Center
            it.endsWith(":") -> MdAlign.End
            else -> MdAlign.Start
        }
    }
    val rows = (from + 2 until to).map { r ->
        val cells = tableCells(lines[r])
        List(width) { cells.getOrElse(it) { "" } }
    }
    if (header.any { it.length > MAX_CELL_CHARS } || rows.any { row -> row.any { it.length > MAX_CELL_CHARS } }) return null
    return MdBlock.Table(header, List(width) { align.getOrElse(it) { MdAlign.Start } }, rows)
}

internal fun parseMarkdown(src: String): List<MdBlock> {
    val out = mutableListOf<MdBlock>()
    val para = mutableListOf<String>()
    fun flush() {
        if (para.isNotEmpty()) out += MdBlock.Paragraph(para.joinToString("\n"))
        para.clear()
    }
    val lines = src.replace("\r\n", "\n").split('\n')
    var i = 0
    while (i < lines.size) {
        val line = lines[i]
        val fence = FENCE.find(line)
        // Not a pattern: that one was cubic in a long run of spaces.
        val heading = DraftBlocks.splitHeading(line)
        val item = listLine(line)
        when {
            fence != null -> {
                flush()
                val closer = fence.groupValues[1]
                val body = mutableListOf<String>()
                i++
                while (i < lines.size && !lines[i].trimStart().startsWith(closer)) body += lines[i++]
                out += MdBlock.Code(body.joinToString("\n"))
            }
            line.isBlank() -> flush()
            isTableStart(lines, i) -> {
                flush()
                var end = i + 2
                while (end < lines.size && lines[end].isNotBlank() && lines[end].contains('|')) end++
                out += readTable(lines, i, end)
                    ?: MdBlock.Paragraph(lines.subList(i, end).joinToString("\n") { it.trim() })
                i = end
                continue
            }
            isRule(line) -> { flush(); out += MdBlock.Rule }
            heading != null -> {
                flush()
                out += MdBlock.Heading(heading.first, heading.second)
            }
            item != null -> {
                flush()
                val marker = item.number?.let { "$it." } ?: "•"
                out += MdBlock.ListItem(marker, item.text, depthOf(item.indent))
            }
            line.trimStart().startsWith(">") -> {
                flush()
                val quote = mutableListOf<String>()
                while (i < lines.size && lines[i].trimStart().startsWith(">")) {
                    quote += lines[i].trimStart().removePrefix(">").removePrefix(" ")
                    i++
                }
                out += MdBlock.Quote(quote.joinToString("\n"))
                continue
            }
            else -> para += line.trim()
        }
        i++
    }
    flush()
    return out
}

private fun depthOf(indent: String): Int =
    (indent.replace("\t", "    ").length / 2).coerceAtMost(3)

/** One run of inline text. [link] is set only for http(s) targets. */
internal data class MdSpan(
    val text: String,
    val bold: Boolean = false,
    val italic: Boolean = false,
    val code: Boolean = false,
    val link: String? = null,
)

internal fun parseInline(s: String, bold: Boolean = false, italic: Boolean = false): List<MdSpan> =
    parseInline(s, bold, italic, 0)

private fun parseInline(s: String, bold: Boolean, italic: Boolean, depth: Int): List<MdSpan> {
    if (depth > MAX_INLINE_DEPTH) return listOf(MdSpan(s, bold, italic))
    // Where things close is looked for once, not again from every opener.
    val stars = Closers(s, '*')
    val unders = Closers(s, '_')
    val labelEnds = NextOf(s, "](")
    val parens = NextOf(s, ")")
    val out = mutableListOf<MdSpan>()
    val plain = StringBuilder()
    fun emit(span: MdSpan) {
        if (plain.isNotEmpty()) { out += MdSpan(plain.toString(), bold, italic); plain.clear() }
        out += span
    }
    var i = 0
    while (i < s.length) {
        val c = s[i]
        // \* \_ \` \[ — the escaped character, literally.
        if (c == '\\' && i + 1 < s.length && s[i + 1] in "\\`*_[]()#>-+.!") {
            plain.append(s[i + 1]); i += 2; continue
        }
        if (c == '`') {
            val end = s.indexOf('`', i + 1)
            if (end > i + 1) {
                emit(MdSpan(s.substring(i + 1, end), bold, italic, code = true)); i = end + 1; continue
            }
        }
        if ((c == '*' || c == '_') && s.startsWith("$c$c", i)) {
            val end = s.indexOf("$c$c", i + 2)
            if (end > i + 2 && !s[i + 2].isWhitespace()) {
                if (plain.isNotEmpty()) { out += MdSpan(plain.toString(), bold, italic); plain.clear() }
                out += parseInline(s.substring(i + 2, end), true, italic, depth + 1)
                i = end + 2; continue
            }
        }
        if (c == '*' || c == '_') {
            // `_` only at a word edge, so snake_case stays snake_case.
            val opens = i + 1 < s.length && !s[i + 1].isWhitespace() &&
                (c == '*' || i == 0 || !s[i - 1].isLetterOrDigit())
            val end = if (opens) (if (c == '*') stars else unders).from(i + 1) else -1
            if (end > i + 1) {
                if (plain.isNotEmpty()) { out += MdSpan(plain.toString(), bold, italic); plain.clear() }
                out += parseInline(s.substring(i + 1, end), bold, true, depth + 1)
                i = end + 1; continue
            }
        }
        if (c == '[') {
            val close = labelEnds.from(i + 1)
            val end = if (close > i) parens.from(close + 2) else -1
            if (close > i && end > close + 2) {
                val label = s.substring(i + 1, close)
                val url = webLinkOrNull(s.substring(close + 2, end))
                if (plain.isNotEmpty()) { out += MdSpan(plain.toString(), bold, italic); plain.clear() }
                out += parseInline(label, bold, italic, depth + 1).map { it.copy(link = url) }
                i = end + 1; continue
            }
        }
        plain.append(c); i++
    }
    if (plain.isNotEmpty()) out += MdSpan(plain.toString(), bold, italic)
    return out
}

/** [what]'s first place at or after a position that only moves forward. */
private class NextOf(private val s: String, private val what: String) {
    private var at = -2

    fun from(i: Int): Int {
        if (at == -2 || (at >= 0 && at < i)) at = s.indexOf(what, i)
        return at
    }
}

/**
 * Where a single `*` or `_` opened before [from] closes. Marks pair off two at
 * a time from where the search starts, so only the last of a run of odd length
 * can close. The places are listed once; [from] only moves forward.
 */
private class Closers(private val s: String, private val c: Char) {
    private val found: IntArray by lazy {
        val at = ArrayList<Int>()
        var i = s.indexOf(c)
        while (i >= 0) {
            var end = i + 1
            while (end < s.length && s[end] == c) end++
            if ((end - i) % 2 == 1 && closes(end - 1)) at += end - 1
            i = s.indexOf(c, end)
        }
        at.toIntArray()
    }
    private var next = 0
    private var runEnd = 0

    private fun closes(k: Int): Boolean = k > 0 && !s[k - 1].isWhitespace() &&
        (c == '*' || k + 1 >= s.length || !s[k + 1].isLetterOrDigit())

    fun from(from: Int): Int {
        var start = from
        if (s[from] == c) { // inside a run: it pairs off from here
            if (runEnd <= from) {
                runEnd = from
                while (runEnd < s.length && s[runEnd] == c) runEnd++
            }
            if ((runEnd - from) % 2 == 1 && closes(runEnd - 1)) return runEnd - 1
            start = runEnd
        }
        while (next < found.size && found[next] < start) next++
        return if (next < found.size) found[next] else -1
    }
}

/** Assistant text as formatted Markdown. Links open in the browser (http/https only). */
@Composable
fun MarkdownText(text: String, modifier: Modifier = Modifier, trailing: String = "") {
    val blocks = remember(text) { parseMarkdown(text) }
    MarkdownBlocks(blocks, modifier, trailing)
}

/** A text longer than this is read off the main thread. */
private const val READ_ON_MAIN_CHARS = 20_000

/** A whole document's (a draft's) blocks: a long one is read off the main
 *  thread, and is null until then. */
@Composable
internal fun documentBlocks(text: String): List<MdBlock>? {
    if (text.length <= READ_ON_MAIN_CHARS) return remember(text) { parseMarkdown(text) }
    val read by produceState<Pair<String, List<MdBlock>>?>(null, text) {
        value = text to withContext(Dispatchers.Default) { parseMarkdown(text) }
    }
    // Never the version before's text under this one's name.
    return read?.takeIf { it.first == text }?.second
}

/** [MarkdownText]'s blocks as items of a lazy list, so only those on screen
 *  are laid out: a long document has tens of thousands. */
internal fun LazyListScope.markdownItems(blocks: List<MdBlock>) {
    itemsIndexed(blocks) { idx, b ->
        MarkdownBlock(b, idx, "", rememberInline(), Modifier.padding(top = if (idx > 0) BLOCK_GAP else 0.dp))
    }
}

private val BLOCK_GAP = 6.dp

@Composable
private fun MarkdownBlocks(blocks: List<MdBlock>, modifier: Modifier, trailing: String) {
    val inline = rememberInline()
    Column(modifier, verticalArrangement = Arrangement.spacedBy(BLOCK_GAP)) {
        blocks.forEachIndexed { idx, b ->
            MarkdownBlock(b, idx, if (idx == blocks.lastIndex) trailing else "", inline)
        }
        if (blocks.isEmpty() && trailing.isNotEmpty()) {
            Text(trailing, style = MaterialTheme.typography.bodyMedium, color = Domovoi.colors.fg)
        }
    }
}

/** A run of inline Markdown, styled, its links ready to open. */
@Composable
private fun rememberInline(): (String) -> AnnotatedString {
    val context = LocalContext.current
    val colors = Domovoi.colors
    val codeBg = colors.sunken
    return { src ->
        buildAnnotatedString {
            parseInline(src).forEach { span ->
                val style = SpanStyle(
                    fontWeight = if (span.bold) FontWeight.SemiBold else null,
                    fontStyle = if (span.italic) FontStyle.Italic else null,
                    fontFamily = if (span.code) MonoFamily else null,
                    background = if (span.code) codeBg else Color.Unspecified,
                )
                val link = span.link
                if (link != null) {
                    withLink(
                        LinkAnnotation.Clickable(
                            tag = link,
                            styles = TextLinkStyles(SpanStyle(color = colors.brand, textDecoration = TextDecoration.Underline)),
                        ) { openWebLink(context, link) },
                    ) { withStyle(style) { append(span.text) } }
                } else {
                    withStyle(style) { append(span.text) }
                }
            }
        }
    }
}

/** One block, the [idx]th; [tail] follows its text. */
@Composable
private fun MarkdownBlock(
    b: MdBlock,
    idx: Int,
    tail: String,
    inline: (String) -> AnnotatedString,
    modifier: Modifier = Modifier,
) {
    val colors = Domovoi.colors
    val codeBg = colors.sunken
    val body = MaterialTheme.typography.bodyMedium
    Box(modifier) {
        when (b) {
            is MdBlock.Heading -> Text(
                inline(b.text + tail),
                style = when (b.level) {
                    1 -> MaterialTheme.typography.titleLarge
                    2 -> MaterialTheme.typography.titleMedium
                    else -> MaterialTheme.typography.titleSmall
                },
                fontWeight = FontWeight.SemiBold,
                color = colors.fg,
                modifier = Modifier.padding(top = if (idx > 0) 4.dp else 0.dp),
            )
            is MdBlock.Paragraph -> Text(inline(b.text + tail), style = body, color = colors.fg)
            is MdBlock.ListItem -> Row(Modifier.padding(start = (b.depth * 16).dp)) {
                Text(
                    b.marker, style = body, color = colors.fgMuted,
                    modifier = Modifier.widthIn(min = 20.dp).padding(end = 6.dp),
                )
                Text(inline(b.text + tail), style = body, color = colors.fg)
            }
            is MdBlock.Quote -> Row(Modifier.height(IntrinsicSize.Min)) {
                Box(Modifier.width(3.dp).fillMaxHeight().background(colors.border, RoundedCornerShape(2.dp)))
                Text(
                    inline(b.text + tail), style = body, color = colors.fgMuted,
                    modifier = Modifier.padding(start = 10.dp),
                )
            }
            is MdBlock.Code -> Box(
                Modifier.fillMaxWidth()
                    .background(codeBg, RoundedCornerShape(8.dp))
                    .horizontalScroll(rememberScrollState())
                    .padding(horizontal = 12.dp, vertical = 10.dp),
            ) {
                Text(
                    b.text + tail,
                    style = MaterialTheme.typography.bodySmall.copy(fontFamily = MonoFamily),
                    color = colors.fg,
                    softWrap = false,
                )
            }
            MdBlock.Rule -> Box(Modifier.fillMaxWidth().height(1.dp).background(colors.border))
            is MdBlock.Table -> MarkdownTable(b, inline, tail)
        }
    }
}

/**
 * Laid out column by column so each column is as wide as its widest cell.
 * Cells do not wrap — every cell is one line tall, which keeps the rows
 * level across columns — and a table wider than the bubble scrolls sideways.
 */
@Composable
private fun MarkdownTable(t: MdBlock.Table, inline: (String) -> AnnotatedString, trailing: String) {
    val colors = Domovoi.colors
    val body = MaterialTheme.typography.bodySmall
    val shape = RoundedCornerShape(6.dp)
    Box(
        Modifier.border(1.dp, colors.border, shape).clip(shape)
            .horizontalScroll(rememberScrollState()),
    ) {
        Row(Modifier.height(IntrinsicSize.Min)) {
            t.header.forEachIndexed { c, head ->
                if (c > 0) Box(Modifier.width(1.dp).fillMaxHeight().background(colors.border))
                Column(Modifier.width(IntrinsicSize.Max)) {
                    val cells = listOf(head) + t.rows.map { it[c] }
                    cells.forEachIndexed { r, cell ->
                        if (r > 0) Box(Modifier.fillMaxWidth().height(1.dp).background(colors.border))
                        val last = r == cells.lastIndex && c == t.header.lastIndex
                        Text(
                            inline(cell + if (last) trailing else ""),
                            style = body,
                            fontWeight = if (r == 0) FontWeight.SemiBold else null,
                            color = colors.fg,
                            softWrap = false,
                            maxLines = 1,
                            textAlign = when (t.align[c]) {
                                MdAlign.Start -> TextAlign.Start
                                MdAlign.Center -> TextAlign.Center
                                MdAlign.End -> TextAlign.End
                            },
                            modifier = Modifier.fillMaxWidth()
                                .background(if (r == 0) colors.sunken else Color.Transparent)
                                .padding(horizontal = 8.dp, vertical = 5.dp),
                        )
                    }
                }
            }
        }
    }
}
