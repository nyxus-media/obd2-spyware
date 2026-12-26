package com.mazdafuel.advisor.ui

import android.app.Application
import android.content.Intent
import android.net.Uri
import androidx.core.content.ContextCompat
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.mazdafuel.advisor.core.BannerChannelHealth
import com.mazdafuel.advisor.core.BluetoothDevicePickerState
import com.mazdafuel.advisor.core.DashboardResponse
import com.mazdafuel.advisor.core.EfficiencyResponse
import com.mazdafuel.advisor.core.HealthResponse
import com.mazdafuel.advisor.core.ObdSnapshot
import com.mazdafuel.advisor.core.OverviewResponse
import com.mazdafuel.advisor.core.PidProbeResult
import com.mazdafuel.advisor.core.RefuelDraft
import com.mazdafuel.advisor.core.RefuelDraftCache
import com.mazdafuel.advisor.core.RefuelEntryResponseDto
import com.mazdafuel.advisor.core.RefuelSubmissionCoordinator
import com.mazdafuel.advisor.core.RefuelSubmitOutcome
import com.mazdafuel.advisor.core.RefuelSummaryCoordinator
import com.mazdafuel.advisor.core.RefuelSummaryResponseDto
import com.mazdafuel.advisor.core.SyncRepository
import com.mazdafuel.advisor.core.TripCategory
import com.mazdafuel.advisor.core.TripDetailResponse
import com.mazdafuel.advisor.core.TripsResponse
import com.mazdafuel.advisor.platform.AndroidAutoBannerNotifier
import com.mazdafuel.advisor.platform.Obd2WidgetProvider
import com.mazdafuel.advisor.platform.OfferScreenWatcherService
import com.mazdafuel.advisor.platform.AppDatabase
import com.mazdafuel.advisor.platform.AppSettingsStore
import com.mazdafuel.advisor.platform.OkHttpApiTransport
import com.mazdafuel.advisor.platform.PairedObdDevice
import com.mazdafuel.advisor.platform.RoomPendingSyncStore
import com.mazdafuel.advisor.platform.SensorRecorderService
import com.mazdafuel.advisor.platform.SyncWorker
import com.mazdafuel.advisor.platform.VlinkerFdBluetoothAdapter
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

data class MainUiState(
    val serverBaseUrl: String = "",
    val apiKey: String = "",
    val wifiOnlyBatchSync: Boolean = false,
    val shiftModeActive: Boolean = false,
    val tripCategory: TripCategory = TripCategory.PERSONAL_ERRAND,
    val recordingActive: Boolean = false,
    val pendingQueueCount: Int = 0,
    val overview: OverviewResponse? = null,
    val obdSnapshot: ObdSnapshot? = null,
    val trips: TripsResponse? = null,
    val selectedCategoryFilter: TripCategory? = null,
    val selectedTripDetail: TripDetailResponse? = null,
    val efficiency: EfficiencyResponse? = null,
    val health: HealthResponse? = null,
    val isLoading: Boolean = false,
    val obdDeviceName: String = "",
    val obdDeviceAddress: String = "",
    val pairedObdDevices: List<PairedObdDevice> = emptyList(),
    val obdDeviceListExpanded: Boolean = true,
    val pidProbeResults: List<PidProbeResult> = emptyList(),
    val isProbingPids: Boolean = false,
    val dashboard: DashboardResponse? = null,
    val isSyncingSheet: Boolean = false,
    val refuelSummary: RefuelSummaryResponseDto? = null,
    val lastSubmittedRefuel: RefuelEntryResponseDto? = null,
    val isSubmittingRefuel: Boolean = false,
    val refuelDraft: RefuelDraft = RefuelDraft(),
    val refuelValidationError: String? = null,
    val mirrorNtfyToAndroidAuto: Boolean = true,
    val mirrorNtfyOnlyInCar: Boolean = true,
    val offerScreenWatcherActive: Boolean = false,
    val bannerChannelHealth: BannerChannelHealth? = null,
)

