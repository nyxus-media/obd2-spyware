package com.mazdafuel.advisor.platform

import android.app.Notification
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import com.mazdafuel.advisor.core.NtfyBridgeDeduplicator
import com.mazdafuel.advisor.core.NtfyBridgeMapper
import com.mazdafuel.advisor.core.NtfyNotificationInput
import com.mazdafuel.advisor.core.UberNotificationClassifier
import java.time.Instant
import java.util.concurrent.atomic.AtomicLong
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

class UberNotificationListenerService : NotificationListenerService() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val ntfyDeduplicator = NtfyBridgeDeduplicator()

    override fun onNotificationPosted(sbn: StatusBarNotification?) {
        sbn ?: return
        val extras = sbn.notification.extras
        val title = extras?.getCharSequence(Notification.EXTRA_TITLE)?.toString()
        val text = extras?.getCharSequence(Notification.EXTRA_TEXT)?.toString()
        if (sbn.packageName == "com.ubercab.driver" &&
            title?.contains("uber request", ignoreCase = true) == true
        ) {
            lastUberRequestAtMs.set(System.currentTimeMillis())
        }
        val settings = AppSettingsStore(applicationContext)

        if (NtfyBridgeMapper.isNtfyPackage(sbn.packageName)) {
            if (settings.mirrorNtfyToAndroidAuto) {
                val input = NtfyNotificationInput(
                    packageName = sbn.packageName,
                    notificationKey = sbn.key,
                    channelId = sbn.notification.channelId,
                    isOngoing = sbn.isOngoing,
                    flags = sbn.notification.flags,
                    title = title,
                    text = text,
                    bigText = extras?.getCharSequence(Notification.EXTRA_BIG_TEXT)?.toString(),
                    subText = extras?.getCharSequence(Notification.EXTRA_SUB_TEXT)?.toString(),
                    postTimeMs = sbn.postTime,
                )
                val bridged = NtfyBridgeMapper.map(input)
                if (bridged != null) {
                    val inCar = !settings.mirrorNtfyOnlyInCar ||
                        AndroidAutoConnectionDetector.isAndroidAutoConnected(
                            applicationContext,
                            runCatching { activeNotifications }.getOrNull(),
                        )
                    if (inCar && ntfyDeduplicator.shouldForward(bridged, System.currentTimeMillis())) {
                        AndroidAutoBannerNotifier.postNtfyBanner(applicationContext, bridged)
                    }
                }
            }
            return
        }

        val event = UberNotificationClassifier.classify(
            packageName = sbn.packageName,
            timestampIso = Instant.ofEpochMilli(sbn.postTime).toString(),
            title = title,
            text = text,
        ) ?: return

        val store = RoomPendingSyncStore(AppDatabase.getInstance(applicationContext))
        scope.launch {
            store.enqueueNotification(event)
            SyncWorker.enqueueWhenConnected(
                applicationContext,
                settings.wifiOnlyBatchSync,
            )
        }
    }

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    companion object {
        val lastUberRequestAtMs = AtomicLong(0L)
    }
}
