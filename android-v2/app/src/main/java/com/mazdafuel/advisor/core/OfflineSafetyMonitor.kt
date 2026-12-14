package com.mazdafuel.advisor.core

data class OfflineSafetyAlert(
    val key: String,
    val title: String,
    val message: String,
)

/** Local fallback safety alerts when Windows server is unreachable > 5 minutes. */
class OfflineSafetyMonitor(
    private val serverUnreachableMs: Long = 300_000L,
    private val overheatSustainedMs: Long = 15_000L,
    private val alertCooldownMs: Long = 600_000L,
) {
    private var overheatStartMs: Long? = null
    private val lastFiredMs = mutableMapOf<String, Long>()

    fun evaluate(
        nowMs: Long,
        lastServerSuccessMs: Long?,
        fuelPct: Double?,
        coolantTempC: Double?,
    ): List<OfflineSafetyAlert> {
        val isServerOffline = lastServerSuccessMs == null || (nowMs - lastServerSuccessMs) > serverUnreachableMs
        if (!isServerOffline) {
            if (coolantTempC == null || coolantTempC < 105.0) {
                overheatStartMs = null
            }
            return emptyList()
        }

        val alerts = mutableListOf<OfflineSafetyAlert>()

        if (fuelPct != null && fuelPct <= 10.0) {
            val prev = lastFiredMs["offline_critical_fuel"]
            if (prev == null || (nowMs - prev) >= alertCooldownMs) {
                lastFiredMs["offline_critical_fuel"] = nowMs
                alerts.add(
                    OfflineSafetyAlert(
                        key = "offline_critical_fuel",
                        title = "CRITICAL FUEL (${"%.1f".format(fuelPct)}%)",
                        message = "Windows server unreachable; refuel soon.",
                    )
                )
            }
        }

        if (coolantTempC != null && coolantTempC >= 105.0) {
            val started = overheatStartMs ?: nowMs.also { overheatStartMs = it }
            if ((nowMs - started) >= overheatSustainedMs) {
                val prev = lastFiredMs["offline_coolant_overheat"]
                if (prev == null || (nowMs - prev) >= alertCooldownMs) {
                    lastFiredMs["offline_coolant_overheat"] = nowMs
                    alerts.add(
                        OfflineSafetyAlert(
                            key = "offline_coolant_overheat",
                            title = "ENGINE OVERHEAT (${"%.0f".format(coolantTempC)} °C)",
                            message = "Sustained coolant temp >= 105 °C while server offline.",
                        )
                    )
                }
            }
        } else {
            overheatStartMs = null
        }

        return alerts
    }
}
