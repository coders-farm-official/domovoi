package com.domovoi.app.calls

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.media.AudioAttributes
import android.media.RingtoneManager
import android.os.Build
import android.provider.Settings
import androidx.core.app.NotificationCompat
import com.domovoi.app.R

/** What the controller says to the person about a ring. */
interface RingNotices {
    fun ring(ring: Ring, forMs: Long)
    fun cancelRing(callId: String)
    fun missed(callId: String, label: String? = null)
}

/**
 * Calls' notifications (1.6.0). Four channels:
 *
 * - "Listening for calls": the permanent, quiet notification while the
 *   phone keeps its ringing line ([CallRingService]). Android needs it;
 *   the person can turn this one channel off and calls still ring.
 * - "Calls in progress": only while a call is on ([CallLiveService]).
 * - "Incoming calls": a normal heads-up call notification with Answer and
 *   Decline, ringing until it is answered, declined or cancelled. There is
 *   NO full-screen intent (owner's decision): the phone never takes over the
 *   screen, and Answer is always a person's press.
 * - "Missed calls": a ring nobody answered.
 */
class CallNotifier(private val context: Context) : RingNotices {
    private val nm = context.getSystemService(NotificationManager::class.java)

    init {
        createChannels(context)
    }

    override fun ring(ring: Ring, forMs: Long) {
        val n = NotificationCompat.Builder(context, CHANNEL_INCOMING)
            .setSmallIcon(R.drawable.ic_stat_domovoi)
            .setContentTitle(ring.title)
            .setContentText("Domovoi call")
            .setCategory(NotificationCompat.CATEGORY_CALL)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setOngoing(true)
            .setAutoCancel(false)
            .setTimeoutAfter(forMs)
            .setContentIntent(activity(ring.callId, CallActivity.ACTION_SHOW, 10))
            .addAction(0, "Decline", decline(ring.callId))
            .addAction(0, "Answer", activity(ring.callId, CallActivity.ACTION_ANSWER, 11))
            .build()
        // Rings on (the sound repeats) until the notification goes.
        n.flags = n.flags or Notification.FLAG_INSISTENT
        runCatching { nm?.notify(TAG_RING, ring.callId.hashCode(), n) }
    }

    override fun cancelRing(callId: String) {
        runCatching { nm?.cancel(TAG_RING, callId.hashCode()) }
    }

    override fun missed(callId: String, label: String?) {
        val n = NotificationCompat.Builder(context, CHANNEL_MISSED)
            .setSmallIcon(R.drawable.ic_stat_domovoi)
            .setContentTitle(CallsText.MISSED)
            .setContentText(label?.let { "$it called" } ?: "A room called this phone")
            .setCategory(NotificationCompat.CATEGORY_MISSED_CALL)
            .setAutoCancel(true)
            .build()
        runCatching { nm?.notify(TAG_MISSED, callId.hashCode(), n) }
    }

