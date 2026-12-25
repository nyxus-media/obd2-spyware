package com.mazdafuel.advisor.core

data class ObdSnapshot(
    val fuelPct: Double?,
    val rangeMiles: Double?,
    val coolantTempC: Double?,
    val voltageV: Double?,
    val rpm: Double?,
    val speedMph: Double?,
    val alertLevel: String,
    val source: String,
) {
    companion object {
        fun fromOverview(overview: OverviewResponse): ObdSnapshot? {
            val r = overview.latestReading ?: return null
            return ObdSnapshot(
                fuelPct = overview.smoothedFuelPct ?: r.fuelPct,
                rangeMiles = overview.estimatedRangeMiles,
                coolantTempC = r.coolantTempC,
                voltageV = r.controlModuleV,
                rpm = r.rpm,
                speedMph = r.speedMph,
                alertLevel = overview.alertLevel,
                source = r.source ?: "obd_server",
            )
        }
    }
}
