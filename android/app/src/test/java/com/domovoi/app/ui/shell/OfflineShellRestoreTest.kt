package com.domovoi.app.ui.shell

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.LocalSaveableStateRegistry
import androidx.compose.runtime.saveable.SaveableStateRegistry
import androidx.compose.runtime.saveable.rememberSaveable
import com.domovoi.app.testing.composeTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * HOME-03 (1.5.0 testing): a cold launch away from home crashed with a
 * ClassCastException at the offline shell's saved tab.
 *
 * The cause: Android gives an app its saved instance state back when it is
 * reopened after the process was killed, also after an app UPDATE when the
 * app is reopened from Recents. Until 2026-11-19 the offline shell saved its
 * tab as an Int index (`mutableStateOf(0)`); since then as a route name
 * (String), under the same positional key. The update restored the old
 * `MutableState<Int>` into the String state, and the first read threw.
 *
 * The whole shell needs the app around it (AppContainer, the server
 * search), so these tests run its saveable on the JVM Compose runtime with
 * a [SaveableStateRegistry] that restores exactly what an older build left:
 * first the crash as it was, then the fix (its own key and a typed saver)
 * starting from its default instead.
 */
class OfflineShellRestoreTest {

    private fun registry(restored: Map<String, List<Any?>>) = SaveableStateRegistry(restored) { true }

    @Test fun anOlderBuildsIntUnderTheTabsKeyCrashedTheOldCode() = composeTest {
        val key = "old-positional-key"
        var failure: Throwable? = null
        setContent {
            CompositionLocalProvider(LocalSaveableStateRegistry provides registry(mapOf(key to listOf(mutableStateOf(2))))) {
                // The old declaration's shape, with a fixed key for the test.
                val tabName by rememberSaveable(key = key) { mutableStateOf("Music") }
                failure = runCatching { tabName.length }.exceptionOrNull()
            }
        }
        settle()
        assertTrue("$failure", failure is ClassCastException)
    }

    @Test fun theOfflineTabStartsFromMusicWhateverWasSaved() {
        for (saved in listOf<Any?>(mutableStateOf(2), 2, true, mutableStateOf("Chat"))) composeTest {
            var tab: String? = null
            setContent {
                CompositionLocalProvider(LocalSaveableStateRegistry provides registry(mapOf(OFFLINE_TAB_KEY to listOf(saved)))) {
                    val tabName by rememberSaveable(key = OFFLINE_TAB_KEY, saver = typedStateSaver(String::class)) {
                        mutableStateOf("Music")
                    }
                    tab = tabName
                }
            }
            settle()
            assertEquals("restored $saved", "Music", tab)
        }
    }

    @Test fun aSavedRouteNameOfTheRightTypeComesBack() = composeTest {
        var tab: String? = null
        var open: Boolean? = null
        setContent {
            CompositionLocalProvider(
                LocalSaveableStateRegistry provides registry(
                    mapOf(OFFLINE_TAB_KEY to listOf("Chat"), OFFLINE_SETTINGS_KEY to listOf(true)),
                ),
            ) {
                val tabName by rememberSaveable(key = OFFLINE_TAB_KEY, saver = typedStateSaver(String::class)) { mutableStateOf("Music") }
                val settings by rememberSaveable(key = OFFLINE_SETTINGS_KEY, saver = typedStateSaver(Boolean::class)) { mutableStateOf(false) }
                tab = tabName
                open = settings
            }
        }
        settle()
        assertEquals("Chat", tab)
        assertEquals(true, open)
    }

    @Test fun theOfflineShellUsesTheSafeSaveables() {
        val src = listOf("src/main/java", "app/src/main/java").map { File(it) }.first { it.isDirectory }
            .resolve("com/domovoi/app/ui/shell/AppShell.kt").readText()
        val offline = src.substringAfter("private fun OfflineShell(")
        assertTrue(offline.contains("by rememberOfflineTab()"))
        assertTrue(offline.contains("by rememberOfflineSettingsOpen()"))
        assertTrue(!offline.contains("rememberSaveable("))
        assertTrue(src.contains("rememberSaveable(key = OFFLINE_TAB_KEY, saver = typedStateSaver(String::class))"))
        assertTrue(src.contains("rememberSaveable(key = OFFLINE_SETTINGS_KEY, saver = typedStateSaver(Boolean::class))"))
    }
}
