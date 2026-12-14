package com.mazdafuel.advisor.core

import kotlin.math.pow
import kotlin.math.sqrt

/** Aggregates 100 Hz linear acceleration & barometer samples into compact 1-5 s interval summaries. */
class SensorSummaryAggregator(
    private val harshBrakeThresholdMps2: Float = -3.5f,
    private val harshAccelThresholdMps2: Float = 3.5f,
    private val debounceMs: Long = 1000L,
) {
    private var sumSq = 0.0
    private var accelCount = 0
    private var harshBrakeCount = 0
    private var harshAccelCount = 0
    private var lastBrakeTs: Long? = null
    private var lastAccelTs: Long? = null

    private var baselinePressureHpa: Float? = null
    private var latestPressureHpa: Float? = null

    fun onLinearAccel(ax: Float, ay: Float, az: Float, timestampMs: Long) {
        val magSq = (ax * ax + ay * ay + az * az).toDouble()
        sumSq += magSq
        accelCount += 1

        // Check longitudinal / net horizontal acceleration spikes with 1s debounce
        val prevBrake = lastBrakeTs
        if (ay <= harshBrakeThresholdMps2 && (prevBrake == null || (timestampMs - prevBrake) >= debounceMs)) {
            harshBrakeCount += 1
            lastBrakeTs = timestampMs
        }
        val prevAccel = lastAccelTs
        if (ay >= harshAccelThresholdMps2 && (prevAccel == null || (timestampMs - prevAccel) >= debounceMs)) {
            harshAccelCount += 1
            lastAccelTs = timestampMs
        }
    }

    fun onBarometer(pressureHpa: Float) {
        if (pressureHpa <= 0f) return
        if (baselinePressureHpa == null) {
            baselinePressureHpa = pressureHpa
        }
        latestPressureHpa = pressureHpa
    }

    fun flush(
        timestampIso: String,
        activityType: String?,
        activityConfidence: Int?,
        tripCategory: TripCategory,
        shiftModeActive: Boolean,
        lat: Double?,
        lon: Double?,
        speedMph: Double?,
    ): CompanionSampleDto {
        val rms = if (accelCount > 0) sqrt(sumSq / accelCount) else null
        val baseP = baselinePressureHpa
        val curP = latestPressureHpa
        val relAltM = if (baseP != null && curP != null) {
            44330.0 * (1.0 - (curP / baseP).toDouble().pow(0.190295))
        } else {
            null
        }

        val sample = CompanionSampleDto(
            timestamp = timestampIso,
            baroHpa = curP?.toDouble(),
            baroRelAltM = relAltM,
            activityType = activityType,
            activityConfidence = activityConfidence,
            accelHarshBrakeCount = harshBrakeCount,
            accelHarshAccelCount = harshAccelCount,
            accelRms = rms,
            tripCategory = tripCategory,
            shiftModeActive = shiftModeActive,
            lat = lat,
            lon = lon,
            speedMph = speedMph,
        )

        sumSq = 0.0
        accelCount = 0
        harshBrakeCount = 0
        harshAccelCount = 0
        return sample
    }
}
