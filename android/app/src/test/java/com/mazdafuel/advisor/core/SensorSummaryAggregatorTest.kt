package com.mazdafuel.advisor.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SensorSummaryAggregatorTest {

    @Test
    fun `aggregates harsh brake accel rms and baro climb then resets on flush`() {
        val agg = SensorSummaryAggregator()

        // Calm baseline
        agg.onLinearAccel(0.1f, 0.2f, 0.0f, 1000L)
        // Harsh brake (-4.2 m/s^2)
        agg.onLinearAccel(0.0f, -4.2f, 0.0f, 1200L)
        // Second sample within debounce window should not double count
        agg.onLinearAccel(0.0f, -4.1f, 0.0f, 1400L)
        // Harsh accel (+4.0 m/s^2) after debounce
        agg.onLinearAccel(0.0f, 4.0f, 0.0f, 3000L)

        // Barometer drop 1013.25 -> 1012.05 hPa (~10 m climb)
        agg.onBarometer(1013.25f)
        agg.onBarometer(1012.05f)

        val first = agg.flush(
            timestampIso = "2026-12-09T14:00:00Z",
            activityType = "IN_VEHICLE",
            activityConfidence = 95,
            tripCategory = TripCategory.UBER_EATS_SHIFT,
            shiftModeActive = true,
            lat = 39.2950,
            lon = -89.4950,
            speedMph = 32.0,
        )

        assertEquals(1, first.accelHarshBrakeCount)
        assertEquals(1, first.accelHarshAccelCount)
        assertNotNull(first.accelRms)
        assertTrue((first.accelRms ?: 0.0) > 1.0)
        assertEquals(1012.05, first.baroHpa ?: 0.0, 0.01)
        assertEquals(10.0, first.baroRelAltM ?: 0.0, 1.0)
        assertTrue(first.shiftModeActive)
        assertEquals(TripCategory.UBER_EATS_SHIFT, first.tripCategory)

        // Next flush has reset interval counters
        val second = agg.flush(
            timestampIso = "2026-12-09T14:00:05Z",
            activityType = null,
            activityConfidence = null,
            tripCategory = TripCategory.PERSONAL_ERRAND,
            shiftModeActive = false,
            lat = null,
            lon = null,
            speedMph = null,
        )
        assertEquals(0, second.accelHarshBrakeCount)
        assertEquals(0, second.accelHarshAccelCount)
    }
}
