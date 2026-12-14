package com.mazdafuel.advisor.platform

import android.app.Notification
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import com.mazdafuel.advisor.core.UberNotificationClassifier
import java.time.Instant
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

class UberNotificationListenerService : NotificationListenerService() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    override fun onNotificationPosted(sbn: StatusBarNotification?) {
        sbn ?: return
        val extras = sbn.notification.extras
        val title = extras?.getCharSequence(Notification.EXTRA_TITLE)?.toString()
        val text = extras?.getCharSequence(Notification.EXTRA_TEXT)?.toString()
        val event = UberNotificationClassifier.classify(
            packageName = sbn.packageName,
            timestampIso = Instant.ofEpochMilli(sbn.postTime).toString(),
            title = title,
            text = text,
        ) ?: return

        val store = RoomPendingSyncStore(AppDatabase.getInstance(applicationContext))
        scope.launch {
            store.enqueueNotification(event)
        }
    }

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }
}
