package com.mazdafuel.advisor.core

import kotlin.math.asin
import kotlin.math.cos
import kotlin.math.max
import kotlin.math.pow
import kotlin.math.sin
import kotlin.math.sqrt
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

data class StagingHubConfig(
    val name: String = "Central Park",
    val lat: Double = 38.3016,
    val lon: Double = -77.5096,
    val freeRadiusMiles: Double = 1.5,
    val roadFactor: Double = 1.3,
    val floorUsdPerMile: Double = 0.75,
    val targetUsdPerMile: Double = 1.15,
    val minAcceptanceRatePct: Double = 50.0,
)

data class ParsedOfferFields(
    val payoutUsd: Double? = null,
    val offerMiles: Double? = null,
    val estMinutes: Int? = null,
    val dropoffHint: String? = null,
)

@Serializable
data class OfferEvalResult(
    @SerialName("payout_usd") val payoutUsd: Double,
    @SerialName("offer_miles") val offerMiles: Double,
    @SerialName("return_deadhead_miles") val returnDeadheadMiles: Double,
    @SerialName("total_miles") val totalMiles: Double,
    @SerialName("card_usd_per_mile") val cardUsdPerMile: Double,
    @SerialName("effective_usd_per_mile") val effectiveUsdPerMile: Double,
    val verdict: String,
    @SerialName("banner_text") val bannerText: String,
)

object OfferTextParser {
    private val FORMAT_CHARS_RE = Regex("""\p{Cf}+""")
    private val WS_RE = Regex("""\s+""")
    private val LEADING_OCR_PIN_RE = Regex("""^[^\x00-\x7F]+\s+""")
    private val PAYOUT_RE = Regex("""\$\s*(\d+(?:\.\d{1,2})?)""")
    private val MILES_RE = Regex("""(\d+(?:\.\d+)?)\s*(?:mi|miles?)\b""", RegexOption.IGNORE_CASE)
    private val HOURS_MINUTES_RE = Regex(
        """(\d+)\s*(?:hr|hrs|hour|hours)\s*(?:(\d+)\s*(?:min|mins|minutes?))?\b""",
        RegexOption.IGNORE_CASE,
    )
    private val MINUTES_RE = Regex("""(\d+)\s*(?:min|mins|minutes?)\b""", RegexOption.IGNORE_CASE)
    private val CITY_CONTINUATION_RE = Regex("""^[A-Za-z][A-Za-z.\s,'-]{1,40}(?:\d{5})?$""")
    private val NON_ADDRESS_CONTINUATION_HINTS = listOf(
        "accept",
        "decline",
        "exclusive",
        "customer verification",
        "guaranteed",
        "dropoffs",
        "dropoff",
        "total",
    )
    private val ADDRESS_HINT_RE = Regex(
        """(?:&|,\s*[A-Z]{2}\b|\b(?:Rd|Road|St|Street|Ave|Avenue|Blvd|Boulevard|Dr|Drive|Ln|Lane|Ct|Court|Way|Pkwy|Parkway|Hwy|Highway|Pike|Cir|Circle|Pl|Place)\b)""",
        RegexOption.IGNORE_CASE,
    )
    private val EXCLUDED_SCREEN_HINTS = listOf(
        "earnings activity",
        "send thanks for tip",
        "tip processing",
    )
    private val STRONG_OFFER_HINTS = listOf(
        "accept",
        "exclusive",
        "match",
        "decline",
        "includes expected tip",
        "est. tip",
        "net fare",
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
        if (!hasMoney) return false

        val isNavOrMapChrome = "safety toolkit" in lower ||
            "report a map issue" in lower ||
            "pick up " in lower ||
            "drop off " in lower
        if (isNavOrMapChrome) {
            return STRONG_OFFER_HINTS.any { it in hintText }
        }

        val hasHint = MILES_RE.containsMatchIn(joined) ||
            MINUTES_RE.containsMatchIn(joined) ||
            STRONG_OFFER_HINTS.any { it in hintText } ||
            "delivery" in hintText ||
            "trip radar" in hintText ||
            "uber request" in hintText
        return hasHint
    }

    fun parse(nodes: List<String>): ParsedOfferFields {
        var payoutUsd: Double? = null
        var offerMiles: Double? = null
        var estMinutes: Int? = null
        var dropoffHint: String? = null

        val cleaned = nodes.map(::cleanText).filter { it.isNotEmpty() }
        var i = 0
        while (i < cleaned.size) {
            val text = cleaned[i]
            if (payoutUsd == null) {
                val m = PAYOUT_RE.find(text)
                val raw = m?.groupValues?.getOrNull(1)
                var rawVal = raw?.toDoubleOrNull()
                if (raw != null && rawVal != null) {
                    if (!raw.contains('.') && raw.length >= 3 && rawVal >= 200.0) {
                        rawVal /= 100.0
                    }
                    if (rawVal > 0.0 && rawVal <= 300.0) {
                        payoutUsd = kotlin.math.round(rawVal * 100.0) / 100.0
                    }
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
                val hm = HOURS_MINUTES_RE.find(text)
                if (hm != null) {
                    val hrs = hm.groupValues.getOrNull(1)?.toIntOrNull() ?: 0
                    val mins = hm.groupValues.getOrNull(2)?.toIntOrNull() ?: 0
                    val total = hrs * 60 + mins
                    if (total > 0) estMinutes = total
                } else {
                    val m = MINUTES_RE.find(text)
                    val v = m?.groupValues?.getOrNull(1)?.toIntOrNull()
                    if (v != null && v > 0) {
                        estMinutes = v
                    }
                }
            }
            if (ADDRESS_HINT_RE.containsMatchIn(text) && !PAYOUT_RE.containsMatchIn(text)) {
                var stitched = text
                if (stitched.endsWith(",") && i + 1 < cleaned.size) {
                    val next = cleaned[i + 1]
                    val nextLower = next.lowercase()
                    val isContinuation = !PAYOUT_RE.containsMatchIn(next) &&
                        CITY_CONTINUATION_RE.matches(next) &&
                        NON_ADDRESS_CONTINUATION_HINTS.none { it in nextLower }
                    if (isContinuation) {
                        stitched = "$stitched $next"
                        i++
                    }
                }
                dropoffHint = LEADING_OCR_PIN_RE.replace(stitched, "").trim()
            }
            i++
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
        returnMilesKnown: Boolean = true,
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

        val retPart = when {
            returnDeadhead > 0.0 -> "+${"%.1f".format(returnDeadhead)} mi ret"
            !returnMilesKnown || dropoffLat == null || dropoffLon == null -> "no ret est"
            else -> "in-zone"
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
