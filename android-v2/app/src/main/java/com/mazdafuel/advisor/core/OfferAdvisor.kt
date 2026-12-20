package com.mazdafuel.advisor.core

import kotlin.math.asin
import kotlin.math.cos
import kotlin.math.max
import kotlin.math.pow
import kotlin.math.sin
import kotlin.math.sqrt

data class StagingHubConfig(
    val name: String = "Central Park",
    val lat: Double = 38.3016,
    val lon: Double = -77.5096,
    val freeRadiusMiles: Double = 1.5,
    val roadFactor: Double = 1.3,
    val floorUsdPerMile: Double = 1.00,
    val targetUsdPerMile: Double = 1.50,
    val minAcceptanceRatePct: Double = 50.0,
)

data class ParsedOfferFields(
    val payoutUsd: Double? = null,
    val offerMiles: Double? = null,
    val estMinutes: Int? = null,
    val dropoffHint: String? = null,
)

data class OfferEvalResult(
    val payoutUsd: Double,
    val offerMiles: Double,
    val returnDeadheadMiles: Double,
    val totalMiles: Double,
    val cardUsdPerMile: Double,
    val effectiveUsdPerMile: Double,
    val verdict: String,
    val bannerText: String,
)

object OfferTextParser {
    private val FORMAT_CHARS_RE = Regex("""\p{Cf}+""")
    private val WS_RE = Regex("""\s+""")
    private val PAYOUT_RE = Regex("""\$\s*(\d+(?:\.\d{1,2})?)""")
    private val MILES_RE = Regex("""(\d+(?:\.\d+)?)\s*(?:mi|miles?)\b""", RegexOption.IGNORE_CASE)
    private val MINUTES_RE = Regex("""(\d+)\s*(?:min|mins|minutes?)\b""", RegexOption.IGNORE_CASE)
    private val ADDRESS_HINT_RE = Regex(
        """(?:&|,\s*[A-Z]{2}\b|\b(?:Rd|Road|St|Street|Ave|Avenue|Blvd|Boulevard|Dr|Drive|Ln|Lane|Ct|Court|Way|Pkwy|Parkway|Hwy|Highway|Pike|Cir|Circle|Pl|Place)\b)""",
        RegexOption.IGNORE_CASE,
    )
    private val EXCLUDED_SCREEN_HINTS = listOf(
        "earnings activity",
        "send thanks for tip",
        "tip processing",
    )

    private fun cleanText(raw: String): String =
        FORMAT_CHARS_RE.replace(raw, "").replace(WS_RE, " ").trim()

    fun looksLikeOffer(nodes: List<String>): Boolean {
        val cleaned = nodes.map(::cleanText).filter { it.isNotEmpty() }
        if (cleaned.isEmpty()) return false
        val joined = cleaned.joinToString(" ")
        val lower = joined.lowercase()
        if (EXCLUDED_SCREEN_HINTS.any { it in lower }) return false
        val hintText = lower.replace("last delivery trip", "")
        val hasMoney = PAYOUT_RE.containsMatchIn(joined)
        val hasHint = MILES_RE.containsMatchIn(joined) ||
            MINUTES_RE.containsMatchIn(joined) ||
            "accept" in hintText ||
            "exclusive" in hintText ||
            "delivery" in hintText ||
            "trip radar" in hintText ||
            "match" in hintText ||
            "uber request" in hintText
        return hasMoney && hasHint
    }

    fun parse(nodes: List<String>): ParsedOfferFields {
        var payoutUsd: Double? = null
        var offerMiles: Double? = null
        var estMinutes: Int? = null
        var dropoffHint: String? = null

        for (raw in nodes) {
            val text = cleanText(raw)
            if (text.isEmpty()) continue
            if (payoutUsd == null) {
                val m = PAYOUT_RE.find(text)
                val v = m?.groupValues?.getOrNull(1)?.toDoubleOrNull()
                if (v != null && v > 0.0) {
                    payoutUsd = kotlin.math.round(v * 100.0) / 100.0
                }
            }
            if (offerMiles == null) {
                val m = MILES_RE.find(text)
                val v = m?.groupValues?.getOrNull(1)?.toDoubleOrNull()
                if (v != null && v > 0.0) {
                    offerMiles = kotlin.math.round(v * 100.0) / 100.0
                }
            }
            if (estMinutes == null) {
                val m = MINUTES_RE.find(text)
                val v = m?.groupValues?.getOrNull(1)?.toIntOrNull()
                if (v != null && v > 0) {
                    estMinutes = v
                }
            }
            if (ADDRESS_HINT_RE.containsMatchIn(text) && !PAYOUT_RE.containsMatchIn(text)) {
                dropoffHint = text
            }
        }
        return ParsedOfferFields(
            payoutUsd = payoutUsd,
            offerMiles = offerMiles,
            estMinutes = estMinutes,
            dropoffHint = dropoffHint,
        )
    }
}

object OfferEvaluator {
    private const val EARTH_RADIUS_MILES = 3958.7613

    fun haversineMiles(lat1: Double, lon1: Double, lat2: Double, lon2: Double): Double {
        val dLat = Math.toRadians(lat2 - lat1)
        val dLon = Math.toRadians(lon2 - lon1)
        val a = sin(dLat / 2.0).pow(2.0) +
            cos(Math.toRadians(lat1)) * cos(Math.toRadians(lat2)) * sin(dLon / 2.0).pow(2.0)
        return 2.0 * EARTH_RADIUS_MILES * asin(sqrt(a.coerceIn(0.0, 1.0)))
    }

    fun evaluate(
        payoutUsd: Double,
        offerMiles: Double,
        dropoffLat: Double?,
        dropoffLon: Double?,
        config: StagingHubConfig = StagingHubConfig(),
        currentArPct: Double? = null,
    ): OfferEvalResult {
        val returnDeadhead = if (dropoffLat != null && dropoffLon != null) {
            val rawRet = haversineMiles(dropoffLat, dropoffLon, config.lat, config.lon) * config.roadFactor
            round2(max(0.0, rawRet - config.freeRadiusMiles))
        } else {
            0.0
        }
        val totalMiles = round2(offerMiles + returnDeadhead)
        val cardDpm = if (offerMiles > 0.0) round2(payoutUsd / offerMiles) else 0.0
        val effDpm = if (totalMiles > 0.0) round2(payoutUsd / totalMiles) else 0.0

        val verdict = when {
            effDpm < config.floorUsdPerMile -> "SKIP"
            effDpm >= config.targetUsdPerMile -> "TAKE"
            else -> "BORDERLINE"
        }

        val retPart = if (returnDeadhead > 0.0) {
            "+${"%.1f".format(returnDeadhead)} mi ret"
        } else {
            "in-zone"
        }
        var banner = "$verdict $${"%.2f".format(effDpm)}/mi ($${"%.2f".format(payoutUsd)} | ${"%.1f".format(offerMiles)} $retPart)"
        if (verdict == "BORDERLINE" && currentArPct != null) {
            val cushion = currentArPct - config.minAcceptanceRatePct
            val sign = if (cushion >= 0.0) "+" else ""
            banner = "$banner | AR $sign${"%.0f".format(cushion)}%"
        }

        return OfferEvalResult(
            payoutUsd = round2(payoutUsd),
            offerMiles = round2(offerMiles),
            returnDeadheadMiles = returnDeadhead,
            totalMiles = totalMiles,
            cardUsdPerMile = cardDpm,
            effectiveUsdPerMile = effDpm,
            verdict = verdict,
            bannerText = banner,
        )
    }

    private fun round2(v: Double): Double = kotlin.math.round(v * 100.0) / 100.0
}
