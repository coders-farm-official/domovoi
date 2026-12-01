package com.domovoi.app.ui.shell

import androidx.compose.runtime.MutableState
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.Saver
import kotlin.reflect.KClass

/**
 * A [Saver] for a `MutableState<T>` that never crashes on a restored value
 * of another type: that value is ignored (restore answers null) and the
 * state starts from its initial value, as on a first launch.
 *
 * Why (HOME-03, 1.5.0 testing): Android hands an app its saved instance
 * state back after the process was killed, also across an app UPDATE when
 * the app is reopened from Recents. The offline shell's tab was saved as an
 * Int index until 2026-11-19 and as a route name (String) since, under the
 * same positional key, so an update from an older build restored an Int
 * into the String state, and the first read threw a ClassCastException on
 * a cold launch away from home. A key collision between call sites would
 * do the same.
 */
fun <T : Any> typedStateSaver(type: KClass<T>): Saver<MutableState<T>, Any> = Saver(
    save = { it.value },
    restore = { saved -> type.javaObjectType.takeIf { it.isInstance(saved) }?.let { mutableStateOf(it.cast(saved)) } },
)

/** The offline shell's saved tab: its own key, so no other value lands on it. */
internal const val OFFLINE_TAB_KEY = "offline-shell-tab-name"

/** The offline shell's "this phone's settings" open flag. */
internal const val OFFLINE_SETTINGS_KEY = "offline-shell-settings-open"