class MainViewModel(application: Application) : AndroidViewModel(application) {
    private val ctx = application.applicationContext
    private val settings = AppSettingsStore(ctx)
    private val store = RoomPendingSyncStore(AppDatabase.getInstance(ctx))
    private val transport = OkHttpApiTransport(settings)
    private val syncRepo = SyncRepository(store, transport)
    private val vlinker = VlinkerFdBluetoothAdapter(ctx)
    private val refuelDraftCache = RefuelDraftCache(settings.asRefuelDraftStorage())
    private val refuelSubmitter = RefuelSubmissionCoordinator(
        transport = transport,
        enqueueOffline = { store.enqueueRefuel(it) },
        draftCache = refuelDraftCache,
    )
    private val refuelSummaryCoordinator = RefuelSummaryCoordinator(
        syncRepository = syncRepo,
        transport = transport,
    )

    private val _ui = MutableStateFlow(
        MainUiState(
            serverBaseUrl = settings.serverBaseUrl,
            apiKey = settings.apiKey,
            wifiOnlyBatchSync = settings.wifiOnlyBatchSync,
            shiftModeActive = settings.shiftModeActive,
            tripCategory = settings.tripCategory,
            recordingActive = SensorRecorderService.running.value,
            obdDeviceName = settings.obdDeviceName,
            obdDeviceAddress = settings.obdDeviceAddress,
            obdDeviceListExpanded = BluetoothDevicePickerState.initial(settings.obdDeviceAddress).isExpanded,
            refuelDraft = refuelDraftCache.load(),
            mirrorNtfyToAndroidAuto = settings.mirrorNtfyToAndroidAuto,
            mirrorNtfyOnlyInCar = settings.mirrorNtfyOnlyInCar,
        )
    )
    val ui: StateFlow<MainUiState> = _ui.asStateFlow()

    private val _toasts = MutableSharedFlow<String>(extraBufferCapacity = 8)
    val toasts: SharedFlow<String> = _toasts.asSharedFlow()

    private fun toast(msg: String) {
        _toasts.tryEmit(msg)
    }

    init {
        viewModelScope.launch {
            store.observePendingCount().collect { count ->
                _ui.update { it.copy(pendingQueueCount = count) }
            }
        }
        viewModelScope.launch {
            OfferScreenWatcherService.running.collect { active ->
                _ui.update { it.copy(offerScreenWatcherActive = active) }
            }
        }
        viewModelScope.launch {
            SensorRecorderService.running.collect { active ->
                _ui.update { it.copy(recordingActive = active) }
            }
        }
        refreshAll()
        refreshPairedObdDevices()
        refreshBannerChannelHealth()
    }

    fun refreshBannerChannelHealth() {
        val health = AndroidAutoBannerNotifier.inspectChannelHealth(ctx)
        _ui.update { it.copy(bannerChannelHealth = health) }
    }

    fun refreshSettingsFromStore() {
        _ui.update {
            it.copy(
                shiftModeActive = settings.shiftModeActive,
                tripCategory = settings.tripCategory,
            )
        }
    }

    fun refreshPairedObdDevices(expandList: Boolean = false) {
        val devices = vlinker.listPairedDevices()
        if (settings.obdDeviceAddress.isBlank()) {
            val auto = devices.firstOrNull { it.name.contains("vlinker", ignoreCase = true) }
            if (auto != null) {
                settings.obdDeviceAddress = auto.address
                settings.obdDeviceName = auto.name
            }
        }
        _ui.update {
            val nextExpanded = if (expandList) {
                BluetoothDevicePickerState(it.obdDeviceListExpanded).onScanPaired().isExpanded
            } else {
                BluetoothDevicePickerState.initial(settings.obdDeviceAddress).isExpanded
            }
            it.copy(
                pairedObdDevices = devices,
                obdDeviceAddress = settings.obdDeviceAddress,
                obdDeviceName = settings.obdDeviceName,
                obdDeviceListExpanded = nextExpanded,
            )
        }
    }

    fun toggleObdDeviceListExpanded() {
        _ui.update {
            it.copy(
                obdDeviceListExpanded = BluetoothDevicePickerState(it.obdDeviceListExpanded).onToggle().isExpanded,
            )
        }
    }

