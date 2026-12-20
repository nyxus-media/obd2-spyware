package com.mazdafuel.advisor.platform

import android.app.UiModeManager
import android.content.Context
import android.content.res.Configuration
import android.net.Uri
import android.service.notification.StatusBarNotification

object AndroidAutoConnectionDetector {
    private val CAR_CONNECTION_URI = Uri.parse("content://androidx.car.app.connection")
    private const val CAR_CONNECTION_STATE_COLUMN = "CarConnectionState"
    private const val CONNECTION_TYPE_NOT_CONNECTED = 0
    private const val GEARHEAD_PACKAGE = "com.google.android.projection.gearhead"

    fun isAndroidAutoConnected(
        context: Context,
        activeNotifications: Array<StatusBarNotification>? = null,
    ): Boolean {
        val providerState = runCatching {
            context.contentResolver.query(
                CAR_CONNECTION_URI,
                arrayOf(CAR_CONNECTION_STATE_COLUMN),
                null,
                null,
                null,
            )?.use { cursor ->
                val idx = cursor.getColumnIndex(CAR_CONNECTION_STATE_COLUMN)
                if (idx >= 0 && cursor.moveToNext()) {
                    cursor.getInt(idx) != CONNECTION_TYPE_NOT_CONNECTED
                } else {
                    null
                }
            }
        }.getOrNull()

        if (providerState != null) {
            return providerState
        }

        val uiModeManager = context.getSystemService(Context.UI_MODE_SERVICE) as? UiModeManager
        if (uiModeManager?.currentModeType == Configuration.UI_MODE_TYPE_CAR) {
            return true
        }

        return activeNotifications?.any {
            it.packageName == GEARHEAD_PACKAGE && it.isOngoing
        } == true
    }
}
