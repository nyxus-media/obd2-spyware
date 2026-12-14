package com.mazdafuel.advisor.ui

import android.app.Application
import android.content.Intent
import android.net.Uri
import androidx.core.content.ContextCompat
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.mazdafuel.advisor.core.EfficiencyResponse
import com.mazdafuel.advisor.core.HealthResponse
import com.mazdafuel.advisor.core.ObdSnapshot
import com.mazdafuel.advisor.core.OverviewResponse
import com.mazdafuel.advisor.core.PassiveCompanionObdAdapter
import com.mazdafuel.advisor.core.SyncRepository
import com.mazdafuel.advisor.core.TripCategory
import com.mazdafuel.advisor.core.TripDetailResponse
import com.mazdafuel.advisor.core.TripsResponse
import com.mazdafuel.advisor.platform.AppDatabase
import com.mazdafuel.advisor.platform.AppSettingsStore
import com.mazdafuel.advisor.platform.OkHttpApiTransport
import com.mazdafuel.advisor.platform.RoomPendingSyncStore
import com.mazdafuel.advisor.platform.SensorRecorderService
import com.mazdafuel.advisor.platform.SyncWorker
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
)

class MainViewModel(application: Application) : AndroidViewModel(application) {
    private val ctx = application.applicationContext
    private val settings = AppSettingsStore(ctx)
    private val store = RoomPendingSyncStore(AppDatabase.getInstance(ctx))
    private val transport = OkHttpApiTransport(settings)
    private val obdSource = PassiveCompanionObdAdapter(transport)
    private val syncRepo = SyncRepository(store, transport)

    private val _ui = MutableStateFlow(
        MainUiState(
            serverBaseUrl = settings.serverBaseUrl,
            apiKey = settings.apiKey,
            wifiOnlyBatchSync = settings.wifiOnlyBatchSync,
            shiftModeActive = settings.shiftModeActive,
            tripCategory = settings.tripCategory,
            recordingActive = settings.recordingActive,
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
        refreshAll()
    }

    fun setShiftMode(active: Boolean) {
        settings.shiftModeActive = active
        val nextCategory = if (active) TripCategory.UBER_EATS_SHIFT else TripCategory.PERSONAL_ERRAND
        settings.tripCategory = nextCategory
        _ui.update { it.copy(shiftModeActive = active, tripCategory = nextCategory) }
    }

    fun setTripCategory(category: TripCategory) {
        settings.tripCategory = category
        val shift = category == TripCategory.UBER_EATS_SHIFT
        settings.shiftModeActive = shift
        _ui.update { it.copy(tripCategory = category, shiftModeActive = shift) }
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
            val obd = obdSource.getLatestSnapshot().getOrNull()
            val catFilter = _ui.value.selectedCategoryFilter?.name?.lowercase()
            val tr = transport.getTrips(days = 30, category = catFilter).getOrNull()
            val eff = transport.getEfficiency(days = 30).getOrNull()
            val hl = transport.getHealth(days = 30).getOrNull()

            _ui.update {
                it.copy(
                    overview = ov ?: it.overview,
                    obdSnapshot = obd ?: it.obdSnapshot,
                    trips = tr ?: it.trips,
                    efficiency = eff ?: it.efficiency,
                    health = hl ?: it.health,
                    isLoading = false,
                )
            }
            if (reportConnectionStatus) {
                toast("Connected to ${settings.serverBaseUrl}")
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
}
