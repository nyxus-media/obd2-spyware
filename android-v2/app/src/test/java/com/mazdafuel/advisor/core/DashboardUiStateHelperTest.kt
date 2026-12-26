package com.mazdafuel.advisor.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class DashboardUiStateHelperTest {
    @Test
    fun `collectWarnings combines health anomalies and open tank warning`() {
        val dash = DashboardResponse(
            fuelEfficiency = DashboardFuelEfficiencyDto(
                healthStatus = DashboardHealthStatusDto(
                    activeAnomalyCount = 1,
                    isAllClear = false,
                    summaryLabel = "Slow Thermostat Warmup Detected",
                    anomalyTitles = listOf("Slow Thermostat Warmup Detected"),
                ),
            ),
            refuelHistory = DashboardRefuelHistoryDto(
                openTank = OpenTankObdSummaryDto(
                    warning = "Unlogged fill-up detected on 2026-12-20 05:05 UTC; showing miles since then.",
                ),
            ),
        )
        val warnings = DashboardUiStateHelper.collectWarnings(dash)
        assertEquals(
            listOf(
                "Slow Thermostat Warmup Detected",
                "Unlogged fill-up detected on 2026-12-20 05:05 UTC; showing miles since then.",
            ),
            warnings,
        )
    }

    @Test
    fun `defaultExpandedSections expands warnings only when non-empty and expands core cards`() {
        val withWarnings = DashboardUiStateHelper.defaultExpandedSections(listOf("Slow Thermostat Warmup Detected"))
        assertTrue(DashboardUiStateHelper.KEY_WARNINGS in withWarnings)
        assertTrue(DashboardUiStateHelper.KEY_FUEL_SUMMARY in withWarnings)
        assertTrue(DashboardUiStateHelper.KEY_SPEED_BANDS in withWarnings)
        assertTrue(DashboardUiStateHelper.KEY_CATEGORIES in withWarnings)
        assertTrue(DashboardUiStateHelper.KEY_OPEN_TANK in withWarnings)

        val noWarnings = DashboardUiStateHelper.defaultExpandedSections(emptyList())
        assertFalse(DashboardUiStateHelper.KEY_WARNINGS in noWarnings)
        assertTrue(DashboardUiStateHelper.KEY_FUEL_SUMMARY in noWarnings)
    }

    @Test
    fun `toggleSection flips membership cleanly`() {
        val initial = setOf("fuel_summary")
        val added = DashboardUiStateHelper.toggleSection(initial, "warnings")
        assertTrue("warnings" in added)
        val removed = DashboardUiStateHelper.toggleSection(added, "warnings")
        assertFalse("warnings" in removed)
    }

    @Test
    fun `SpeedBandViewMode cycles between BARS and SHARE`() {
        assertEquals(SpeedBandViewMode.SHARE, SpeedBandViewMode.BARS.next())
        assertEquals(SpeedBandViewMode.BARS, SpeedBandViewMode.SHARE.next())
    }
}
