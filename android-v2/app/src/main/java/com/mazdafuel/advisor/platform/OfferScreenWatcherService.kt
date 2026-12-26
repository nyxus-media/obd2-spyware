package com.mazdafuel.advisor.platform

import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.Bitmap
import android.graphics.PixelFormat
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import androidx.core.content.IntentCompat
import com.google.mlkit.vision.common.InputImage
import com.google.mlkit.vision.text.TextRecognition
import com.google.mlkit.vision.text.TextRecognizer
import com.google.mlkit.vision.text.latin.TextRecognizerOptions
import com.mazdafuel.advisor.core.OfferFrameDecision
import com.mazdafuel.advisor.core.OfferFrameGate
import com.mazdafuel.advisor.core.OfferScreenProcessor
import kotlin.coroutines.resume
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
import kotlinx.coroutines.suspendCancellableCoroutine

class OfferScreenWatcherService : Service() {
    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private var watchJob: Job? = null

    private var handlerThread: HandlerThread? = null
    private var mediaProjection: MediaProjection? = null
    private var virtualDisplay: VirtualDisplay? = null
    private var imageReader: ImageReader? = null
    private var textRecognizer: TextRecognizer? = null
    @Volatile
    private var userStopped = false

    private val projectionCallback = object : MediaProjection.Callback() {
        override fun onStop() {
            if (!userStopped) {
                AndroidAutoBannerNotifier.postWatcherStoppedBanner(applicationContext)
            }
            stopSelf()
        }
    }

    override fun onCreate() {
        super.onCreate()
        ensureChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            userStopped = true
            stopSelf()
            return START_NOT_STICKY
        }

