package com.mazdafuel.advisor.core

data class ThermalPollPolicy(
    val pollDelayMs: Long,
    val allowOcr: Boolean,
)

object OfferFrameGate {
    fun hasActionButtonPixels(argbSamples: IntArray, minMatches: Int = 4): Boolean {
        var matches = 0
        for (px in argbSamples) {
            val r = (px shr 16) and 0xFF
            val g = (px shr 8) and 0xFF
            val b = px and 0xFF
            val isUberGreen = g >= 110 && (g - r) >= 45 && (g - b) >= 20
            val isUberBlue = b >= 130 && (b - r) >= 45 && (b - g) >= 15
            if (isUberGreen || isUberBlue) {
                matches++
                if (matches >= minMatches) return true
            }
        }
        return false
    }

    fun thermalPolicyFor(thermalStatus: Int): ThermalPollPolicy = when {
        thermalStatus <= 1 -> ThermalPollPolicy(pollDelayMs = 1_000L, allowOcr = true)
        thermalStatus == 2 -> ThermalPollPolicy(pollDelayMs = 3_000L, allowOcr = true)
        else -> ThermalPollPolicy(pollDelayMs = 10_000L, allowOcr = false)
    }
}
