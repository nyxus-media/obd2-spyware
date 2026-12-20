package com.mazdafuel.advisor.platform

import android.app.NotificationManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

class AutoBannerActionReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
        val notificationId = intent.getIntExtra(
            AndroidAutoBannerNotifier.EXTRA_NOTIFICATION_ID,
            AndroidAutoBannerNotifier.NOTIFICATION_ID,
        )
        nm?.cancel(notificationId)
    }
}
