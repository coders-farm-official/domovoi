package com.domovoi.app.assistant.drafts

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.random.Random

/** The polite opening and ending against the patterns they replaced, and long
 *  messages in good time (these run on the main thread). */
class DraftPhrasesLinearTest {
    private val polite = Regex(
        "^(?:(?:ok|okay|now|and|also|great|thanks|thank you|please|hey domovoi|domovoi|so|then|right)[,.!]* )*" +
            "(?:(?:can|could|would|will) you (?:please )?|i(?:'d| would) like you to |i (?:want|need) you to |please )?" +
            "(?:please )?",
    )
    private val politeEnd = Regex("(?:,? (?:please|thanks|thank you))+$")

    private fun oldOpening(text: String): String {
        var s = text
        var prev: String? = null
        while (prev != s) {
            prev = s
            s = polite.replaceFirst(s, "").trim { it.isWhitespace() }
        }
        return s
    }

    /** Words with a space between, as normalize hands them on. */
    private fun random(r: Random, words: List<String>): String =
        List(r.nextInt(12)) { words[r.nextInt(words.size)] }.joinToString(" ")

    @Test fun openingsAsThePatternHadThem() {
        val words = listOf("ok", "okay", "ok,", "now!.", "and", "also", "great", "thanks", "thank", "you", "please",
            "hey", "domovoi", "so", "then", "right", "can", "could", "would", "will", "i", "i'd", "like", "to",
            "want", "need", "write", "a", "okra", "so,then", "")
        val r = Random(5)
        repeat(100_000) {
            val s = random(r, words).trim()
            assertEquals(s, oldOpening(s), DraftPhrases.withoutOpening(s))
        }
    }

    @Test fun endingsAsThePatternHadThem() {
        val words = listOf("please", "thanks", "thank", "you", ",", "please,", "a,", "a", "unplease", "")
        val r = Random(9)
        repeat(100_000) {
            val s = random(r, words)
            assertEquals(s, politeEnd.replace(s, ""), DraftPhrases.withoutPoliteEnd(s))
        }
    }

    @Test fun longMessagesAreReadInTime() {
        val units = listOf("please ", "can you ", "ok ", "ok,", "ok!", "and then ", "i want you to ", "shorter please ",
            ", thanks", "make the ", "mention ", "write a ", "add the draft ", "a ", " ", "!", ".", "\u0301", "é")
        for (unit in units) {
            for (head in listOf("", "make it shorter ", "write a letter ", "mention ")) {
                val text = head + unit.repeat(CAP / unit.length) + " x"
                val from = System.nanoTime()
                DraftPhrases.normalize(text)
                DraftPhrases.draftRequest(text)
                DraftPhrases.revisionRequest(text, afterDraft = true)
                DraftPhrases.printRequest(text)
                val ms = (System.nanoTime() - from) / 1_000_000
                assertTrue("'$head' + '$unit' took $ms ms", ms < BUDGET_MS)
            }
        }
    }

    private companion object {
        const val CAP = 200_000
        /** For all four readings of one message. */
        const val BUDGET_MS = 1_000L
    }
}
