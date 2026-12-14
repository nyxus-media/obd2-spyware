package com.mazdafuel.advisor.platform

import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.location.Location
import android.os.IBinder
import android.os.Looper
import androidx.core.app.NotificationCompat
import com.google.android.gms.location.FusedLocationProviderClient
import com.google.android.gms.location.LocationCallback
import com.google.android.gms.location.LocationRequest
import com.google.android.gms.location.LocationResult
import com.google.android.gms.location.LocationServices
import com.google.android.gms.location.Priority
import com.mazdafuel.advisor.core.SensorSummaryAggregator
import java.time.Instant
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

class SensorRecorderService : Service(), SensorEventListener {
    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private var flushJob: Job? = null

    private lateinit var sensorManager: SensorManager
    private lateinit var fusedLocation: FusedLocationProviderClient
    private lateinit var settings: AppSettingsStore
    private lateinit var store: RoomPendingSyncStore

    private val aggregator = SensorSummaryAggregator()
    @Volatile private var latestLocation: Location? = null
    @Volatile private var latestActivityType: String? = null
    @Volatile private var latestActivityConf: Int? = null

    private val locationCallback = object : LocationCallback() {
        override fun onLocationResult(result: LocationResult) {
            latestLocation = result.lastLocation
        }
    }

    override fun onCreate() {
        super.onCreate()
        settings = AppSettingsStore(this)
        store = RoomPendingSyncStore(AppDatabase.getInstance(this))
        sensorManager = getSystemService(Context.SENSOR_SERVICE) as SensorManager
        fusedLocation = LocationServices.getFusedLocationProviderClient(this)
        ensureChannel()
    }

    @SuppressLint("MissingPermission")
    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopSelf()
            return START_NOT_STICKY
        }

        startForeground(NOTIF_ID, buildNotification())
        settings.recordingActive = true

        sensorManager.getDefaultSensor(Sensor.TYPE_LINEAR_ACCELERATION)?.let { accel ->
            sensorManager.registerListener(this, accel, SensorManager.SENSOR_DELAY_GAME)
        }
        sensorManager.getDefaultSensor(Sensor.TYPE_PRESSURE)?.let { baro ->
            sensorManager.registerListener(this, baro, SensorManager.SENSOR_DELAY_NORMAL)
        }

        runCatching {
            val req = LocationRequest.Builder(Priority.PRIORITY_HIGH_ACCURACY, 5000L)
                .setMinUpdateIntervalMillis(2500L)
                .build()
            fusedLocation.requestLocationUpdates(req, locationCallback, Looper.getMainLooper())
        }

        flushJob?.cancel()
        flushJob = serviceScope.launch {
            while (isActive) {
                delay(5000L)
                val loc = latestLocation
                val spdMph = loc?.speed?.let { (it * 2.23694).coerceAtLeast(0.0) }
                val sample = aggregator.flush(
                    timestampIso = Instant.now().toString(),
                    activityType = latestActivityType,
                    activityConfidence = latestActivityConf,
                    tripCategory = settings.tripCategory,
                    shiftModeActive = settings.shiftModeActive,
                    lat = loc?.latitude,
                    lon = loc?.longitude,
                    speedMph = spdMph,
                )
                store.enqueueSample(sample)
            }
        }
        return START_STICKY
    }

    override fun onSensorChanged(event: SensorEvent) {
        when (event.sensor.type) {
            Sensor.TYPE_LINEAR_ACCELERATION -> {
                aggregator.onLinearAccel(
                    event.values[0],
                    event.values[1],
                    event.values[2],
                    System.currentTimeMillis(),
                )
            }
            Sensor.TYPE_PRESSURE -> {
                aggregator.onBarometer(event.values[0])
            }
        }
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) = Unit

    override fun onDestroy() {
        flushJob?.cancel()
        sensorManager.unregisterListener(this)
        runCatching { fusedLocation.removeLocationUpdates(locationCallback) }
        settings.recordingActive = false
        SyncWorker.enqueueNow(this)
        serviceScope.cancel()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun ensureChannel() {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val ch = NotificationChannel(
            CHANNEL_ID,
            "Telemetry Companion Capture",
            NotificationManager.IMPORTANCE_LOW,
        )
        nm.createNotificationChannel(ch)
    }

    private fun buildNotification(): Notification =
        NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("Mazda Fuel Advisor")
            .setContentText(
                if (settings.shiftModeActive) "Recording Uber Eats Shift (5s sensors)"
                else "Recording Personal Drive (5s sensors)"
            )
            .setSmallIcon(android.R.drawable.ic_menu_compass)
            .setOngoing(true)
            .build()

    companion object {
        const val ACTION_START = "com.mazdafuel.advisor.START_CAPTURE"
        const val ACTION_STOP = "com.mazdafuel.advisor.STOP_CAPTURE"
        private const val CHANNEL_ID = "companion_capture"
        private const val NOTIF_ID = 4101
    }
}
