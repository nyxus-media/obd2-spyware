package com.mazdafuel.advisor.core

import java.io.ByteArrayInputStream
import java.io.InputStream
import java.util.zip.GZIPInputStream
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

private class InMemoryPendingStore : PendingSyncStore {
    val samples = linkedMapOf<Long, CompanionSampleDto>()
    val notifications = linkedMapOf<Long, NotificationEventDto>()
    val refuels = linkedMapOf<Long, RefuelEntryRequestDto>()
    private var nextId = 1L

    fun addSample(s: CompanionSampleDto) {
        samples[nextId++] = s
    }

    fun addNotification(n: NotificationEventDto) {
        notifications[nextId++] = n
    }

    fun addRefuel(r: RefuelEntryRequestDto) {
        refuels[nextId++] = r
    }

    override suspend fun getPendingSamples(limit: Int): List<Pair<Long, CompanionSampleDto>> =
        samples.entries.take(limit).map { it.key to it.value }

    override suspend fun getPendingNotifications(limit: Int): List<Pair<Long, NotificationEventDto>> =
        notifications.entries.take(limit).map { it.key to it.value }

    override suspend fun getPendingRefuels(limit: Int): List<Pair<Long, RefuelEntryRequestDto>> =
        refuels.entries.take(limit).map { it.key to it.value }

    override suspend fun deleteSamplesByIds(ids: List<Long>) {
        ids.forEach { samples.remove(it) }
    }

    override suspend fun deleteNotificationsByIds(ids: List<Long>) {
        ids.forEach { notifications.remove(it) }
    }

    override suspend fun deleteRefuelsByIds(ids: List<Long>) {
        ids.forEach { refuels.remove(it) }
    }

    override suspend fun countPending(): Int = samples.size + notifications.size + refuels.size
}

private class FakeApiTransport(var shouldFail: Boolean = false) : ApiTransport {
    val uploadedGzipBytes = mutableListOf<ByteArray>()
    val postedRefuels = mutableListOf<RefuelEntryRequestDto>()

    override suspend fun postCompanionBatchGzip(gzippedJson: ByteArray): Result<BatchAck> {
        if (shouldFail) return Result.failure(IllegalStateException("PC offline"))
        uploadedGzipBytes.add(gzippedJson)
        return Result.success(BatchAck(samplesInserted = 1, notificationsInserted = 1))
    }

    override suspend fun postRefuel(request: RefuelEntryRequestDto): Result<RefuelEntryResponseDto> {
        if (shouldFail) return Result.failure(IllegalStateException("PC offline"))
        postedRefuels.add(request)
        return Result.success(RefuelEntryResponseDto(status = "logged"))
    }

    override suspend fun postTimelineJson(rawJson: String): Result<TimelineImportResponse> =
        Result.failure(UnsupportedOperationException())

    override suspend fun postTimelineStreamGzip(
        openStream: () -> InputStream,
    ): Result<TimelineImportResponse> = Result.failure(UnsupportedOperationException())

    override suspend fun getOverview(): Result<OverviewResponse> =
        Result.failure(UnsupportedOperationException())

    override suspend fun getTrips(days: Int, category: String?): Result<TripsResponse> =
        Result.failure(UnsupportedOperationException())

    override suspend fun getTripDetail(startUtc: String): Result<TripDetailResponse> =
        Result.failure(UnsupportedOperationException())

    override suspend fun getEfficiency(days: Int): Result<EfficiencyResponse> =
        Result.failure(UnsupportedOperationException())

    override suspend fun getHealth(days: Int): Result<HealthResponse> =
        Result.failure(UnsupportedOperationException())
}

class SyncRepositoryTest {

    @Test
    fun `gzip batch matches FastAPI schema, respects wifi-only, and preserves queue on offline failure`() =
        runTest {
            val sample = CompanionSampleDto(
                timestamp = "2026-12-09T14:00:00Z",
                baroHpa = 1013.2,
                activityType = "IN_VEHICLE",
                activityConfidence = 95,
                accelHarshBrakeCount = 1,
                tripCategory = TripCategory.UBER_EATS_SHIFT,
                shiftModeActive = true,
            )
            val notif = NotificationEventDto(
                timestamp = "2026-12-09T14:01:00Z",
                packageName = "com.ubercab.driver",
                eventKind = "offer",
                title = "Delivery Request",
                summary = "$9.50",
            )

            // Verify gzipped JSON contains FastAPI snake_case keys
            val gz = SyncBatchBuilder.encodeGzip(listOf(sample), listOf(notif))
            val jsonText = GZIPInputStream(ByteArrayInputStream(gz)).bufferedReader().readText()
            assertTrue(jsonText.contains("\"shift_mode_active\":true"))
            assertTrue(jsonText.contains("\"trip_category\":\"uber_eats_shift\""))
            assertTrue(jsonText.contains("\"event_kind\":\"offer\""))

            val store = InMemoryPendingStore().apply {
                addSample(sample)
                addNotification(notif)
            }
            val transport = FakeApiTransport(shouldFail = true)
            val repo = SyncRepository(store, transport)

            // Wi-Fi only gate defers cellular upload
            val deferred = repo.flushPending(isOnWifi = false, wifiOnlyEnabled = true)
            assertEquals(0, deferred.uploadedCount)
            assertEquals(0, transport.uploadedGzipBytes.size)
            assertEquals(2, store.countPending())

            // PC asleep -> failure keeps items queued
            val offlineRes = repo.flushPending(isOnWifi = true, wifiOnlyEnabled = true)
            assertTrue(offlineRes.hadError)
            assertEquals(2, store.countPending())

            // PC wakes up -> batch flushes and clears queue
            transport.shouldFail = false
            val okRes = repo.flushPending(isOnWifi = true, wifiOnlyEnabled = true)
            assertEquals(2, okRes.uploadedCount)
            assertEquals(1, transport.uploadedGzipBytes.size)
            assertEquals(0, store.countPending())
        }

    @Test
    fun `pending refuels respect wifi-only, stay queued on failure, and flush when online`() =
        runTest {
            val refuel = RefuelEntryRequestDto(
                timestamp = "2026-12-14T05:00:00Z",
                gallons = 8.5,
                pricePerGal = 3.199,
                tripMiles = 250.0,
                displayedMpg = 31.2,
                cardUsed = "Citi Costco",
                station = "Costco Gas",
                isFullTank = true,
            )
            val store = InMemoryPendingStore().apply { addRefuel(refuel) }
            val transport = FakeApiTransport(shouldFail = true)
            val repo = SyncRepository(store, transport)

            val deferred = repo.flushPending(isOnWifi = false, wifiOnlyEnabled = true)
            assertTrue(deferred.deferredForWifi)
            assertEquals(1, store.countPending())

            val offline = repo.flushPending(isOnWifi = true, wifiOnlyEnabled = true)
            assertTrue(offline.hadError)
            assertEquals(1, store.countPending())
            assertEquals(0, transport.postedRefuels.size)

            transport.shouldFail = false
            val online = repo.flushPending(isOnWifi = true, wifiOnlyEnabled = true)
            assertEquals(1, online.uploadedCount)
            assertEquals(0, online.remainingCount)
            assertEquals(1, transport.postedRefuels.size)
            assertEquals(0, store.countPending())
        }
}
