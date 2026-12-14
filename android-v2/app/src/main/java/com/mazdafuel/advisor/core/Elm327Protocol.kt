package com.mazdafuel.advisor.core

data class PidProbeResult(
    val pid: String,
    val label: String,
    val supported: Boolean,
    val decodedValue: String?,
    val rawResponse: String,
)

/** Pure ELM327 / STN AT command set and SAE J1979 Mode 01 + Mazda Mode 22 decoders. */
object Elm327Protocol {
    val INIT_COMMANDS = listOf("ATZ", "ATE0", "ATL0", "ATS0", "ATH0", "ATSP0")
    private const val KMH_TO_MPH = 0.621371

    private fun cleanBytes(raw: String, expectedPrefix: String): List<Int>? {
        val upper = raw.uppercase()
        if ("NO DATA" in upper || "UNABLE TO CONNECT" in upper || "ERROR" in upper || "?" in upper) {
            return null
        }
        val hexOnly = upper
            .replace("SEARCHING...", "")
            .replace(">", "")
            .replace(Regex("[^0-9A-F]"), "")
        val idx = hexOnly.indexOf(expectedPrefix)
        if (idx < 0) return null
        val slice = hexOnly.substring(idx)
        if (slice.length < expectedPrefix.length + 2) return null
        val bytes = mutableListOf<Int>()
        var i = 0
        while (i + 1 < slice.length) {
            bytes.add(slice.substring(i, i + 2).toInt(16))
            i += 2
        }
        return bytes
    }

    private fun mode01Bytes(raw: String, pid: Int): List<Int>? {
        val prefix = "41%02X".format(pid)
        val bytes = cleanBytes(raw, prefix) ?: return null
        return bytes.drop(2)
    }

    fun decodeFuelPct(raw: String): Double? {
        val d = mode01Bytes(raw, 0x2F) ?: return null
        return if (d.isNotEmpty()) (d[0] * 100.0) / 255.0 else null
    }

    fun decodeMazdaMode22FuelPct(raw: String): Double? {
        val bytes = cleanBytes(raw, "6261B1") ?: return null
        if (bytes.size < 4) return null
        val pct = bytes[3]
        return if (pct in 0..100) pct.toDouble() else null
    }

    fun decodeMafGps(raw: String): Double? {
        val d = mode01Bytes(raw, 0x10) ?: return null
        return if (d.size >= 2) ((d[0] * 256) + d[1]) / 100.0 else null
    }

    fun decodeLambda(raw: String): Double? {
        val d = mode01Bytes(raw, 0x44) ?: return null
        return if (d.size >= 2) ((d[0] * 256) + d[1]) / 32768.0 else null
    }

    fun decodeFuelTrimPct(raw: String, pid: Int): Double? {
        val d = mode01Bytes(raw, pid) ?: return null
        return if (d.isNotEmpty()) ((d[0] - 128) * 100.0) / 128.0 else null
    }

    fun decodeFuelRateLph(raw: String): Double? {
        val d = mode01Bytes(raw, 0x5E) ?: return null
        return if (d.size >= 2) ((d[0] * 256) + d[1]) / 20.0 else null
    }

    fun decodeRpm(raw: String): Double? {
        val d = mode01Bytes(raw, 0x0C) ?: return null
        return if (d.size >= 2) ((d[0] * 256) + d[1]) / 4.0 else null
    }

    fun decodePercent255(raw: String, pid: Int): Double? {
        val d = mode01Bytes(raw, pid) ?: return null
        return if (d.isNotEmpty()) d[0] / 2.55 else null
    }

    fun decodePercent100(raw: String, pid: Int): Double? {
        val d = mode01Bytes(raw, pid) ?: return null
        return if (d.isNotEmpty()) (d[0] * 100.0) / 255.0 else null
    }

    fun decodeTempC(raw: String, pid: Int): Double? {
        val d = mode01Bytes(raw, pid) ?: return null
        return if (d.isNotEmpty()) d[0] - 40.0 else null
    }

    fun decodeUint16(raw: String, pid: Int): Int? {
        val d = mode01Bytes(raw, pid) ?: return null
        return if (d.size >= 2) (d[0] * 256) + d[1] else null
    }

    fun decodeOdometerKm(raw: String): Double? {
        val d = mode01Bytes(raw, 0xA6) ?: return null
        if (d.size < 4) return null
        val rawVal = (d[0].toLong() shl 24) or (d[1].toLong() shl 16) or (d[2].toLong() shl 8) or d[3].toLong()
        return rawVal / 10.0
    }

    fun decodeSpeedMph(raw: String): Double? {
        val d = mode01Bytes(raw, 0x0D) ?: return null
        return if (d.isNotEmpty()) d[0] * KMH_TO_MPH else null
    }

    fun decodeControlModuleV(raw: String): Double? {
        val d = mode01Bytes(raw, 0x42) ?: return null
        return if (d.size >= 2) ((d[0] * 256) + d[1]) / 1000.0 else null
    }

    fun decodeAtrv(raw: String): Double? {
        val match = Regex("(\\d+(?:\\.\\d+)?)\\s*V", RegexOption.IGNORE_CASE).find(raw)
        return match?.groupValues?.getOrNull(1)?.toDoubleOrNull()
    }

    fun decodeTextResponse(raw: String): String? {
        val cleaned = raw
            .replace("\r", " ")
            .replace("\n", " ")
            .replace(">", " ")
            .replace(Regex("\\s+"), " ")
            .trim()
        if (cleaned.isBlank()) return null
        val upper = cleaned.uppercase()
        if ("ERROR" in upper || "?" in upper || "UNABLE TO CONNECT" in upper) return null
        return cleaned
    }

    fun isValidPid00Response(raw: String): Boolean {
        val hexOnly = raw.uppercase()
            .replace("SEARCHING...", "")
            .replace(">", "")
            .replace(Regex("[^0-9A-F]"), "")
        return "4100" in hexOnly
    }
}
