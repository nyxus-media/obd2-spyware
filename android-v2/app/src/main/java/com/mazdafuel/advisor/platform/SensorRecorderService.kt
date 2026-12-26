package com.mazdafuel.advisor.platform

import android.Manifest
import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.location.Location
import android.os.Build
import android.os.IBinder
import android.os.Looper
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import com.google.android.gms.location.FusedLocationProviderClient
import com.google.android.gms.location.LocationCallback
import com.google.android.gms.location.LocationRequest
import com.google.android.gms.location.LocationResult
import com.google.android.gms.location.LocationServices
import com.google.android.gms.location.Priority
import com.mazdafuel.advisor.core.OfflineSafetyMonitor
import com.mazdafuel.advisor.core.SensorSummaryAggregator
import com.mazdafuel.advisor.core.TelemetryReadingDto
import java.time.Instant
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

class SensorRecorderService : Service(), SensorEventListener {
    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private var flushJob: Job? = null

    private lateinit var sensorManager: SensorManager
    private lateinit var fusedLocation: FusedLocationProviderClient
    private lateinit var settings: AppSettingsStore
    private lateinit var store: RoomPendingSyncStore
    private lateinit var transport: OkHttpApiTransport
    private lateinit var vlinker: VlinkerFdBluetoothAdapter

    private val aggregator = SensorSummaryAggregator()
    private val safetyMonitor = OfflineSafetyMonitor()
    @Volatile private var latestLocation: Location? = null
    @Volatile private var lastServerSuccessMs: Long? = null
    private var tickCount = 0

    private val locationCallback = object : LocationCallback() {
        override fun onLocationResult(result: LocationResult) {
            latestLocation = result.lastLocation
        }
    }

    override fun onCreate() {
        super.onCreate()
        settings = AppSettingsStore(this)
        store = RoomPendingSyncStore(AppDatabase.getInstance(this))
        transport = OkHttpApiTransport(settings)
        vlinker = VlinkerFdBluetoothAdapter(this)
        sensorManager = getSystemService(Context.SENSOR_SERVICE) as SensorManager
        fusedLocation = LocationServices.getFusedLocationProviderClient(this)
        ensureChannels()
    }

    private fun hasLocationPermission(): Boolean =
        ContextCompat.checkSelfPermission(
            this,
            Manifest.permission.ACCESS_FINE_LOCATION,
        ) == PackageManager.PERMISSION_GRANTED ||
            ContextCompat.checkSelfPermission(
                this,
                Manifest.permission.ACCESS_COARSE_LOCATION,
            ) == PackageManager.PERMISSION_GRANTED

