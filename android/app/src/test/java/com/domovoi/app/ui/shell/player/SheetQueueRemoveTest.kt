package com.domovoi.app.ui.shell.player

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.lazy.LazyItemScope
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.runtime.Composable
import com.domovoi.app.player.PlayItem
import com.domovoi.app.testing.testPlayer
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * The 2026-12-31 crash: removing a song from the player sheet's queue closed
 * the app. The list asks for its keys again before the sheet redraws, and the
 * keys read the live (now shorter) queue at the old places.
 */
class SheetQueueRemoveTest {

    /** Keeps the key lambda to ask again later, as a LazyColumn does. */
    private class KeepingScope : LazyListScope {
        var count = 0
        var key: ((Int) -> Any)? = null
        fun keys(): List<Any> = (0 until count).map { key!!.invoke(it) }

        override fun item(key: Any?, contentType: Any?, content: @Composable LazyItemScope.() -> Unit) = Unit

        override fun items(
            count: Int,
            key: ((index: Int) -> Any)?,
            contentType: (index: Int) -> Any?,
            itemContent: @Composable LazyItemScope.(index: Int) -> Unit,
        ) {
            this.count = count
            this.key = key
        }

        @ExperimentalFoundationApi
        override fun stickyHeader(key: Any?, contentType: Any?, content: @Composable LazyItemScope.() -> Unit) = Unit
    }

    private fun track(i: Int) = PlayItem.fromTrack(i.toLong(), "track $i", "artist", null, 180.0)

    @Test fun theOldKeysStillAnswerAfterARowIsRemoved() {
        val player = testPlayer()
        player.playItems((0 until 100).map(::track), 0)
        val scope = KeepingScope()
        scope.sheetQueue(sheetQueueRows(player.queue.value, (0 until 100).toList())) { _, _ -> }
        val before = scope.keys()

        player.removeAt(5)

        assertEquals(99, player.queue.value.size)
        assertEquals(before, scope.keys())
        assertEquals(100, before.toSet().size)
    }

    @Test fun aPlaceTheQueueNoLongerHasIsLeftOut() {
        val queue = (0 until 3).map(::track)
        assertEquals(listOf(0, 2), sheetQueueRows(queue, listOf(0, 2, 3)).map { it.index })
    }
}
