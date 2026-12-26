package com.mazdafuel.advisor.core

enum class SpeedBandViewMode {
    BARS,
    SHARE,
    ;

    fun next(): SpeedBandViewMode = when (this) {
        BARS -> SHARE
        SHARE -> BARS
    }
}

object DashboardUiStateHelper {
    const val KEY_WARNINGS = "warnings"
    const val KEY_FUEL_SUMMARY = "fuel_summary"
    const val KEY_SPEED_BANDS = "speed_bands"
    const val KEY_CATEGORIES = "categories"
    const val KEY_OPEN_TANK = "open_tank"

    fun collectWarnings(dashboard: DashboardResponse?): List<String> {
        if (dashboard == null) return emptyList()
        val out = mutableListOf<String>()
        dashboard.fuelEfficiency.healthStatus.anomalyTitles
            .map { it.trim() }
            .filter { it.isNotEmpty() }
            .forEach { out.add(it) }
        dashboard.refuelHistory.openTank.warning
            ?.trim()
            ?.takeIf { it.isNotEmpty() }
            ?.let { out.add(it) }
        return out
    }

    fun defaultExpandedSections(warnings: List<String>): Set<String> {
        val base = mutableSetOf(
            KEY_FUEL_SUMMARY,
            KEY_SPEED_BANDS,
            KEY_CATEGORIES,
            KEY_OPEN_TANK,
        )
        if (warnings.isNotEmpty()) {
            base.add(KEY_WARNINGS)
        }
        return base
    }

    fun toggleSection(expanded: Set<String>, key: String): Set<String> =
        if (key in expanded) expanded - key else expanded + key
}
