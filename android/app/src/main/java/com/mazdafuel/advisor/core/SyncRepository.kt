package com.mazdafuel.advisor.core

import java.io.InputStream

interface PendingSyncStore {
    suspend fun getPendingSamples(limit: Int = 500): List<Pair<Long, CompanionSampleDto>>
    suspend fun getPendingNotifications(limit: Int = 200): List<Pair<Long, NotificationEventDto>>
    suspend fun deleteSamplesByIds(ids: List<Long>)
    suspend fun deleteNotificationsByIds(ids: List<Long>)
    suspend fun countPending(): Int
}

interface ApiTransport {
    suspend fun postCompanionBatchGzip(gzippedJson: ByteArray): Result<BatchAck>
    suspend fun postTimelineJson(rawJson: String): Result<TimelineImportResponse>
    suspend fun postTimelineStreamGzip(openStream: () -> InputStream): Result<TimelineImportResponse>
    suspend fun getOverview(): Result<OverviewResponse>
    suspend fun getTrips(days: Int = 30, category: String? = null): Result<TripsResponse>
    suspend fun getTripDetail(startUtc: String): Result<TripDetailResponse>
    suspend fun getEfficiency(days: Int = 30): Result<EfficiencyResponse>
    suspend fun getHealth(days: Int = 30): Result<HealthResponse>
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
        if (pendingSamples.isEmpty() && pendingNotifs.isEmpty()) {
            return SyncFlushResult(uploadedCount = 0, remainingCount = 0)
        }

        val gz = SyncBatchBuilder.encodeGzip(
            samples = pendingSamples.map { it.second },
            notifications = pendingNotifs.map { it.second },
        )
        val res = transport.postCompanionBatchGzip(gz)
        return res.fold(
            onSuccess = {
                store.deleteSamplesByIds(pendingSamples.map { it.first })
                store.deleteNotificationsByIds(pendingNotifs.map { it.first })
                val uploaded = pendingSamples.size + pendingNotifs.size
                SyncFlushResult(
                    uploadedCount = uploaded,
                    remainingCount = store.countPending(),
                )
            },
            onFailure = { err ->
                SyncFlushResult(
                    uploadedCount = 0,
                    remainingCount = store.countPending(),
                    hadError = true,
                    errorMessage = err.message,
                )
            },
        )
    }
}
