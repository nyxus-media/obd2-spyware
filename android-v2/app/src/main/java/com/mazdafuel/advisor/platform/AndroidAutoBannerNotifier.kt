package com.mazdafuel.advisor.platform

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.app.Person
import androidx.core.app.RemoteInput
import androidx.core.content.ContextCompat
import com.mazdafuel.advisor.core.BridgedAaMessage
import com.mazdafuel.advisor.core.OfferEvalResult
import com.mazdafuel.advisor.core.OfferEvaluator
import com.mazdafuel.advisor.core.StagingHubConfig

object AndroidAutoBannerNotifier {
    const val CHANNEL_ID = "offer_advisor_aa_v2"
    const val NTFY_CHANNEL_ID = "ntfy_bridge_aa_v1"
    const val NOTIFICATION_ID = 4201
    const val EXTRA_NOTIFICATION_ID = "extra_notification_id"
    private const val ACTION_MARK_READ = "com.mazdafuel.advisor.ACTION_MARK_READ"
    private const val ACTION_REPLY = "com.mazdafuel.advisor.ACTION_REPLY"
    private const val KEY_TEXT_REPLY = "key_offer_reply"

    fun ensureChannel(context: Context) {
        val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val existing = nm.getNotificationChannel(CHANNEL_ID)
        if (existing != null) return
        val channel = NotificationChannel(
            CHANNEL_ID,
            "Offer Advisor (Android Auto)",
            NotificationManager.IMPORTANCE_HIGH,
        ).apply {
            description = "Heads-up $/mi banners formatted for Android Auto"
            enableVibration(false)
        }
        nm.createNotificationChannel(channel)
    }

    fun ensureNtfyChannel(context: Context) {
        val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val existing = nm.getNotificationChannel(NTFY_CHANNEL_ID)
        if (existing != null) return
        val channel = NotificationChannel(
            NTFY_CHANNEL_ID,
            "ntfy Alerts (Android Auto)",
            NotificationManager.IMPORTANCE_HIGH,
        ).apply {
            description = "Mirrored ntfy and vehicle safety alerts formatted for Android Auto"
        }
        nm.createNotificationChannel(channel)
    }

    fun postOfferBanner(context: Context, eval: OfferEvalResult): Boolean =
        postMessageBanner(
            context = context,
            channelId = CHANNEL_ID,
            notificationId = NOTIFICATION_ID,
            senderName = "Offer Advisor",
            senderKey = "offer_advisor",
            messageText = eval.bannerText,
        )

    fun postNtfyBanner(context: Context, message: BridgedAaMessage): Boolean =
        postMessageBanner(
            context = context,
            channelId = NTFY_CHANNEL_ID,
            notificationId = message.notificationId,
            senderName = message.senderName,
            senderKey = message.senderKey,
            messageText = message.messageText,
            timestampMs = message.timestampMs,
        )

    fun postSafetyBanner(
        context: Context,
        notificationId: Int,
        title: String,
        message: String,
    ): Boolean =
        postMessageBanner(
            context = context,
            channelId = NTFY_CHANNEL_ID,
            notificationId = notificationId,
            senderName = title.ifBlank { "Vehicle Safety" },
            senderKey = "vehicle_safety",
            messageText = message,
        )

    fun postMessageBanner(
        context: Context,
        channelId: String,
        notificationId: Int,
        senderName: String,
        senderKey: String,
        messageText: String,
        timestampMs: Long = System.currentTimeMillis(),
    ): Boolean {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            val granted = ContextCompat.checkSelfPermission(
                context,
                Manifest.permission.POST_NOTIFICATIONS,
            ) == PackageManager.PERMISSION_GRANTED
            if (!granted) return false
        }
        if (channelId == NTFY_CHANNEL_ID) {
            ensureNtfyChannel(context)
        } else {
            ensureChannel(context)
        }

        val selfPerson = Person.Builder()
            .setName("Me")
            .setKey("driver_me")
            .build()

        val senderPerson = Person.Builder()
            .setName(senderName)
            .setKey(senderKey)
            .build()

        val style = NotificationCompat.MessagingStyle(selfPerson)
            .setGroupConversation(false)
            .addMessage(messageText, timestampMs, senderPerson)

        val markReadIntent = Intent(context, AutoBannerActionReceiver::class.java)
            .setAction(ACTION_MARK_READ)
            .putExtra(EXTRA_NOTIFICATION_ID, notificationId)
        val markReadPending = PendingIntent.getBroadcast(
            context,
            notificationId * 10 + 1,
            markReadIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val markReadAction = NotificationCompat.Action.Builder(
            android.R.drawable.ic_menu_close_clear_cancel,
            "Mark as read",
            markReadPending,
        )
            .setSemanticAction(NotificationCompat.Action.SEMANTIC_ACTION_MARK_AS_READ)
            .setShowsUserInterface(false)
            .build()

        val replyIntent = Intent(context, AutoBannerActionReceiver::class.java)
            .setAction(ACTION_REPLY)
            .putExtra(EXTRA_NOTIFICATION_ID, notificationId)
        val replyFlags = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_MUTABLE
        } else {
            PendingIntent.FLAG_UPDATE_CURRENT
        }
        val replyPending = PendingIntent.getBroadcast(
            context,
            notificationId * 10 + 2,
            replyIntent,
            replyFlags,
        )
        val remoteInput = RemoteInput.Builder(KEY_TEXT_REPLY)
            .setLabel("Note")
            .build()
        val replyAction = NotificationCompat.Action.Builder(
            android.R.drawable.ic_menu_send,
            "Reply",
            replyPending,
        )
            .addRemoteInput(remoteInput)
            .setSemanticAction(NotificationCompat.Action.SEMANTIC_ACTION_REPLY)
            .setShowsUserInterface(false)
            .build()

        val notification = NotificationCompat.Builder(context, channelId)
            .setSmallIcon(android.R.drawable.ic_dialog_info)
            .setContentTitle(senderName)
            .setContentText(messageText)
            .setCategory(NotificationCompat.CATEGORY_MESSAGE)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setStyle(style)
            .addAction(markReadAction)
            .addAction(replyAction)
            .setAutoCancel(true)
            .build()

        NotificationManagerCompat.from(context).notify(notificationId, notification)
        return true
    }

    fun postTestBanner(context: Context): Boolean {
        val sampleEval = OfferEvaluator.evaluate(
            payoutUsd = 10.00,
            offerMiles = 6.0,
            dropoffLat = 38.1745,
            dropoffLon = -77.3865,
            config = StagingHubConfig(),
            currentArPct = 62.0,
        )
        return postOfferBanner(context, sampleEval)
    }
}
