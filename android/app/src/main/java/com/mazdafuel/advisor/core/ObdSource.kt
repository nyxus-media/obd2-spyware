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
)

/** Phase 1 -> Phase 2 seam for OBD-II vehicle state. */
interface ObdSource {
    suspend fun getLatestSnapshot(): Result<ObdSnapshot?>
}

/** Phase 1 adapter: reads live vehicle state from FastAPI while Torque Pro polls vLinker FD. */
class PassiveCompanionObdAdapter(
    private val transport: ApiTransport,
) : ObdSource {
    override suspend fun getLatestSnapshot(): Result<ObdSnapshot?> {
        return transport.getOverview().map { overview ->
            val r = overview.latestReading ?: return@map null
            ObdSnapshot(
                fuelPct = overview.smoothedFuelPct ?: r.fuelPct,
                rangeMiles = overview.estimatedRangeMiles,
                coolantTempC = r.coolantTempC,
                voltageV = r.controlModuleV,
                rpm = r.rpm,
                speedMph = r.speedMph,
                alertLevel = overview.alertLevel,
                source = "torque_passive",
            )
        }
    }
}