    private fun activity(callId: String, action: String, code: Int): PendingIntent = PendingIntent.getActivity(
        context, code + callId.hashCode(),
        Intent(context, CallActivity::class.java).setAction(action).putExtra(CallActivity.EXTRA_CALL_ID, callId)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP),
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
    )

    private fun decline(callId: String): PendingIntent = PendingIntent.getBroadcast(
        context, callId.hashCode(),
        Intent(context, CallActionReceiver::class.java).setAction(CallActionReceiver.ACTION_DECLINE)
            .putExtra(CallActivity.EXTRA_CALL_ID, callId),
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
    )

    companion object {
        const val CHANNEL_LISTENING = "calls_listening"
        const val CHANNEL_INCOMING = "calls_incoming"
        const val CHANNEL_MISSED = "calls_missed"
        const val CHANNEL_LIVE = "calls_live"
        private const val TAG_RING = "call_ring"
        private const val TAG_MISSED = "call_missed"
        const val LISTENING_ID = 6371
        const val RING_TIMEOUT_MS = 45_000L

        fun createChannels(context: Context) {
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
            val nm = context.getSystemService(NotificationManager::class.java) ?: return
            nm.createNotificationChannel(
                NotificationChannel(CHANNEL_LISTENING, "Listening for calls", NotificationManager.IMPORTANCE_MIN).apply {
                    description = "Shown while this phone can be rung by the rooms at home."
                    setShowBadge(false)
                },
            )
            nm.createNotificationChannel(
                NotificationChannel(CHANNEL_INCOMING, "Incoming calls", NotificationManager.IMPORTANCE_HIGH).apply {
                    description = "A room calling you, with Answer and Decline."
                    setSound(
                        RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE),
                        AudioAttributes.Builder()
                            .setUsage(AudioAttributes.USAGE_NOTIFICATION_RINGTONE)
                            .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                            .build(),
                    )
                    enableVibration(true)
                },
            )
            nm.createNotificationChannel(
                NotificationChannel(CHANNEL_LIVE, "Calls in progress", NotificationManager.IMPORTANCE_LOW).apply {
                    description = "Shown during a call, with Hang up."
                    setShowBadge(false)
                },
            )
            nm.createNotificationChannel(
                NotificationChannel(CHANNEL_MISSED, "Missed calls", NotificationManager.IMPORTANCE_DEFAULT).apply {
                    description = "A room called this phone and nobody answered."
                },
            )
        }

        /** Whether a call that is on can show its notification. */
        fun canShowLive(context: Context): Boolean {
            createChannels(context)
            val nm = context.getSystemService(NotificationManager::class.java) ?: return false
            if (!nm.areNotificationsEnabled()) return false
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return true
            return nm.getNotificationChannel(CHANNEL_LIVE)?.importance != NotificationManager.IMPORTANCE_NONE
        }

        /** Whether an incoming call can show (notifications allowed, and its
         *  channel not turned off). */
        fun canRing(context: Context): Boolean {
            val nm = context.getSystemService(NotificationManager::class.java) ?: return false
            if (!nm.areNotificationsEnabled()) return false
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return true
            val ch = nm.getNotificationChannel(CHANNEL_INCOMING) ?: return true
            return ch.importance != NotificationManager.IMPORTANCE_NONE
        }

        /** The ringing line's quiet notification ([listenerNotice]). */
        fun listening(context: Context, notice: ListenerNotice): Notification {
            createChannels(context)
            return NotificationCompat.Builder(context, CHANNEL_LISTENING)
                .setSmallIcon(R.drawable.ic_stat_domovoi)
                .setContentTitle(notice.title)
                .setContentText(notice.text)
                .setStyle(NotificationCompat.BigTextStyle().bigText(notice.text))
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setCategory(NotificationCompat.CATEGORY_SERVICE)
                .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
                .setContentIntent(openCall(context))
                // Only this channel: rings and calls keep their own.
                .addAction(0, "Hide notice", PendingIntent.getActivity(context, 10, hideNotice(context), PendingIntent.FLAG_IMMUTABLE))
                .build()
        }

        /** Android's own switch for the waiting notice. */
        fun hideNotice(context: Context): Intent {
            createChannels(context)
            return Intent(Settings.ACTION_CHANNEL_NOTIFICATION_SETTINGS)
                .putExtra(Settings.EXTRA_APP_PACKAGE, context.packageName)
                .putExtra(Settings.EXTRA_CHANNEL_ID, CHANNEL_LISTENING)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }

        /** The notification of a call that is on: tap to open it, or Hang up. */
        fun inCall(context: Context, title: String, hangUp: PendingIntent, swiped: PendingIntent): Notification {
            createChannels(context)
            return NotificationCompat.Builder(context, CHANNEL_LIVE)
                .setSmallIcon(R.drawable.ic_stat_domovoi)
                .setContentTitle(title)
                .setContentText("Tap to open the call.")
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setCategory(NotificationCompat.CATEGORY_CALL)
                // A locked phone doesn't say which room.
                .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
                .setPublicVersion(
                    NotificationCompat.Builder(context, CHANNEL_LIVE)
                        .setSmallIcon(R.drawable.ic_stat_domovoi)
                        .setContentTitle("Domovoi call")
                        .addAction(0, "Hang up", hangUp)
                        .build(),
                )
                .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
                .setContentIntent(openCall(context))
                .addAction(0, "Hang up", hangUp)
                // Android 14 lets a person swipe it away: it is put back.
                .setDeleteIntent(swiped)
                .build()
        }

        private fun openCall(context: Context): PendingIntent = PendingIntent.getActivity(
            context, 9,
            Intent(context, CallActivity::class.java).setAction(CallActivity.ACTION_SHOW)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
    }
}