        val notification = buildNotification()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(
                NOTIF_ID,
                notification,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION,
            )
        } else {
            startForeground(NOTIF_ID, notification)
        }

        val resultCode = intent?.getIntExtra(EXTRA_RESULT_CODE, Activity.RESULT_CANCELED)
            ?: Activity.RESULT_CANCELED
        val data = intent?.let { IntentCompat.getParcelableExtra(it, EXTRA_DATA, Intent::class.java) }
        if (resultCode != Activity.RESULT_OK || data == null) {
            stopSelf()
            return START_NOT_STICKY
        }

        val mpm = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        val projection = runCatching { mpm.getMediaProjection(resultCode, data) }.getOrNull()
        if (projection == null) {
            stopSelf()
            return START_NOT_STICKY
        }

        cleanupCaptureResources()
        userStopped = false
        AndroidAutoBannerNotifier.cancelWatcherStoppedBanner(applicationContext)
        mediaProjection = projection
        val thread = HandlerThread("OfferScreenWatcher").apply { start() }
        handlerThread = thread
        val handler = Handler(thread.looper)
        projection.registerCallback(projectionCallback, handler)

        val dm = resources.displayMetrics
        val scale = if (dm.widthPixels > MAX_CAPTURE_WIDTH) {
            MAX_CAPTURE_WIDTH.toFloat() / dm.widthPixels.toFloat()
        } else {
            1.0f
        }
        val capWidth = (dm.widthPixels * scale).toInt().coerceAtLeast(360)
        val capHeight = (dm.heightPixels * scale).toInt().coerceAtLeast(640)

        val reader = ImageReader.newInstance(capWidth, capHeight, PixelFormat.RGBA_8888, 2)
        imageReader = reader
        virtualDisplay = projection.createVirtualDisplay(
            "MazdaOfferWatcher",
            capWidth,
            capHeight,
            dm.densityDpi,
            DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR,
            reader.surface,
            null,
            handler,
        )

        val recognizer = TextRecognition.getClient(TextRecognizerOptions.DEFAULT_OPTIONS)
        textRecognizer = recognizer
        val appSettings = AppSettingsStore(applicationContext)
        val processor = OfferScreenProcessor(
            geocoder = AndroidDropoffGeocoder(applicationContext),
            remoteEvaluator = OkHttpApiTransport(appSettings),
        )
        val store = RoomPendingSyncStore(AppDatabase.getInstance(applicationContext))
        val powerManager = getSystemService(Context.POWER_SERVICE) as PowerManager

        _running.value = true
        Obd2WidgetProvider.requestUpdate(applicationContext)
        watchJob = serviceScope.launch {
            while (isActive) {
                val policy = OfferFrameGate.thermalPolicyFor(powerManager.currentThermalStatus)
                delay(policy.pollDelayMs)
                if (!policy.allowOcr || !powerManager.isInteractive) continue
                val cropped = acquireCroppedOfferBitmap(reader, capWidth, capHeight) ?: continue
                try {
                    val samples = sampleActionButtonBand(cropped)
                    val recentRequestNotif = (System.currentTimeMillis() - UberNotificationListenerService.lastUberRequestAtMs.get()) < 15_000L
                    if (!OfferFrameGate.hasActionButtonPixels(samples) && !recentRequestNotif) {
                        continue
                    }
                    val lines = recognizeLines(recognizer, cropped)
                    if (lines.isNotEmpty()) {
                        when (val decision = processor.processOcrFrame(lines, System.currentTimeMillis())) {
                            is OfferFrameDecision.Alert -> {
                                AndroidAutoBannerNotifier.postOfferBanner(applicationContext, decision.eval)
                                store.enqueueOfferCapture(decision.capture)
                                SyncWorker.enqueueWhenConnected(
                                    applicationContext,
                                    appSettings.wifiOnlyBatchSync,
                                )
                            }
                            OfferFrameDecision.Ignored -> Unit
                        }
                    }
                } finally {
                    cropped.recycle()
                }
            }
        }

        return START_NOT_STICKY
    }

    private fun acquireCroppedOfferBitmap(
        reader: ImageReader,
        capWidth: Int,
        capHeight: Int,
    ): Bitmap? {
        val image = runCatching { reader.acquireLatestImage() }.getOrNull() ?: return null
        var fullBitmap: Bitmap? = null
        return try {
            val plane = image.planes.firstOrNull() ?: return null
            val buffer = plane.buffer
            buffer.rewind()
            val pixelStride = plane.pixelStride
            val rowStride = plane.rowStride
            val rowPadding = (rowStride - pixelStride * capWidth).coerceAtLeast(0)
            val paddedWidth = capWidth + (if (pixelStride > 0) rowPadding / pixelStride else 0)

            fullBitmap = Bitmap.createBitmap(paddedWidth, capHeight, Bitmap.Config.ARGB_8888)
            fullBitmap.copyPixelsFromBuffer(buffer)

            val cropTop = (capHeight * 0.35f).toInt().coerceIn(0, capHeight - 1)
            val cropHeight = (capHeight - cropTop).coerceAtLeast(1)
            Bitmap.createBitmap(fullBitmap, 0, cropTop, capWidth.coerceAtMost(paddedWidth), cropHeight)
        } catch (_: Throwable) {
            null
        } finally {
            fullBitmap?.recycle()
            image.close()
        }
    }

    private fun sampleActionButtonBand(bitmap: Bitmap): IntArray {
        val w = bitmap.width
        val h = bitmap.height
        if (w <= 0 || h <= 0) return IntArray(0)
        val yFracs = floatArrayOf(0.72f, 0.80f, 0.88f)
        val cols = 8
        val out = IntArray(yFracs.size * cols)
        var idx = 0
        for (yf in yFracs) {
            val y = (h * yf).toInt().coerceIn(0, h - 1)
            for (c in 0 until cols) {
                val xf = 0.15f + (0.70f * c / (cols - 1))
                val x = (w * xf).toInt().coerceIn(0, w - 1)
                out[idx++] = bitmap.getPixel(x, y)
            }
        }
        return out
    }

    private suspend fun recognizeLines(
        recognizer: TextRecognizer,
        bitmap: Bitmap,
    ): List<String> = suspendCancellableCoroutine { cont ->
        val input = InputImage.fromBitmap(bitmap, 0)
        recognizer.process(input)
            .addOnSuccessListener { visionText ->
                if (cont.isActive) {
                    val lines = visionText.textBlocks.flatMap { block -> block.lines.map { it.text } }
                    cont.resume(lines)
                }
            }
            .addOnFailureListener {
                if (cont.isActive) cont.resume(emptyList())
            }
    }

    private fun cleanupCaptureResources() {
        watchJob?.cancel()
        watchJob = null
        runCatching { virtualDisplay?.release() }
        virtualDisplay = null
        runCatching { imageReader?.close() }
        imageReader = null
        runCatching { mediaProjection?.unregisterCallback(projectionCallback) }
        runCatching { mediaProjection?.stop() }
        mediaProjection = null
        runCatching { textRecognizer?.close() }
        textRecognizer = null
        runCatching { handlerThread?.quitSafely() }
        handlerThread = null
    }

    override fun onDestroy() {
        userStopped = true
        _running.value = false
        Obd2WidgetProvider.requestUpdate(applicationContext)
        cleanupCaptureResources()
        serviceScope.cancel()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun ensureChannel() {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (nm.getNotificationChannel(CHANNEL_ID) == null) {
            val ch = NotificationChannel(
                CHANNEL_ID,
                "Offer Screen Watcher",
                NotificationManager.IMPORTANCE_LOW,
            )
            nm.createNotificationChannel(ch)
        }
    }

    private fun buildNotification(): Notification {
        val stopIntent = stopIntent(this)
        val stopPending = PendingIntent.getService(
            this,
            NOTIF_ID,
            stopIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_menu_view)
            .setContentTitle("Offer Screen Watcher active")
            .setContentText("Reading Uber offers on-device for Central Park $/mi alerts")
            .setOngoing(true)
            .addAction(android.R.drawable.ic_media_pause, "Stop", stopPending)
            .build()
    }

    companion object {
        private const val CHANNEL_ID = "offer_screen_watcher_v1"
        private const val NOTIF_ID = 4102
        private const val ACTION_START = "com.mazdafuel.advisor.ACTION_START_OFFER_WATCHER"
        private const val ACTION_STOP = "com.mazdafuel.advisor.ACTION_STOP_OFFER_WATCHER"
        private const val EXTRA_RESULT_CODE = "extra_result_code"
        private const val EXTRA_DATA = "extra_data"
        private const val MAX_CAPTURE_WIDTH = 720

        private val _running = MutableStateFlow(false)
        val running: StateFlow<Boolean> = _running.asStateFlow()

        fun startIntent(context: Context, resultCode: Int, data: Intent): Intent =
            Intent(context, OfferScreenWatcherService::class.java)
                .setAction(ACTION_START)
                .putExtra(EXTRA_RESULT_CODE, resultCode)
                .putExtra(EXTRA_DATA, data)

        fun stopIntent(context: Context): Intent =
            Intent(context, OfferScreenWatcherService::class.java)
                .setAction(ACTION_STOP)
    }
}
