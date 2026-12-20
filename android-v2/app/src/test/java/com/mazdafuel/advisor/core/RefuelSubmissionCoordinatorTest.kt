package com.mazdafuel.advisor.core

import java.io.InputStream
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

private class CoordinatorMemoryStorage : RefuelDraftStorage {
    private var stored: String? = null
    override fun read(): String? = stored
    override fun write(value: String) {
        stored = value
    }
    override fun clear() {
        stored = null
    }
}

private class FakeRefuelTransport(var shouldFail: Boolean = false) : ApiTransport {
    val postedRefuels = mutableListOf<RefuelEntryRequestDto>()

    override suspend fun postRefuel(request: RefuelEntryRequestDto): Result<RefuelEntryResponseDto> {
        if (shouldFail) return Result.failure(IllegalStateException("PC unreachable"))
        postedRefuels.add(request)
        return Result.success(RefuelEntryResponseDto(status = "logged", totalCostUsd = 28.40))
    }

    override suspend fun postCompanionBatchGzip(gzippedJson: ByteArray): Result<BatchAck> =
        Result.failure(UnsupportedOperationException())

    override suspend fun postTimelineJson(rawJson: String): Result<TimelineImportResponse> =
        Result.failure(UnsupportedOperationException())

    override suspend fun postTimelineStreamGzip(openStream: () -> InputStream): Result<TimelineImportResponse> =
        Result.failure(UnsupportedOperationException())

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

class RefuelSubmissionCoordinatorTest {

    @Test
    fun `keeps cached Refuel draft intact when validation fails`() = runTest {
        val storage = CoordinatorMemoryStorage()
        val cache = RefuelDraftCache(storage)
        val invalidDraft = RefuelDraft(
            selectedCardChip = "AmEx",
            tripMiles = "210.0",
            pricePerGal = "",
            gallons = "8.5",
            selectedStation = "Sheetz",
        )
        cache.save(invalidDraft)

        val transport = FakeRefuelTransport()
        val queued = mutableListOf<RefuelEntryRequestDto>()
        val coordinator = RefuelSubmissionCoordinator(
            transport = transport,
            enqueueOffline = { queued.add(it) },
            draftCache = cache,
            timestampProvider = { "2026-12-20T22:00:00Z" },
        )

        val outcome = coordinator.submit(invalidDraft)

        assertTrue(outcome is RefuelSubmitOutcome.ValidationFailed)
        assertTrue(transport.postedRefuels.isEmpty())
        assertTrue(queued.isEmpty())
        assertEquals(invalidDraft, cache.load())
    }

    @Test
    fun `submits preset station Refuel online and clears cached draft back to defaults`() = runTest {
        val storage = CoordinatorMemoryStorage()
        val cache = RefuelDraftCache(storage)
        val validDraft = RefuelDraft(
            selectedCardChip = "AmEx",
            tripMiles = "253.4",
            displayedMpg = "31.5",
            pricePerGal = "3.359",
            gallons = "8.891",
            selectedStation = "Sheetz",
            isFullTank = false,
        )
        cache.save(validDraft)

        val transport = FakeRefuelTransport(shouldFail = false)
        val queued = mutableListOf<RefuelEntryRequestDto>()
        val coordinator = RefuelSubmissionCoordinator(
            transport = transport,
            enqueueOffline = { queued.add(it) },
            draftCache = cache,
            timestampProvider = { "2026-12-20T22:05:00Z" },
        )

        val outcome = coordinator.submit(validDraft)

        assertTrue(outcome is RefuelSubmitOutcome.SubmittedOnline)
        val submitted = outcome as RefuelSubmitOutcome.SubmittedOnline
        assertEquals(RefuelDraft(), submitted.resetDraft)
        assertEquals(RefuelDraft(), cache.load())
        assertEquals(1, transport.postedRefuels.size)
        assertEquals("Sheetz", transport.postedRefuels.single().station)
        assertEquals("AmEx", transport.postedRefuels.single().cardUsed)
        assertEquals(false, transport.postedRefuels.single().isFullTank)
        assertTrue(queued.isEmpty())
    }

    @Test
    fun `submits custom write-in station Refuel to offline queue when server is unreachable and clears cached draft`() = runTest {
        val storage = CoordinatorMemoryStorage()
        val cache = RefuelDraftCache(storage)
        val validDraft = RefuelDraft(
            selectedCardChip = "Other",
            customCard = "BofA",
            tripMiles = "190.2",
            displayedMpg = "29.4",
            pricePerGal = "3.459",
            gallons = "9.1",
            selectedStation = "Other",
            customStation = "Sunoco",
            isFullTank = true,
        )
        cache.save(validDraft)

        val transport = FakeRefuelTransport(shouldFail = true)
        val queued = mutableListOf<RefuelEntryRequestDto>()
        val coordinator = RefuelSubmissionCoordinator(
            transport = transport,
            enqueueOffline = { queued.add(it) },
            draftCache = cache,
            timestampProvider = { "2026-12-20T22:10:00Z" },
        )

        val outcome = coordinator.submit(validDraft)

        assertTrue(outcome is RefuelSubmitOutcome.QueuedOffline)
        val queuedOutcome = outcome as RefuelSubmitOutcome.QueuedOffline
        assertEquals(RefuelDraft(), queuedOutcome.resetDraft)
        assertEquals(RefuelDraft(), cache.load())
        assertTrue(transport.postedRefuels.isEmpty())
        assertEquals(1, queued.size)
        assertEquals("Sunoco", queued.single().station)
        assertEquals("BofA", queued.single().cardUsed)
    }
}
