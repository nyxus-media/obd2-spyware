package com.mazdafuel.advisor.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class OfflineSafetyMonitorTest {

    @Test
    fun `fires local critical fuel and sustained overheat only when server unreachable over 5 minutes`() {
        val monitor = OfflineSafetyMonitor()
        val t0 = 1_000_000L

        // Server reachable recently (2 min ago) -> no local fallback alerts
        val recentServer = monitor.evaluate(
            nowMs = t0,
            lastServerSuccessMs = t0 - 120_000L,
            fuelPct = 8.0,
            coolantTempC = 108.0,
        )
        assertTrue(recentServer.isEmpty())

        // Server unreachable > 5 min (6 min ago), fuel <= 10%, overheat just started (0s) -> only fuel fires
        val offlineFuel = monitor.evaluate(
            nowMs = t0 + 20_000L,
            lastServerSuccessMs = t0 - 360_000L,
            fuelPct = 8.5,
            coolantTempC = 108.0,
        )
        assertEquals(listOf("offline_critical_fuel"), offlineFuel.map { it.key })

        // 20 seconds later still >= 105 C -> overheat now fires, fuel is on cooldown
        val offlineOverheat = monitor.evaluate(
            nowMs = t0 + 40_000L,
            lastServerSuccessMs = t0 - 380_000L,
            fuelPct = 8.5,
            coolantTempC = 109.0,
        )
        assertEquals(listOf("offline_coolant_overheat"), offlineOverheat.map { it.key })
    }
}
