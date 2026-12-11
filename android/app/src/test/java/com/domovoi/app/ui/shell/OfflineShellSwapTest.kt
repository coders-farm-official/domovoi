package com.domovoi.app.ui.shell

import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import com.domovoi.app.testing.composeTest
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * 1.5.x testing: with a saved paired house that is out of reach at launch,
 * the app showed "Connecting to Domovoi…", swapped in the offline shell about
 * 30 s later, and died with a ClassCastException (a Saver in the `init`
 * slot of a `remember`) on the offline shell's saved tab, on the first
 * recomposition. A fresh install, which goes straight to the offline shell,
 * did not crash.
 *
 * The shell needs the whole app around it, so this mirrors AppShell's
 * structure on the JVM Compose runtime: a CompositionLocalProvider around
 * a `when` that puts the connecting screen, then the offline shell's shape
 * (remembers, the two typed-saver saveables, an effect, an early return),
 * at the same position, then recomposes it again (a filter change).
 */
class OfflineShellSwapTest {

    private val LocalMarker = compositionLocalOf { 0 }

    @Composable private fun Connecting() {
        val spin = remember { mutableStateOf(0) }
        val phase by rememberSaveable { mutableStateOf("looking") }
        LaunchedEffect(phase) { spin.value++ }
    }

    /** The workspace's Chat tree: remembered lambdas, as CameraCapture holds. */
    @Composable private fun Workspace() {
        val onShot = remember { { } }
        val onPick = remember(onShot) { { onShot() } }
        val busy = remember { mutableStateOf(false) }
        LaunchedEffect(busy.value) { onPick() }
    }

    @Composable private fun Offline(filter: String, settingsToggle: Boolean, seen: MutableList<String>) {
        val shared = remember { mutableStateOf(false) }
        val books by produceState(false) { value = true }
        val tabs = remember(shared.value, books) { listOf("Music", "Videos", "Files") }
        var tabName by rememberSaveable(key = OFFLINE_TAB_KEY, saver = typedStateSaver(String::class)) {
            mutableStateOf("Music")
        }
        val tab = tabs.indexOf(tabName).coerceAtLeast(0)
        LaunchedEffect(tabs) { if (tabName == "none") tabName = "Music" }
        var settingsOpen by rememberSaveable(key = OFFLINE_SETTINGS_KEY, saver = typedStateSaver(Boolean::class)) {
            mutableStateOf(false)
        }
        settingsOpen = settingsToggle
        if (settingsOpen) {
            seen += "settings"
            return
        }
        val askTrustAgain = remember { mutableStateOf(false) }
        val shown = remember(filter) { filter.uppercase() }
        seen += "$tab:$shown:${askTrustAgain.value}"
    }

    @Test fun theWorkspaceTreeSwappedForTheOfflineShellKeepsItsOwnSlots() = composeTest {
        var mode by mutableStateOf("workspace")
        var filter by mutableStateOf("")
        val seen = mutableListOf<String>()
        setContent {
            CompositionLocalProvider(LocalMarker provides 1) {
                androidx.compose.runtime.key(mode) {
                    if (mode == "workspace") Workspace() else Offline(filter, false, seen)
                }
            }
        }
        settle()
        mode = "offline"
        settle()
        filter = "jazz"
        settle()
        assertEquals("0:JAZZ:false", seen.last())
    }

    @Test fun theConnectingScreenSwappedForTheOfflineShellSurvivesRecomposition() = composeTest {
        var offline by mutableStateOf(false)
        var filter by mutableStateOf("")
        var settings by mutableStateOf(false)
        val seen = mutableListOf<String>()
        setContent {
            CompositionLocalProvider(LocalMarker provides 1) {
                // The modes in groups of their own, as AppShell keys them.
                androidx.compose.runtime.key(offline) {
                    if (offline) Offline(filter, settings, seen) else Connecting()
                }
            }
        }
        settle()
        offline = true
        settle()
        filter = "jazz"
        settle()
        settings = true
        settle()
        settings = false
        filter = ""
        settle()
        assertEquals("0:JAZZ:false", seen.first { it.contains("JAZZ") })
        assertEquals(true, seen.contains("settings"))
        assertEquals("0::false", seen.last())
    }
}
