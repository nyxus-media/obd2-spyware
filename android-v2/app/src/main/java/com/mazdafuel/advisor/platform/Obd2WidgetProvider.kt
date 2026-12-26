package com.mazdafuel.advisor.platform

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.widget.RemoteViews
import com.mazdafuel.advisor.MainActivity
import com.mazdafuel.advisor.R
import com.mazdafuel.advisor.core.Obd2WidgetSnapshot
import com.mazdafuel.advisor.core.TripCategory
import com.mazdafuel.advisor.core.TripCategoryCycler

class Obd2WidgetProvider : AppWidgetProvider() {
    override fun onReceive(context: Context, intent: Intent) {
        when (intent.action) {
            ACTION_CYCLE_SHIFT_MODE -> {
                val settings = AppSettingsStore(context)
                val next = TripCategoryCycler.next(settings.tripCategory)
                settings.tripCategory = next
                settings.shiftModeActive = (next == TripCategory.UBER_EATS_SHIFT)
                updateAllWidgets(context)
            }
            ACTION_STOP_RECORDING -> {
                context.stopService(Intent(context, SensorRecorderService::class.java))
                updateAllWidgets(context)
            }
            ACTION_STOP_WATCHER -> {
                context.stopService(Intent(context, OfferScreenWatcherService::class.java))
                updateAllWidgets(context)
            }
            ACTION_REFRESH -> {
                updateAllWidgets(context)
            }
        }
        super.onReceive(context, intent)
    }

    override fun onUpdate(
        context: Context,
        appWidgetManager: AppWidgetManager,
        appWidgetIds: IntArray,
    ) {
        val snapshot = readSnapshot(context)
        val views = buildRemoteViews(context, snapshot)
        for (appWidgetId in appWidgetIds) {
            appWidgetManager.updateAppWidget(appWidgetId, views)
        }
    }

    companion object {
        private const val ACTION_CYCLE_SHIFT_MODE = "com.obd2spyware.app.widget.ACTION_CYCLE_SHIFT_MODE"
        private const val ACTION_STOP_RECORDING = "com.obd2spyware.app.widget.ACTION_STOP_RECORDING"
        private const val ACTION_STOP_WATCHER = "com.obd2spyware.app.widget.ACTION_STOP_WATCHER"
        private const val ACTION_REFRESH = "com.obd2spyware.app.widget.ACTION_REFRESH"

        fun requestUpdate(context: Context) {
            runCatching { updateAllWidgets(context) }
        }

        private fun readSnapshot(context: Context): Obd2WidgetSnapshot {
            val settings = AppSettingsStore(context)
            return Obd2WidgetSnapshot(
                tripCategory = settings.tripCategory,
                recordingActive = SensorRecorderService.running.value,
                watcherActive = OfferScreenWatcherService.running.value,
            )
        }

        private fun updateAllWidgets(context: Context) {
            val manager = AppWidgetManager.getInstance(context) ?: return
            val component = ComponentName(context, Obd2WidgetProvider::class.java)
            val ids = manager.getAppWidgetIds(component)
            if (ids.isEmpty()) return
            val views = buildRemoteViews(context, readSnapshot(context))
            manager.updateAppWidget(ids, views)
        }

        private fun buildRemoteViews(context: Context, snapshot: Obd2WidgetSnapshot): RemoteViews {
            val views = RemoteViews(context.packageName, R.layout.widget_obd2_card)

            val anyActive = snapshot.recordingActive || snapshot.watcherActive
            views.setTextViewText(R.id.txt_widget_status, snapshot.statusSummary)
            views.setTextColor(
                R.id.txt_widget_status,
                Color.parseColor(if (anyActive) "#81C995" else "#9AA0A6"),
            )

            val openAppIntent = Intent(context, MainActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
            val openAppPending = PendingIntent.getActivity(
                context,
                101,
                openAppIntent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
            views.setOnClickPendingIntent(R.id.widget_header, openAppPending)

            // 1. Shift mode cycler
            views.setTextViewText(R.id.txt_shift_value, snapshot.modeLabel)
            views.setInt(
                R.id.btn_shift_mode,
                "setBackgroundResource",
                if (snapshot.isUberShift) R.drawable.widget_tile_shift_active else R.drawable.widget_tile_idle,
            )
            views.setTextColor(
                R.id.txt_shift_value,
                Color.parseColor(if (snapshot.isUberShift) "#8AB4F8" else "#C4C7C5"),
            )
            val cycleShiftPending = PendingIntent.getBroadcast(
                context,
                102,
                Intent(context, Obd2WidgetProvider::class.java).setAction(ACTION_CYCLE_SHIFT_MODE),
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
            views.setOnClickPendingIntent(R.id.btn_shift_mode, cycleShiftPending)

            // 2. Trip Recording toggle
            if (snapshot.recordingActive) {
                views.setInt(R.id.btn_record_trip, "setBackgroundResource", R.drawable.widget_tile_rec_active)
                views.setInt(R.id.icon_record, "setColorFilter", Color.parseColor("#F28B82"))
                views.setTextViewText(R.id.txt_record_state, "Recording")
                views.setTextColor(R.id.txt_record_state, Color.parseColor("#F28B82"))
                val stopRecPending = PendingIntent.getBroadcast(
                    context,
                    103,
                    Intent(context, Obd2WidgetProvider::class.java).setAction(ACTION_STOP_RECORDING),
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                )
                views.setOnClickPendingIntent(R.id.btn_record_trip, stopRecPending)
            } else {
                views.setInt(R.id.btn_record_trip, "setBackgroundResource", R.drawable.widget_tile_idle)
                views.setInt(R.id.icon_record, "setColorFilter", Color.parseColor("#E8EAED"))
                views.setTextViewText(R.id.txt_record_state, "Record")
                views.setTextColor(R.id.txt_record_state, Color.parseColor("#E8EAED"))
                val startRecPending = PendingIntent.getActivity(
                    context,
                    104,
                    WidgetActionTrampolineActivity.startRecordingIntent(context),
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                )
                views.setOnClickPendingIntent(R.id.btn_record_trip, startRecPending)
            }

            // 3. Offer Screen Watcher toggle
            if (snapshot.watcherActive) {
                views.setInt(R.id.btn_screen_watcher, "setBackgroundResource", R.drawable.widget_tile_watch_active)
                views.setInt(R.id.icon_watcher, "setColorFilter", Color.parseColor("#81C995"))
                views.setTextViewText(R.id.txt_watcher_state, "Watching")
                views.setTextColor(R.id.txt_watcher_state, Color.parseColor("#81C995"))
                val stopWatchPending = PendingIntent.getBroadcast(
                    context,
                    105,
                    Intent(context, Obd2WidgetProvider::class.java).setAction(ACTION_STOP_WATCHER),
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                )
                views.setOnClickPendingIntent(R.id.btn_screen_watcher, stopWatchPending)
            } else {
                views.setInt(R.id.btn_screen_watcher, "setBackgroundResource", R.drawable.widget_tile_idle)
                views.setInt(R.id.icon_watcher, "setColorFilter", Color.parseColor("#E8EAED"))
                views.setTextViewText(R.id.txt_watcher_state, "Watcher")
                views.setTextColor(R.id.txt_watcher_state, Color.parseColor("#E8EAED"))
                val startWatchPending = PendingIntent.getActivity(
                    context,
                    106,
                    WidgetActionTrampolineActivity.startWatcherIntent(context),
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                )
                views.setOnClickPendingIntent(R.id.btn_screen_watcher, startWatchPending)
            }

            return views
        }
    }
}
