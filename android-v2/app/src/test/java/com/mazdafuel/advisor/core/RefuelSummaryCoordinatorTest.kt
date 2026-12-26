package com.mazdafuel.advisor.core

import java.io.InputStream
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class RefuelSummaryCoordinatorTest {
    private class FakeStore(initialTelemetryCount: Int) : PendingSyncStore {
        var telemetryIds = (1L..initialTelemetryCount.toLong()).toMutableList()
        val callLog = mutableListOf<String>()

        override suspend fun getPendingSamples(limit: Int) = emptyList<Pair<Long, CompanionSampleDto>>()
        override suspend fun getPendingNotifications(limit: Int) = emptyList<Pair<Long, NotificationEventDto>>()
        override suspend fun getPendingTelemetry(limit: Int): List<Pair<Long, TelemetryReadingDto>> {
            return telemetryIds.take(limit).map { id ->
                id to TelemetryReadingDto(
                    timestamp = "2026-12-25T18:00:00Z",
                    fuelPct = 60.0,
                    lat = 38.30,
                    lon = -77.50,
                    odometerKm = 64778.6,
                )
            }
        }
        override suspend fun deleteSamplesByIds(ids: List<Long>) {}
        override suspend fun deleteNotificationsByIds(ids: List<Long>) {}
        override suspend fun deleteTelemetryByIds(ids: List<Long>) {
            telemetryIds.removeAll(ids.toSet())
        }
        override suspend fun countPending(): Int = telemetryIds.size
    }

    private class FakeTransport(
        private val callLog: MutableList<String>,
        private val failFlush: Boolean = false,
    ) : ApiTransport {
        override suspend fun postCompanionBatchGzip(gzippedJson: ByteArray) = Result.success(BatchAck())
        override suspend fun postTelemetryBatchGzip(gzippedJson: ByteArray): Result<TelemetryBatchAck> {
            callLog.add("flush_telemetry")
            return if (failFlush) Result.failure(IllegalStateException("offline"))
            else Result.success(TelemetryBatchAck(inserted = 1))
        }
        override suspend fun postTimelineJson(rawJson: String) = Result.success(TimelineImportResponse())
        override suspend fun postTimelineStreamGzip(openStream: () -> InputStream) = Result.success(TimelineImportResponse())
        override suspend fun getOverview() = Result.success(OverviewResponse())
        override suspend fun getTrips(days: Int, category: String?) = Result.success(TripsResponse())
        override suspend fun getTripDetail(startUtc: String) = Result.failure<TripDetailResponse>(UnsupportedOperationException())
        override suspend fun getEfficiency(days: Int) = Result.success(EfficiencyResponse())
        override suspend fun getHealth(days: Int) = Result.success(HealthResponse())
        override suspend fun getRefuelSummary(): Result<RefuelSummaryResponseDto> {
            callLog.add("get_refuel_summary")
            return Result.success(
                RefuelSummaryResponseDto(
                    openTank = OpenTankObdSummaryDto(obdMiles = 161.49, distanceSource = "obd_odometer"),
                )
            )
        }
    }

    @Test
    fun `flushes pending local telemetry before fetching refuel summary`() = runTest {
        val store = FakeStore(initialTelemetryCount = 2)
        val transport = FakeTransport(store.callLog)
        val coordinator = RefuelSummaryCoordinator(SyncRepository(store, transport), transport)

        val outcome = coordinator.loadSummary(isOnWifi = false)

        assertEquals(listOf("flush_telemetry", "get_refuel_summary"), store.callLog)
        assertEquals(0, outcome.remainingPendingCount)
        assertTrue(outcome.summaryResult.isSuccess)
        assertEquals(161.49, outcome.summaryResult.getOrThrow().openTank.obdMiles, 0.01)
    }

    @Test
    fun `still fetches refuel summary when telemetry flush fails`() = runTest {
        val store = FakeStore(initialTelemetryCount = 1)
        val transport = FakeTransport(store.callLog, failFlush = true)
        val coordinator = RefuelSummaryCoordinator(SyncRepository(store, transport), transport)

        val outcome = coordinator.loadSummary(isOnWifi = true)

        assertEquals(listOf("flush_telemetry", "get_refuel_summary"), store.callLog)
        assertEquals(1, outcome.remainingPendingCount)
        assertTrue(outcome.summaryResult.isSuccess)
    }
}
