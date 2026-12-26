package com.mazdafuel.advisor.platform

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.media.projection.MediaProjectionManager
import android.os.Bundle
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import com.mazdafuel.advisor.core.TripCategoryCycler

class WidgetActionTrampolineActivity : ComponentActivity() {
    private var launched = false

    private val screenWatcherLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult(),
    ) { res ->
        val data = res.data
        if (res.resultCode == Activity.RESULT_OK && data != null) {
            ContextCompat.startForegroundService(
                this,
                OfferScreenWatcherService.startIntent(this, res.resultCode, data),
            )
            Toast.makeText(this, "Offer Screen Watcher (OCR) started", Toast.LENGTH_SHORT).show()
        } else {
            Toast.makeText(this, "Screen capture permission cancelled", Toast.LENGTH_SHORT).show()
        }
        Obd2WidgetProvider.requestUpdate(this)
        finish()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        launched = savedInstanceState?.getBoolean(KEY_LAUNCHED, false) ?: false

        when (intent?.action) {
            ACTION_START_RECORDING -> {
                val recIntent = Intent(this, SensorRecorderService::class.java)
                    .setAction(SensorRecorderService.ACTION_START)
                ContextCompat.startForegroundService(this, recIntent)
                val label = TripCategoryCycler.shortLabel(AppSettingsStore(this).tripCategory)
                Toast.makeText(this, "Recording $label", Toast.LENGTH_SHORT).show()
                Obd2WidgetProvider.requestUpdate(this)
                finish()
            }
            ACTION_START_WATCHER -> {
                if (!launched) {
                    launched = true
                    val mpm = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
                    screenWatcherLauncher.launch(mpm.createScreenCaptureIntent())
                }
            }
            else -> finish()
        }
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putBoolean(KEY_LAUNCHED, launched)
    }

    companion object {
        const val ACTION_START_RECORDING = "com.obd2spyware.app.widget.ACTION_START_RECORDING"
        const val ACTION_START_WATCHER = "com.obd2spyware.app.widget.ACTION_START_WATCHER"
        private const val KEY_LAUNCHED = "widget_trampoline_launched"

        fun startRecordingIntent(context: Context): Intent =
            Intent(context, WidgetActionTrampolineActivity::class.java)
                .setAction(ACTION_START_RECORDING)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)

        fun startWatcherIntent(context: Context): Intent =
            Intent(context, WidgetActionTrampolineActivity::class.java)
                .setAction(ACTION_START_WATCHER)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
    }
}
