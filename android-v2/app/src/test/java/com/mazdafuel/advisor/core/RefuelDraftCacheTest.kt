package com.mazdafuel.advisor.core

import org.junit.Assert.assertEquals
import org.junit.Test

private class InMemoryRefuelDraftStorage : RefuelDraftStorage {
    private var stored: String? = null

    override fun read(): String? = stored

    override fun write(value: String) {
        stored = value
    }

    override fun clear() {
        stored = null
    }
}

class RefuelDraftCacheTest {

    @Test
    fun `returns default Refuel draft when storage is empty`() {
        val cache = RefuelDraftCache(InMemoryRefuelDraftStorage())

        val draft = cache.load()

        assertEquals(RefuelDraft(), draft)
        assertEquals("Citi Costco", draft.selectedCardChip)
        assertEquals("Costco Gas", draft.selectedStation)
        assertEquals(true, draft.isFullTank)
    }

    @Test
    fun `persists all Refuel fields including in-progress input and custom write-in station across restarts`() {
        val storage = InMemoryRefuelDraftStorage()
        val cache1 = RefuelDraftCache(storage)
        val inProgress = RefuelDraft(
            selectedCardChip = "Other",
            customCard = "Chase",
            tripMiles = "245.",
            displayedMpg = "31.2",
            pricePerGal = "3.",
            gallons = "8.5",
            selectedStation = "Other",
            customStation = "BP",
            isFullTank = false,
        )

        cache1.save(inProgress)

        val cache2 = RefuelDraftCache(storage)
        val restored = cache2.load()

        assertEquals(inProgress, restored)
        assertEquals("Chase", restored.resolvedCardUsed)
        assertEquals("BP", restored.resolvedStation)
    }

    @Test
    fun `falls back to default Refuel draft when stored JSON is corrupted`() {
        val storage = InMemoryRefuelDraftStorage().apply {
            write("{not valid json")
        }
        val cache = RefuelDraftCache(storage)

        val restored = cache.load()

        assertEquals(RefuelDraft(), restored)
    }

    @Test
    fun `clear removes persisted draft and returns default Refuel draft`() {
        val storage = InMemoryRefuelDraftStorage()
        val cache = RefuelDraftCache(storage)
        cache.save(
            RefuelDraft(
                selectedCardChip = "Discover",
                tripMiles = "180.5",
                pricePerGal = "3.299",
                gallons = "7.5",
                selectedStation = "Wawa",
                isFullTank = false,
            ),
        )

        val cleared = cache.clear()

        assertEquals(RefuelDraft(), cleared)
        assertEquals(RefuelDraft(), RefuelDraftCache(storage).load())
    }
}
