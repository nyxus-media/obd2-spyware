package com.mazdafuel.advisor.core

data class LiveObdPoll(
    val fuelPct: Double?,
    val rawPid: String?,
    val mafGps: Double?,
    val commandedLambda: Double?,
    val stftPct: Double?,
    val ltftPct: Double?,
    val fuelRateLph: Double?,
    val rpm: Double?,
    val engineLoadPct: Double?,
    val coolantTempC: Double?,
    val intakeAirTempC: Double?,
    val ambientTempC: Double?,
    val throttlePct: Double?,
    val runTimeSec: Int?,
    val distSinceClearKm: Double?,
    val odometerKm: Double?,
    val speedMph: Double?,
    val controlModuleV: Double?,
)

/** Stateful ELM327 PID poll scheduler for fast/medium/slow tiers. */
class ObdPollScheduler {
    private var pollTick = 0
    private var cachedFuelPct: Double? = null
    private var cachedFuelPid: String? = null
    private var cachedCoolantC: Double? = null
    private var cachedLoadPct: Double? = null
    private var cachedLambda: Double? = null
    private var cachedStft: Double? = null
    private var cachedLtft: Double? = null
    private var cachedIatC: Double? = null
    private var cachedAmbientC: Double? = null
    private var cachedRunTimeSec: Int? = null
    private var cachedDistKm: Double? = null
    private var cachedOdoKm: Double? = null
    private var sawLiveMaf = false
    private var lastRawRpm: Double? = null

    fun reset() {
        pollTick = 0
        cachedFuelPct = null
        cachedFuelPid = null
        cachedCoolantC = null
        cachedLoadPct = null
        cachedLambda = null
        cachedStft = null
        cachedLtft = null
        cachedIatC = null
        cachedAmbientC = null
        cachedRunTimeSec = null
        cachedDistKm = null
        cachedOdoKm = null
        sawLiveMaf = false
        lastRawRpm = null
    }

    fun poll(sendCommand: (String) -> String): LiveObdPoll {
        // Fast PIDs every tick (5 s): always poll voltage fresh so crank dips are never cached.
        val maf = Elm327Protocol.decodeMafGps(sendCommand("0110"))
        val fuelRate = Elm327Protocol.decodeFuelRateLph(sendCommand("015E"))
        val rawRpm = Elm327Protocol.decodeRpm(sendCommand("010C"))
        val speed = Elm327Protocol.decodeSpeedMph(sendCommand("010D"))
        val rawThrottle = Elm327Protocol.decodePercent100(sendCommand("0111"), 0x11)
        val controlModuleV = Elm327Protocol.decodeControlModuleV(sendCommand("0142"))
            ?: Elm327Protocol.decodeAtrv(sendCommand("ATRV"))

        if (maf != null && maf > 0.0) {
            sawLiveMaf = true
        }
        val isParked = speed == null || speed < 1.0
        val isFrozenShutdownRpm = sawLiveMaf &&
            maf == null &&
            isParked &&
            rawRpm != null &&
            rawRpm > 0.0 &&
            lastRawRpm == rawRpm
        lastRawRpm = rawRpm

        val rpm = if (isFrozenShutdownRpm) null else rawRpm
        val throttle = if (isFrozenShutdownRpm) null else rawThrottle

        // Medium PIDs every 2 ticks (~10 s)
        if (pollTick % 2 == 0) {
            cachedLoadPct = Elm327Protocol.decodePercent255(sendCommand("0104"), 0x04) ?: cachedLoadPct
            cachedCoolantC = Elm327Protocol.decodeTempC(sendCommand("0105"), 0x05) ?: cachedCoolantC
            cachedLambda = Elm327Protocol.decodeLambda(sendCommand("0144")) ?: cachedLambda
            cachedStft = Elm327Protocol.decodeFuelTrimPct(sendCommand("0106"), 0x06) ?: cachedStft
            cachedLtft = Elm327Protocol.decodeFuelTrimPct(sendCommand("0107"), 0x07) ?: cachedLtft
        }

        // Slow PIDs every 4 ticks (~20 s)
        if (pollTick % 4 == 0) {
            val m22 = try {
                sendCommand("ATSH720")
                Elm327Protocol.decodeMazdaMode22FuelPct(sendCommand("2261B1"))
            } finally {
                runCatching { sendCommand("ATSH7DF") }
            }
            if (m22 != null) {
                cachedFuelPct = m22
                cachedFuelPid = "0x2261B1"
            } else {
                val stdFuel = Elm327Protocol.decodeFuelPct(sendCommand("012F"))
                if (stdFuel != null) {
                    cachedFuelPct = stdFuel
                    cachedFuelPid = "0x2F"
                }
            }
            cachedRunTimeSec = Elm327Protocol.decodeUint16(sendCommand("011F"), 0x1F) ?: cachedRunTimeSec
            cachedIatC = Elm327Protocol.decodeTempC(sendCommand("010F"), 0x0F) ?: cachedIatC
            cachedAmbientC = Elm327Protocol.decodeTempC(sendCommand("0146"), 0x46) ?: cachedAmbientC
            cachedDistKm = Elm327Protocol.decodeUint16(sendCommand("0131"), 0x31)?.toDouble() ?: cachedDistKm
            cachedOdoKm = Elm327Protocol.decodeOdometerKm(sendCommand("01A6")) ?: cachedOdoKm
        }

        pollTick += 1
        return LiveObdPoll(
            fuelPct = cachedFuelPct,
            rawPid = cachedFuelPid,
            mafGps = maf,
            commandedLambda = cachedLambda,
            stftPct = cachedStft,
            ltftPct = cachedLtft,
            fuelRateLph = fuelRate,
            rpm = rpm,
            engineLoadPct = cachedLoadPct,
            coolantTempC = cachedCoolantC,
            intakeAirTempC = cachedIatC,
            ambientTempC = cachedAmbientC,
            throttlePct = throttle,
            runTimeSec = cachedRunTimeSec,
            distSinceClearKm = cachedDistKm,
            odometerKm = cachedOdoKm,
            speedMph = speed,
            controlModuleV = controlModuleV,
        )
    }
}
