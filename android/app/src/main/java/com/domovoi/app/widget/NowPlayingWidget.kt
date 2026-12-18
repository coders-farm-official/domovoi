package com.domovoi.app.widget

import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.Context
import android.content.Intent
import android.os.Bundle
import androidx.media3.common.util.UnstableApi

/**
 * The Now Playing home-screen widget (1.6.0): what the app plays or
 * controls, with the buttons that fit it. Drawn by [NowPlayingWidgets] from
 * the media session; nothing here keeps state.
 *
 * Not exported (AndroidManifest.xml): the launcher's broadcasts come from the
 * system, and a button's press is the app's own PendingIntent, so no other
 * app can press the widget's buttons.
 */
@UnstableApi
class NowPlayingWidget : AppWidgetProvider() {
    override fun onUpdate(context: Context, appWidgetManager: AppWidgetManager, appWidgetIds: IntArray) {
        NowPlayingWidgets.refreshNow(context)
    }

    override fun onAppWidgetOptionsChanged(
        context: Context,
        appWidgetManager: AppWidgetManager,
        appWidgetId: Int,
        newOptions: Bundle,
    ) {
        // Resized: an older launcher takes the layout for the new width.
        NowPlayingWidgets.refreshNow(context)
    }

    override fun onReceive(context: Context, intent: Intent) {
        val control = NowPlayingWidgets.controlOf(intent.action)
        if (control != null) {
            NowPlayingWidgets.perform(context, control)
            return
        }
        super.onReceive(context, intent)
    }
}