    fun selectObdDevice(device: PairedObdDevice) {
        settings.obdDeviceAddress = device.address
        settings.obdDeviceName = device.name
        _ui.update {
            it.copy(
                obdDeviceAddress = device.address,
                obdDeviceName = device.name,
                obdDeviceListExpanded = BluetoothDevicePickerState(it.obdDeviceListExpanded).onSelectDevice().isExpanded,
            )
        }
        toast("Selected OBD adapter: ${device.name}")
    }

    fun probeMazda3Pids() {
        viewModelScope.launch {
            _ui.update { it.copy(isProbingPids = true) }
            toast("Probing 2024 Mazda3 PIDs on vLinker FD...")
            val res = vlinker.probeMazda3Pids(settings.obdDeviceAddress)
            vlinker.disconnect()
            res.fold(
                onSuccess = { list ->
                    val supportedCount = list.count { it.supported }
                    _ui.update { it.copy(isProbingPids = false, pidProbeResults = list) }
                    toast("Probe complete: $supportedCount/${list.size} PIDs supported")
                },
                onFailure = { err ->
                    _ui.update { it.copy(isProbingPids = false) }
                    toast("OBD probe failed: ${err.message ?: err.javaClass.simpleName}")
                },
            )
        }
    }

    fun setShiftMode(active: Boolean) {
        settings.shiftModeActive = active
        val nextCategory = if (active) TripCategory.UBER_EATS_SHIFT else TripCategory.PERSONAL_ERRAND
        settings.tripCategory = nextCategory
        _ui.update { it.copy(shiftModeActive = active, tripCategory = nextCategory) }
        Obd2WidgetProvider.requestUpdate(ctx)
    }

    fun setTripCategory(category: TripCategory) {
        settings.tripCategory = category
        val shift = category == TripCategory.UBER_EATS_SHIFT
        settings.shiftModeActive = shift
        _ui.update { it.copy(tripCategory = category, shiftModeActive = shift) }
        Obd2WidgetProvider.requestUpdate(ctx)
    }

    fun toggleRecording() {
        val intent = Intent(ctx, SensorRecorderService::class.java)
        if (_ui.value.recordingActive) {
            intent.action = SensorRecorderService.ACTION_STOP
            ctx.startService(intent)
            _ui.update { it.copy(recordingActive = false) }
            toast("Capture stopped; auto-syncing...")
        } else {
            intent.action = SensorRecorderService.ACTION_START
            ContextCompat.startForegroundService(ctx, intent)
            _ui.update { it.copy(recordingActive = true) }
            toast("Recording 5s sensors & GPS")
        }
    }

    fun updateServerConfig(baseUrl: String, apiKey: String, wifiOnly: Boolean) {
        settings.serverBaseUrl = baseUrl
        settings.apiKey = apiKey
        settings.wifiOnlyBatchSync = wifiOnly
        _ui.update {
            it.copy(
                serverBaseUrl = settings.serverBaseUrl,
                apiKey = settings.apiKey,
                wifiOnlyBatchSync = settings.wifiOnlyBatchSync,
            )
        }
        toast("Saved. Connecting to ${settings.serverBaseUrl}...")
        refreshAll(reportConnectionStatus = true)
    }

    fun syncNow() {
        viewModelScope.launch {
            val res = syncRepo.flushPending(
                isOnWifi = SyncWorker.isOnWifi(ctx),
                wifiOnlyEnabled = settings.wifiOnlyBatchSync,
            )
            val msg = when {
                res.deferredForWifi -> "Deferred: Wi-Fi only batch sync is enabled"
                res.hadError -> "Sync deferred (PC unreachable): ${res.errorMessage}"
                res.uploadedCount > 0 -> "Synced ${res.uploadedCount} items"
                else -> "Queue is up to date"
            }
            _ui.update { it.copy(pendingQueueCount = res.remainingCount) }
            toast(msg)
            refreshAll()
        }
    }

