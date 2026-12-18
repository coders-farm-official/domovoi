package com.domovoi.app.calls

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import com.domovoi.app.DomovoiApplication

/** The incoming call notification's Decline (not exported): the person's
 *  "no" ends the ring at once. There is no Answer here: answering opens
 *  [CallActivity]. */
class CallActionReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != ACTION_DECLINE) return
        val callId = intent.getStringExtra(CallActivity.EXTRA_CALL_ID) ?: return
        val app = context.applicationContext as? DomovoiApplication ?: return
        app.container.calls.decline(callId)
    }

    companion object {
        const val ACTION_DECLINE = "com.domovoi.app.calls.DECLINE"
    }
}
