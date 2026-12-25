package com.mazdafuel.advisor.platform

import android.app.Notification
import android.os.Bundle
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import com.mazdafuel.advisor.core.NtfyBridgeDeduplicator
import com.mazdafuel.advisor.core.NtfyBridgeMapper
import com.mazdafuel.advisor.core.NtfyNotificationInput
import com.mazdafuel.advisor.core.OfferCaptureDto
import com.mazdafuel.advisor.core.OfferTextParser
import com.mazdafuel.advisor.core.UberNotificationClassifier
import java.time.Instant
import java.util.concurrent.atomic.AtomicLong
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import org.json.JSONObject

class UberNotificationListenerService : NotificationListenerService() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val ntfyDeduplicator = NtfyBridgeDeduplicator()
    private var lastCaptureSig: String? = null
    private var lastCaptureAtMs: Long = 0L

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
        )

        val isTargetPkg = sbn.packageName == "com.ubercab.driver" ||
            sbn.packageName == "com.google.android.projection.gearhead"
        val shouldCaptureExtras = settings.passiveOfferCaptureEnabled && isTargetPkg

        if (event == null && !shouldCaptureExtras) return

        val store = RoomPendingSyncStore(AppDatabase.getInstance(applicationContext))
        val offerCapture = if (shouldCaptureExtras) {
            val extrasJson = serializeExtras(sbn, extras)
            val sig = "${sbn.packageName}|${title.orEmpty()}|${text.orEmpty()}|${extrasJson.orEmpty()}"
            val nowMs = System.currentTimeMillis()
            val dedupMs = if (sbn.isOngoing) ONGOING_DEDUP_MS else TRANSIENT_DEDUP_MS
            if (sig == lastCaptureSig && (nowMs - lastCaptureAtMs) < dedupMs) {
                null
            } else {
                lastCaptureSig = sig
                lastCaptureAtMs = nowMs
                buildOfferCapture(sbn, extrasJson, title, text)
            }
        } else {
            null
        }
        scope.launch {
            if (event != null) {
                store.enqueueNotification(event)
            }
            if (offerCapture != null) {
                store.enqueueOfferCapture(offerCapture)
            }
            SyncWorker.enqueueWhenConnected(
                applicationContext,
                settings.wifiOnlyBatchSync,
            )
        }
    }

    private fun buildOfferCapture(
        sbn: StatusBarNotification,
        extrasJson: String?,
        title: String?,
        text: String?,
    ): OfferCaptureDto {
        val rawTexts = listOfNotNull(
            title?.trim()?.takeIf { it.isNotEmpty() },
            text?.trim()?.takeIf { it.isNotEmpty() },
        )
        val parsed = OfferTextParser.parse(rawTexts)
        return OfferCaptureDto(
            timestamp = Instant.ofEpochMilli(sbn.postTime).toString(),
            source = "notification_extras",
            packageName = sbn.packageName,
            displayId = 0,
            rawTextNodes = rawTexts,
            extrasJson = extrasJson,
            parsedPayoutUsd = parsed.payoutUsd,
            parsedOfferMiles = parsed.offerMiles,
            parsedEstMinutes = parsed.estMinutes,
            parsedDropoffHint = parsed.dropoffHint,
        )
    }

    @Suppress("DEPRECATION")
    private fun serializeExtras(sbn: StatusBarNotification, extras: Bundle?): String? {
        val obj = JSONObject()
        sbn.notification.channelId?.let { if (it.isNotBlank()) obj.put("_channelId", it) }
        sbn.notification.category?.let { if (it.isNotBlank()) obj.put("_category", it) }
        obj.put("_ongoing", sbn.isOngoing)
        obj.put("_flags", sbn.notification.flags)
        if (extras != null && !extras.isEmpty) {
            for (key in extras.keySet()) {
                val valStr = extras.get(key)?.toString()?.trim()?.take(400) ?: continue
                if (valStr.isNotEmpty()) {
                    obj.put(key, valStr)
                }
            }
        }
        return if (obj.length() > 0) obj.toString() else null
    }

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    companion object {
        private const val TRANSIENT_DEDUP_MS = 5_000L
        private const val ONGOING_DEDUP_MS = 60_000L
        val lastUberRequestAtMs = AtomicLong(0L)
    }
}
