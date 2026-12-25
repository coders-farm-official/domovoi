package com.domovoi.app.ui.screens.chat

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.random.Random

/** The changes view in pieces (one lazy item a line) against the one text it
 *  used to be. */
class DraftChangeLinesTest {
    /** What [changesText] draws, each character with the run it came from. */
    private fun drawn(ops: List<Pair<String, String>>): List<Pair<Char, String>> =
        ops.flatMap { (op, t) -> t.map { it to op } }

    /** The one text: every run, with a paragraph gap where [gapAfter] says. */
    private fun oneText(ops: List<Pair<String, String>>): List<Pair<Char, String>> = buildList {
        ops.forEachIndexed { i, op ->
            addAll(drawn(listOf(op)))
            if (gapAfter(ops, i)) repeat(2) { add('\n' to "=") }
        }
    }

    /** The pieces stacked: a break between two pieces is a new line. */
    private fun stacked(lines: List<List<Pair<String, String>>>): List<Pair<Char, String>> = buildList {
        lines.forEachIndexed { i, ops ->
            if (i > 0) add('\n' to "")
            addAll(drawn(ops))
        }
    }

    private fun check(ops: List<Pair<String, String>>) {
        val whole = oneText(ops)
        val got = stacked(changeLines(ops))
        val said = "$ops"
        assertEquals(said, whole.map { it.first }, got.map { it.first })
        // Every character keeps its marking (the breaks between pieces have none to show).
        for (i in whole.indices) if (whole[i].first != '\n') assertEquals(said, whole[i].second, got[i].second)
    }

    @Test fun aLineAPiece() {
        assertEquals(
            listOf(listOf("=" to "one"), listOf("=" to "two\n"), listOf("+" to "three")),
            changeLines(listOf("=" to "one\ntwo\n\n", "+" to "three")),
        )
    }

    @Test fun theGapBetweenARemovedAndAnAddedRunIsKept() {
        val long = "one two three four five six seven eight"
        val ops = listOf("-" to long, "+" to "new words")
        check(ops)
        assertEquals(listOf(listOf("-" to long, "=" to "\n"), listOf("+" to "new words")), changeLines(ops))
    }

    @Test fun asTheOneTextHadIt() {
        val words = listOf("a", "b c d e f g h i", " ", "\n", "\n\n", "end.", "")
        val marks = listOf("=", "+", "-")
        val r = Random(3)
        repeat(100_000) {
            check(List(r.nextInt(8)) {
                marks[r.nextInt(3)] to List(r.nextInt(5)) { words[r.nextInt(words.size)] }.joinToString("")
            })
        }
    }

    @Test fun aLongDraftIsManyShortPieces() {
        val ops = listOf("=" to "a line of the draft\n\n".repeat(10_000), "-" to "gone\n".repeat(10_000), "+" to "come")
        val lines = changeLines(ops)
        assertTrue("${lines.size}", lines.size > 19_000)
        assertTrue(lines.all { piece -> piece.sumOf { it.second.length } < 100 })
        check(ops)
    }
}
