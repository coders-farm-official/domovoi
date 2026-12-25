package com.domovoi.app.ui.screens.chat

/* The changes view's runs, as ("+" | "-" | "=", text): no Compose here. */

/** A removed run long enough to stand as its own block: a line break in
 *  it, or [GAP_WORDS] words or more (the web's chat_drafts.jsx). */
internal const val GAP_WORDS = 8

internal fun longRun(t: String): Boolean =
    '\n' in t || t.trim().split(Regex("\\s+")).count { it.isNotEmpty() } >= GAP_WORDS

/** A paragraph gap after run [i]: a long removed run with an added run
 *  straight after it (the server's over-budget diff puts everything between
 *  the shared start and end there, old then new), unless the line already
 *  breaks at the join. Inline, the old last word ran into the new first one. */
internal fun gapAfter(ops: List<Pair<String, String>>, i: Int): Boolean {
    val (op, t) = ops[i]
    val next = ops.getOrNull(i + 1) ?: return false
    return op == "-" && next.first == "+" && longRun(t) && !t.endsWith('\n') && !next.second.startsWith('\n')
}

/** What a screen reader says for the changes: every run, the removed and
 *  added ones named as such (strike-through and the wash are not read out),
 *  and no gap ([gapAfter] is for the eye only). */
internal fun changesSpoken(ops: List<Pair<String, String>>): String = ops.mapNotNull { (op, t) ->
    val s = t.trim().takeIf { it.isNotEmpty() } ?: return@mapNotNull null
    val end = if (s.last() in ".!?,;:") "" else "."
    when (op) {
        "+" -> "added: $s$end"
        "-" -> "removed: $s$end"
        else -> s
    }
}.joinToString(" ")

/**
 * [ops] a line at a time (each with the blank lines after it), so the changes
 * view lays out only the lines on screen. The paragraph gaps ([gapAfter]) are
 * in them as unmarked runs; each piece's text, joined with "\n", is the whole.
 */
internal fun changeLines(ops: List<Pair<String, String>>): List<List<Pair<String, String>>> {
    val out = mutableListOf<List<Pair<String, String>>>()
    var line = mutableListOf<Pair<String, String>>()
    var last = ' '
    fun add(op: String, t: String) {
        var from = 0
        for (i in t.indices) {
            if (last == '\n' && t[i] != '\n') {
                if (i > from) line.add(op to t.substring(from, i))
                // The break between two pieces stands for the last newline.
                val (o, end) = line.removeAt(line.lastIndex)
                if (end.length > 1) line.add(o to end.dropLast(1))
                out.add(line)
                line = mutableListOf()
                from = i
            }
            last = t[i]
        }
        if (t.length > from) line.add(op to t.substring(from))
    }
    ops.forEachIndexed { i, (op, t) ->
        add(op, t)
        if (gapAfter(ops, i)) add("=", "\n\n")
    }
    if (line.isNotEmpty()) out.add(line)
    return out
}
