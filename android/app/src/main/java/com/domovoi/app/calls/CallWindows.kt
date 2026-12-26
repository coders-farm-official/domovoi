package com.domovoi.app.calls

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.statusBars
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.SheetState
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties

/*
 * A full-screen page or a sheet is a window of its own, over the app's Hang
 * up bar. Each one is opened through here, so the bar is in it too. A new
 * one must be as well (CallWindowsSourceTest).
 */

/** The calls behind the Hang up bar; null (a preview, a test): no bar. */
val LocalCallBar = staticCompositionLocalOf<CallsController?> { null }

@Composable
private fun inCall(): CallsController? {
    val calls = LocalCallBar.current ?: return null
    val live by calls.callLive.collectAsState(initial = false)
    return calls.takeIf { live }
}

/** [content] with the Hang up bar above it while a call is on. */
@Composable
internal fun CallBarFrame(content: @Composable () -> Unit) {
    val calls = inCall()
    Column(Modifier.fillMaxSize()) {
        if (calls != null) CallBar(calls)
        Box(
            Modifier.weight(1f).then(
                // The bar already took the status bar's room.
                if (calls != null) Modifier.consumeWindowInsets(WindowInsets.statusBars) else Modifier,
            ),
        ) { content() }
    }
}

/** A full-screen [Dialog] with the Hang up bar. */
@Composable
internal fun CallDialog(
    onDismissRequest: () -> Unit,
    properties: DialogProperties,
    content: @Composable () -> Unit,
) {
    Dialog(onDismissRequest = onDismissRequest, properties = properties) { CallBarFrame(content) }
}

/**
 * A [ModalBottomSheet] with the Hang up bar at its top. It opens fully: a
 * half-open sheet hid its last button below the screen, and when its content
 * changed with Android's animations off it could slide away and leave its
 * scrim swallowing every tap.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun CallSheet(
    onDismissRequest: () -> Unit,
    containerColor: Color,
    sheetState: SheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
    content: @Composable ColumnScope.() -> Unit,
) {
    ModalBottomSheet(onDismissRequest = onDismissRequest, sheetState = sheetState, containerColor = containerColor) {
        // A sheet starts below the status bar: no room to leave for it.
        inCall()?.let { CallBar(it, topInset = false) }
        content()
    }
}