    fun refreshAll(reportConnectionStatus: Boolean = false) {
        viewModelScope.launch {
            val pending = store.countPending()
            _ui.update { it.copy(pendingQueueCount = pending, isLoading = true) }

            val ovResult = transport.getOverview()
            if (ovResult.isFailure) {
                val err = ovResult.exceptionOrNull()
                _ui.update { it.copy(isLoading = false) }
                if (reportConnectionStatus || _ui.value.overview == null) {
                    toast("Connection failed: ${err?.message ?: err?.javaClass?.simpleName ?: "Unknown error"}")
                }
                return@launch
            }

            val ov = ovResult.getOrNull()
            val obd = ov?.let(ObdSnapshot::fromOverview)
            val hl = transport.getHealth(days = 30).getOrNull()
            val dash = transport.getDashboard(days = 30).getOrNull()
            val refuelSum = transport.getRefuelSummary().getOrNull()

            _ui.update {
                it.copy(
                    overview = ov ?: it.overview,
                    obdSnapshot = obd ?: it.obdSnapshot,
                    health = hl ?: it.health,
                    dashboard = dash ?: it.dashboard,
                    refuelSummary = refuelSum ?: it.refuelSummary,
                    isLoading = false,
                )
            }
            if (reportConnectionStatus) {
                toast("Connected to ${settings.serverBaseUrl}")
            }
        }
    }

    fun loadDashboard(days: Int = 30) {
        _ui.update { it.copy(isLoading = true) }
        viewModelScope.launch {
            val res = transport.getDashboard(days = days)
            res.fold(
                onSuccess = { dash ->
                    _ui.update { it.copy(dashboard = dash, isLoading = false) }
                },
                onFailure = { err ->
                    _ui.update { it.copy(isLoading = false) }
                    toast("Dashboard load failed: ${err.message ?: err.javaClass.simpleName}")
                },
            )
        }
    }

    fun syncObdSheets() {
        viewModelScope.launch {
            _ui.update { it.copy(isSyncingSheet = true) }
            val res = transport.syncSheets(days = 90)
            res.fold(
                onSuccess = { ack ->
                    _ui.update { it.copy(isSyncingSheet = false) }
                    if (ack.synced) {
                        toast("Synced ${ack.tripsSynced} trips to Google Sheets")
                        loadDashboard()
                    } else {
                        toast("Google Sheets not configured on server")
                    }
                },
                onFailure = { err ->
                    _ui.update { it.copy(isSyncingSheet = false) }
                    toast("Sheet sync failed: ${err.message ?: err.javaClass.simpleName}")
                },
            )
        }
    }

    fun loadRefuelSummary() {
        viewModelScope.launch {
            val outcome = refuelSummaryCoordinator.loadSummary(isOnWifi = SyncWorker.isOnWifi(ctx))
            _ui.update { it.copy(pendingQueueCount = outcome.remainingPendingCount) }
            outcome.summaryResult.onSuccess { summary ->
                _ui.update { it.copy(refuelSummary = summary) }
            }
        }
    }

    fun updateRefuelDraft(transform: (RefuelDraft) -> RefuelDraft) {
        val next = transform(_ui.value.refuelDraft)
        refuelDraftCache.save(next)
        _ui.update {
            it.copy(
                refuelDraft = next,
                refuelValidationError = null,
            )
        }
    }

    fun submitRefuel() {
        viewModelScope.launch {
            _ui.update {
                it.copy(
                    isSubmittingRefuel = true,
                    refuelValidationError = null,
                )
            }
            when (val outcome = refuelSubmitter.submit(_ui.value.refuelDraft)) {
                is RefuelSubmitOutcome.ValidationFailed -> {
                    _ui.update {
                        it.copy(
                            isSubmittingRefuel = false,
                            refuelValidationError = outcome.errorMessage,
                        )
                    }
                }
                is RefuelSubmitOutcome.SubmittedOnline -> {
                    val ack = outcome.response
                    _ui.update {
                        it.copy(
                            isSubmittingRefuel = false,
                            lastSubmittedRefuel = ack,
                            refuelDraft = outcome.resetDraft,
                            refuelValidationError = null,
                        )
                    }
                    val msg = if (ack.syncedToSheets) {
                        "Fill-up saved & synced to sheet ($${"%.2f".format(ack.totalCostUsd)})"
                    } else {
                        "Saved to SQLite ($${"%.2f".format(ack.totalCostUsd)}; Sheets not configured)"
                    }
                    toast(msg)
                    loadRefuelSummary()
                    loadDashboard()
                }
                is RefuelSubmitOutcome.QueuedOffline -> {
                    SyncWorker.enqueueWhenConnected(ctx, settings.wifiOnlyBatchSync)
                    _ui.update {
                        it.copy(
                            isSubmittingRefuel = false,
                            refuelDraft = outcome.resetDraft,
                            refuelValidationError = null,
                        )
                    }
                    toast("PC unreachable: fill-up queued for sync")
                }
            }
        }
    }

