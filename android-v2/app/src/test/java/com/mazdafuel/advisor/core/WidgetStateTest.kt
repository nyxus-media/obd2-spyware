package com.mazdafuel.advisor.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class WidgetStateTest {
    @Test
    fun `default category is UBER_EATS_SHIFT and cycles in exact order`() {
        assertEquals(TripCategory.UBER_EATS_SHIFT, TripCategoryCycler.DEFAULT)

        val first = TripCategoryCycler.next(TripCategory.UBER_EATS_SHIFT)
        assertEquals(TripCategory.PERSONAL_ERRAND, first)

        val second = TripCategoryCycler.next(first)
        assertEquals(TripCategory.COMMUTE, second)

        val third = TripCategoryCycler.next(second)
        assertEquals(TripCategory.ROAD_TRIP, third)

        val wrapped = TripCategoryCycler.next(third)
        assertEquals(TripCategory.UBER_EATS_SHIFT, wrapped)
    }

    @Test
    fun `shortLabel maps every TripCategory cleanly`() {
        assertEquals("Uber Delivery", TripCategoryCycler.shortLabel(TripCategory.UBER_EATS_SHIFT))
        assertEquals("Personal", TripCategoryCycler.shortLabel(TripCategory.PERSONAL_ERRAND))
        assertEquals("Commute", TripCategoryCycler.shortLabel(TripCategory.COMMUTE))
        assertEquals("Road Trip", TripCategoryCycler.shortLabel(TripCategory.ROAD_TRIP))
    }

    @Test
    fun `Obd2WidgetSnapshot computes statusSummary and isUberShift`() {
        val idle = Obd2WidgetSnapshot(
            tripCategory = TripCategory.UBER_EATS_SHIFT,
            recordingActive = false,
            watcherActive = false,
        )
        assertEquals("Idle", idle.statusSummary)
        assertTrue(idle.isUberShift)

        val recOnly = Obd2WidgetSnapshot(
            tripCategory = TripCategory.PERSONAL_ERRAND,
            recordingActive = true,
            watcherActive = false,
        )
        assertEquals("Recording", recOnly.statusSummary)
        assertFalse(recOnly.isUberShift)

        val watchOnly = Obd2WidgetSnapshot(
            tripCategory = TripCategory.COMMUTE,
            recordingActive = false,
            watcherActive = true,
        )
        assertEquals("Watcher ON", watchOnly.statusSummary)
        assertFalse(watchOnly.isUberShift)

        val both = Obd2WidgetSnapshot(
            tripCategory = TripCategory.ROAD_TRIP,
            recordingActive = true,
            watcherActive = true,
        )
        assertEquals("REC · WATCH", both.statusSummary)
        assertFalse(both.isUberShift)
    }
}
