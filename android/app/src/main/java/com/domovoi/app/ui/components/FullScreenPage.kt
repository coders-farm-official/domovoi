package com.domovoi.app.ui.components

import android.graphics.drawable.ColorDrawable
import android.os.Build
import android.view.WindowManager
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.material3.Surface
import androidx.compose.runtime.Composable
import androidx.compose.runtime.SideEffect
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.DialogWindowProvider
import androidx.core.view.WindowCompat
import com.domovoi.app.calls.CallDialog
import com.domovoi.app.ui.theme.Domovoi

/**
 * A full-screen page over the screen that opened it, with its content clear
 * of the status bar, the navigation or gesture bar and the keyboard. A
 * plain full-screen dialog hangs its bottom under the navigation bar, so
 * the last thing on a scrolled page can't be reached.
 */
@Composable
internal fun FullScreenPage(onDismissRequest: () -> Unit, content: @Composable () -> Unit) {
    CallDialog(
        onDismissRequest = onDismissRequest,
        properties = DialogProperties(usePlatformDefaultWidth = false, decorFitsSystemWindows = false),
    ) {
        EdgeToEdgeDialogWindow(darkBackground = Domovoi.colors.isDark)
        Surface(Modifier.fillMaxSize(), color = Domovoi.colors.canvas) {
            Box(Modifier.fillMaxSize().safeDrawingPadding()) { content() }
        }
    }
}

/**
 * A Compose Dialog's window is laid out below the status bar yet keeps the
 * full screen height, so its bottom hangs off the screen. Stretch it over
 * the whole display, draw behind both bars with them transparent, and let
 * the content pad itself with the bar insets. [darkBackground]: what is
 * behind the bars, so their icons stay readable. [fill]: paints the whole
 * window that colour (under both bars, and wherever the content stops short of
 * them) and drops the tint Android lays behind a transparent bar; without it
 * the screen underneath showed as a light strip above and below the video.
 */
@Composable
internal fun EdgeToEdgeDialogWindow(darkBackground: Boolean = true, fill: Color? = null) {
    val window = (LocalView.current.parent as? DialogWindowProvider)?.window ?: return
    SideEffect {
        window.setLayout(WindowManager.LayoutParams.MATCH_PARENT, WindowManager.LayoutParams.MATCH_PARENT)
        WindowCompat.setDecorFitsSystemWindows(window, false)
        window.setDimAmount(0f)
        if (fill != null) {
            window.setBackgroundDrawable(ColorDrawable(fill.toArgb()))
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                @Suppress("DEPRECATION")
                window.isStatusBarContrastEnforced = false
                window.isNavigationBarContrastEnforced = false
            }
        }
        // A dialog window is fitted inside the system bars by default, which is
        // what shifted it down; opt out so MATCH_PARENT means the whole display.
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.attributes = window.attributes.apply { fitInsetsTypes = 0 }
        } else {
            window.addFlags(WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            window.attributes = window.attributes.apply {
                layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
            }
        }
        @Suppress("DEPRECATION")
        window.statusBarColor = android.graphics.Color.TRANSPARENT
        @Suppress("DEPRECATION")
        window.navigationBarColor = android.graphics.Color.TRANSPARENT
        WindowCompat.getInsetsController(window, window.decorView).apply {
            isAppearanceLightStatusBars = !darkBackground
            isAppearanceLightNavigationBars = !darkBackground
        }
    }
}
