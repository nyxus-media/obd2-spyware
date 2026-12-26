package com.mazdafuel.advisor.core

object TripCategoryCycler {
    val DEFAULT: TripCategory = TripCategory.UBER_EATS_SHIFT

    private val ORDER = listOf(
        TripCategory.UBER_EATS_SHIFT,
        TripCategory.PERSONAL_ERRAND,
        TripCategory.COMMUTE,
        TripCategory.ROAD_TRIP,
    )

    fun next(current: TripCategory): TripCategory {
        val idx = ORDER.indexOf(current)
        if (idx < 0) return DEFAULT
        return ORDER[(idx + 1) % ORDER.size]
    }

    fun shortLabel(category: TripCategory): String = when (category) {
        TripCategory.UBER_EATS_SHIFT -> "Uber Delivery"
        TripCategory.PERSONAL_ERRAND -> "Personal"
        TripCategory.COMMUTE -> "Commute"
        TripCategory.ROAD_TRIP -> "Road Trip"
    }
}

data class Obd2WidgetSnapshot(
    val tripCategory: TripCategory,
    val recordingActive: Boolean,
    val watcherActive: Boolean,
) {
    val isUberShift: Boolean
        get() = tripCategory == TripCategory.UBER_EATS_SHIFT

    val modeLabel: String
        get() = TripCategoryCycler.shortLabel(tripCategory)

    val statusSummary: String
        get() = when {
            recordingActive && watcherActive -> "REC · WATCH"
            recordingActive -> "Recording"
            watcherActive -> "Watcher ON"
            else -> "Idle"
        }
}