    private fun hasBluetoothPermission(): Boolean =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            ContextCompat.checkSelfPermission(
                this,
                Manifest.permission.BLUETOOTH_CONNECT,
            ) == PackageManager.PERMISSION_GRANTED
        } else {
            ContextCompat.checkSelfPermission(
                this,
                Manifest.permission.BLUETOOTH,
            ) == PackageManager.PERMISSION_GRANTED
        }

    @SuppressLint("MissingPermission")
    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopSelf()
            return START_NOT_STICKY
        }

        val hasLocation = hasLocationPermission()
        val hasBluetooth = hasBluetoothPermission()

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            var fgsType = 0
            if (hasLocation) {
                fgsType = fgsType or ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION
            }
            if (hasBluetooth) {
                fgsType = fgsType or ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE
            }
            if (fgsType == 0) {
                settings.recordingActive = false
                _running.value = false
                stopSelf()
                return START_NOT_STICKY
            }
            startForeground(NOTIF_ID, buildNotification(), fgsType)
        } else {
            startForeground(NOTIF_ID, buildNotification())
        }
        settings.recordingActive = true
        _running.value = true
        Obd2WidgetProvider.requestUpdate(applicationContext)

        sensorManager.getDefaultSensor(Sensor.TYPE_LINEAR_ACCELERATION)?.let { accel ->
            sensorManager.registerListener(this, accel, SensorManager.SENSOR_DELAY_GAME)
        }
        sensorManager.getDefaultSensor(Sensor.TYPE_PRESSURE)?.let { baro ->
            sensorManager.registerListener(this, baro, SensorManager.SENSOR_DELAY_NORMAL)
        }

        if (hasLocation) {
            runCatching {
                val req = LocationRequest.Builder(Priority.PRIORITY_HIGH_ACCURACY, 5000L)
                    .setMinUpdateIntervalMillis(2500L)
                    .build()
                fusedLocation.requestLocationUpdates(req, locationCallback, Looper.getMainLooper())
            }
        }

        flushJob?.cancel()
        flushJob = serviceScope.launch {
            while (isActive) {
                delay(5000L)
                val nowIso = Instant.now().toString()
                val nowMs = System.currentTimeMillis()
                val loc = latestLocation
                val gpsSpdMph = loc?.speed?.let { (it * 2.23694).coerceAtLeast(0.0) }

                // 1. Poll vLinker FD over Bluetooth Classic SPP (with auto-reconnect on engine-off stops)
                var obdPoll: LiveObdPoll? = null
                if (hasBluetooth) {
                    if (!vlinker.isConnected) {
                        vlinker.connectAndInit(settings.obdDeviceAddress)
                    }
                    if (vlinker.isConnected) {
                        val pollRes = vlinker.pollSnapshot()
                        if (pollRes.isSuccess) {
                            obdPoll = pollRes.getOrNull()
                        } else {
                            vlinker.disconnect()
                        }
                    }
                }

                val effectiveSpd = obdPoll?.speedMph ?: gpsSpdMph ?: 0.0
                val sample = aggregator.flush(
                    timestampIso = nowIso,
                    activityType = null,
                    activityConfidence = null,
                    tripCategory = settings.tripCategory,
                    shiftModeActive = settings.shiftModeActive,
                    lat = loc?.latitude,
                    lon = loc?.longitude,
                    speedMph = effectiveSpd,
                )
                store.enqueueSample(sample)

                if (obdPoll?.fuelPct != null) {
                    val reading = TelemetryReadingDto(
                        timestamp = nowIso,
                        fuelPct = obdPoll.fuelPct,
                        lat = loc?.latitude ?: 0.0,
                        lon = loc?.longitude ?: 0.0,
                        bearing = if (loc != null && loc.hasBearing()) loc.bearing.toDouble() else null,
                        speedMph = effectiveSpd,
                        source = "vlinker_fd_v2",
                        rawPid = obdPoll.rawPid,
                        mafGps = obdPoll.mafGps,
                        commandedLambda = obdPoll.commandedLambda,
                        stftPct = obdPoll.stftPct,
                        ltftPct = obdPoll.ltftPct,
                        fuelRateLph = obdPoll.fuelRateLph,
                        rpm = obdPoll.rpm,
                        engineLoadPct = obdPoll.engineLoadPct,
                        coolantTempC = obdPoll.coolantTempC,
                        intakeAirTempC = obdPoll.intakeAirTempC,
                        ambientTempC = obdPoll.ambientTempC,
                        throttlePct = obdPoll.throttlePct,
                        runTimeSec = obdPoll.runTimeSec,
                        distSinceClearKm = obdPoll.distSinceClearKm,
                        odometerKm = obdPoll.odometerKm,
                        controlModuleV = obdPoll.controlModuleV,
                        gpsAltitudeM = if (loc != null && loc.hasAltitude()) loc.altitude else null,
                        gpsAccuracyM = if (loc != null && loc.hasAccuracy()) loc.accuracy.toDouble() else null,
                    )
                    store.enqueueTelemetry(reading)

                    // Live 15s ping to Windows server for real-time ntfy alerts (only once GPS lock exists)
                    if (loc != null && tickCount % 3 == 0) {
                        val liveRes = transport.postLiveTelemetry(reading)
                        if (liveRes.isSuccess) {
                            lastServerSuccessMs = nowMs
                        }
                    }

                    // Local offline safety fallback if Windows PC unreachable > 5 minutes
                    val alerts = safetyMonitor.evaluate(
                        nowMs = nowMs,
                        lastServerSuccessMs = lastServerSuccessMs,
                        fuelPct = reading.fuelPct,
                        coolantTempC = reading.coolantTempC,
                    )
                    alerts.forEachIndexed { idx, alert ->
                        fireSafetyNotification(ALERT_NOTIF_BASE_ID + idx, alert.title, alert.message)
                    }
                }
                if (tickCount > 0 && tickCount % 60 == 0) {
                    SyncWorker.enqueueWhenConnected(
                        this@SensorRecorderService,
                        settings.wifiOnlyBatchSync,
                    )
                }
                tickCount += 1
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
        vlinker.disconnect()
        sensorManager.unregisterListener(this)
        runCatching { fusedLocation.removeLocationUpdates(locationCallback) }
        settings.recordingActive = false
        _running.value = false
        Obd2WidgetProvider.requestUpdate(applicationContext)
        SyncWorker.enqueueNow(this)
        serviceScope.cancel()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun ensureChannels() {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.createNotificationChannel(
            NotificationChannel(
                CHANNEL_ID,
                "Telemetry & OBD Capture",
                NotificationManager.IMPORTANCE_LOW,
            )
        )
        nm.createNotificationChannel(
            NotificationChannel(
                ALERT_CHANNEL_ID,
                "Offline Vehicle Safety Alerts",
                NotificationManager.IMPORTANCE_HIGH,
            )
        )
    }

    private fun fireSafetyNotification(id: Int, title: String, message: String) {
        if (AndroidAutoBannerNotifier.postSafetyBanner(this, id, title, message)) {
            return
        }
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val notif = NotificationCompat.Builder(this, ALERT_CHANNEL_ID)
            .setContentTitle(title)
            .setContentText(message)
            .setSmallIcon(android.R.drawable.ic_dialog_alert)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .build()
        nm.notify(id, notif)
    }

    private fun buildNotification(): Notification =
        NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("obd2 spyware")
            .setContentText(
                if (settings.shiftModeActive) "Recording Uber Eats Shift + vLinker FD"
                else "Recording Personal Drive + vLinker FD"
            )
            .setSmallIcon(android.R.drawable.ic_menu_compass)
            .setOngoing(true)
            .build()

    companion object {
        const val ACTION_START = "com.obd2spyware.app.START_CAPTURE"
        const val ACTION_STOP = "com.obd2spyware.app.STOP_CAPTURE"
        private const val CHANNEL_ID = "companion_capture_v2"
        private const val ALERT_CHANNEL_ID = "offline_safety_v2"
        private const val NOTIF_ID = 4101
        private const val ALERT_NOTIF_BASE_ID = 4400

        private val _running = MutableStateFlow(false)
        val running: StateFlow<Boolean> = _running.asStateFlow()
    }
}