    fun filterTrips(category: TripCategory?) {
        _ui.update { it.copy(selectedCategoryFilter = category) }
        viewModelScope.launch {
            val catStr = when (category) {
                TripCategory.UBER_EATS_SHIFT -> "uber_eats_shift"
                TripCategory.PERSONAL_ERRAND -> "personal_errand"
                TripCategory.ROAD_TRIP -> "road_trip"
                TripCategory.COMMUTE -> "commute"
                null -> null
            }
            val tr = transport.getTrips(days = 30, category = catStr).getOrNull()
            _ui.update { it.copy(trips = tr ?: it.trips) }
        }
    }

    fun openTripDetail(startUtc: String) {
        viewModelScope.launch {
            val detail = transport.getTripDetail(startUtc).getOrNull()
            _ui.update { it.copy(selectedTripDetail = detail) }
        }
    }

    fun closeTripDetail() {
        _ui.update { it.copy(selectedTripDetail = null) }
    }

    fun uploadTimelineUri(uri: Uri) {
        viewModelScope.launch {
            _ui.update { it.copy(isLoading = true) }
            toast("Compressing & uploading Timeline.json...")
            val res = transport.postTimelineStreamGzip {
                ctx.contentResolver.openInputStream(uri)
                    ?: error("Could not open selected Timeline.json")
            }
            res.fold(
                onSuccess = { ack ->
                    _ui.update { it.copy(isLoading = false) }
                    toast("Timeline imported: ${ack.inserted} new, ${ack.updated} updated, ${ack.skippedUnchanged} unchanged")
                    refreshAll()
                },
                onFailure = { err ->
                    _ui.update { it.copy(isLoading = false) }
                    toast("Timeline upload failed: ${err.message ?: err.javaClass.simpleName}")
                },
            )
        }
    }

    fun setMirrorNtfyToAndroidAuto(enabled: Boolean) {
        settings.mirrorNtfyToAndroidAuto = enabled
        _ui.update { it.copy(mirrorNtfyToAndroidAuto = enabled) }
        toast(if (enabled) "ntfy -> Android Auto mirroring enabled" else "ntfy -> Android Auto mirroring paused")
    }

    fun setMirrorNtfyOnlyInCar(enabled: Boolean) {
        settings.mirrorNtfyOnlyInCar = enabled
        _ui.update { it.copy(mirrorNtfyOnlyInCar = enabled) }
        toast(if (enabled) "ntfy mirroring limited to Android Auto" else "ntfy mirroring active everywhere")
    }

    fun sendTestAndroidAutoBanner() {
        refreshBannerChannelHealth()
        val posted = AndroidAutoBannerNotifier.postTestBanner(ctx)
        if (!posted) {
            toast("Notification permission required to post Android Auto banner")
        } else if (_ui.value.bannerChannelHealth?.offerChannel?.isHealthy == false) {
            toast("Banner posted, but Pop on screen is OFF for Offer Advisor channel")
        } else {
            toast("Sent Android Auto MessagingStyle test banner")
        }
    }

    fun startOfferScreenWatcher(resultCode: Int, data: Intent) {
        ContextCompat.startForegroundService(ctx, OfferScreenWatcherService.startIntent(ctx, resultCode, data))
        toast("Offer Screen Watcher (OCR) started")
    }

    fun stopOfferScreenWatcher() {
        ctx.stopService(Intent(ctx, OfferScreenWatcherService::class.java))
        toast("Offer Screen Watcher stopped")
    }
}
