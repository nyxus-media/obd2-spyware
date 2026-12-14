package com.mazdafuel.advisor.core

import java.io.InputStream

interface PendingSyncStore {
    suspend fun getPendingSamples(limit: Int = 500): List<Pair<Long, CompanionSampleDto>>
    suspend fun getPendingNotifications(limit: Int = 200): List<Pair<Long, NotificationEventDto>>
    suspend fun getPendingTelemetry(limit: Int = 500): List<Pair<Long, TelemetryReadingDto>> = emptyList()
    suspend fun getPendingRefuels(limit: Int = 50): List<Pair<Long, RefuelEntryRequestDto>> = emptyList()
    suspend fun deleteSamplesByIds(ids: List<Long>)
    suspend fun deleteNotificationsByIds(ids: List<Long>)
    suspend fun deleteTelemetryByIds(ids: List<Long>) {}
    suspend fun deleteRefuelsByIds(ids: List<Long>) {}
    suspend fun countPending(): Int
}

interface ApiTransport {
    suspend fun postCompanionBatchGzip(gzippedJson: ByteArray): Result<BatchAck>
    suspend fun postTelemetryBatchGzip(gzippedJson: ByteArray): Result<TelemetryBatchAck> =
        Result.success(TelemetryBatchAck())
    suspend fun postLiveTelemetry(reading: TelemetryReadingDto): Result<Unit> = Result.success(Unit)
    suspend fun postTimelineJson(rawJson: String): Result<TimelineImportResponse>
    suspend fun postTimelineStreamGzip(openStream: () -> InputStream): Result<TimelineImportResponse>
    suspend fun getOverview(): Result<OverviewResponse>
    suspend fun getTrips(days: Int = 30, category: String? = null): Result<TripsResponse>
    suspend fun getTripDetail(startUtc: String): Result<TripDetailResponse>
    suspend fun getEfficiency(days: Int = 30): Result<EfficiencyResponse>
    suspend fun getHealth(days: Int = 30): Result<HealthResponse>
    suspend fun getSheetPreview(tab: String? = null, maxRows: Int = 60): Result<SheetPreviewResponse> =
        Result.success(SheetPreviewResponse())
    suspend fun syncSheets(days: Int = 90): Result<SheetSyncResponse> =
        Result.success(SheetSyncResponse())
    suspend fun postRefuel(request: RefuelEntryRequestDto): Result<RefuelEntryResponseDto> =
        Result.success(RefuelEntryResponseDto())
    suspend fun getRefuelSummary(): Result<RefuelSummaryResponseDto> =
        Result.success(RefuelSummaryResponseDto())
}

data class SyncFlushResult(
    val uploadedCount: Int = 0,
    val remainingCount: Int = 0,
    val deferredForWifi: Boolean = false,
    val hadError: Boolean = false,
    val errorMessage: String? = null,
)

class SyncRepository(
    private val store: PendingSyncStore,
    private val transport: ApiTransport,
) {
    suspend fun flushPending(isOnWifi: Boolean, wifiOnlyEnabled: Boolean): SyncFlushResult {
        val totalPending = store.countPending()
        if (totalPending == 0) {
            return SyncFlushResult(uploadedCount = 0, remainingCount = 0)
        }
        if (wifiOnlyEnabled && !isOnWifi) {
            return SyncFlushResult(
                uploadedCount = 0,
                remainingCount = totalPending,
                deferredForWifi = true,
            )
        }

        val pendingSamples = store.getPendingSamples()
        val pendingNotifs = store.getPendingNotifications()
        val pendingTel = store.getPendingTelemetry()
        val pendingRefuels = store.getPendingRefuels()
        var uploaded = 0

        if (pendingSamples.isNotEmpty() || pendingNotifs.isNotEmpty()) {
            val gz = SyncBatchBuilder.encodeGzip(
                samples = pendingSamples.map { it.second },
                notifications = pendingNotifs.map { it.second },
            )
            val res = transport.postCompanionBatchGzip(gz)
            if (res.isFailure) {
                val err = res.exceptionOrNull()
                return SyncFlushResult(
                    uploadedCount = uploaded,
                    remainingCount = store.countPending(),
                    hadError = true,
                    errorMessage = err?.message,
                )
            }
            store.deleteSamplesByIds(pendingSamples.map { it.first })
            store.deleteNotificationsByIds(pendingNotifs.map { it.first })
            uploaded += pendingSamples.size + pendingNotifs.size
        }

        if (pendingTel.isNotEmpty()) {
            val telGz = SyncBatchBuilder.encodeTelemetryBatchGzip(pendingTel.map { it.second })
            val telRes = transport.postTelemetryBatchGzip(telGz)
            if (telRes.isFailure) {
                val err = telRes.exceptionOrNull()
                return SyncFlushResult(
                    uploadedCount = uploaded,
                    remainingCount = store.countPending(),
                    hadError = true,
                    errorMessage = err?.message,
                )
            }
            store.deleteTelemetryByIds(pendingTel.map { it.first })
            uploaded += pendingTel.size
        }

        for ((id, refuel) in pendingRefuels) {
            val refRes = transport.postRefuel(refuel)
            if (refRes.isFailure) {
                val err = refRes.exceptionOrNull()
                return SyncFlushResult(
                    uploadedCount = uploaded,
                    remainingCount = store.countPending(),
                    hadError = true,
                    errorMessage = err?.message,
                )
            }
            store.deleteRefuelsByIds(listOf(id))
            uploaded += 1
        }

        return SyncFlushResult(
            uploadedCount = uploaded,
            remainingCount = store.countPending(),
        )
    }
}
