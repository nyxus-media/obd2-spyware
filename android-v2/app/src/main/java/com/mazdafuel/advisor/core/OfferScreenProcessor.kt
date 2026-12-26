package com.mazdafuel.advisor.core

import java.text.Normalizer
import java.time.Instant
import java.util.Locale
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

data class GeoPoint(
    val lat: Double,
    val lon: Double,
)

interface DropoffGeocoder {
    suspend fun geocode(addressHint: String): GeoPoint?
}

@Serializable
data class OfferEvalRequestDto(
    @SerialName("payout_usd") val payoutUsd: Double,
    @SerialName("offer_miles") val offerMiles: Double,
    @SerialName("est_minutes") val estMinutes: Int?,
    @SerialName("dropoff_lat") val dropoffLat: Double?,
    @SerialName("dropoff_lon") val dropoffLon: Double?,
    @SerialName("dropoff_hint") val dropoffHint: String?,
    @SerialName("current_ar_pct") val currentArPct: Double?,
)

interface RemoteOfferEvaluator {
    suspend fun evaluate(request: OfferEvalRequestDto): OfferEvalResult?
}

sealed class OfferFrameDecision {
    data object Ignored : OfferFrameDecision()
    data class Alert(
        val eval: OfferEvalResult,
        val capture: OfferCaptureDto,
        val geocodeUsed: Boolean,
    ) : OfferFrameDecision()
}

class OfferScreenProcessor(
    private val geocoder: DropoffGeocoder,
    private val config: StagingHubConfig = StagingHubConfig(),
    private val currentArPct: () -> Double? = { null },
    private val dedupCooldownMs: Long = 60_000L,
    private val remoteEvaluator: RemoteOfferEvaluator? = null,
) {
    private val seenOffers = LinkedHashMap<String, Long>()

    internal fun normalizeHintForDedup(hint: String?): String {
        val decomposed = Normalizer.normalize(hint.orEmpty(), Normalizer.Form.NFD)
        val stripped = DIACRITIC_RE.replace(decomposed, "")
            .lowercase(Locale.US)
            .replace(NON_ALNUM_RE, " ")
            .trim()
        return LEADING_SINGLE_PIN_LETTER_RE.replace(stripped, "")
    }

    suspend fun processOcrFrame(lines: List<String>, nowMs: Long): OfferFrameDecision {
        if (!OfferTextParser.looksLikeOffer(lines)) return OfferFrameDecision.Ignored
        val parsed = OfferTextParser.parse(lines)
        val payout = parsed.payoutUsd ?: return OfferFrameDecision.Ignored
        val miles = parsed.offerMiles ?: return OfferFrameDecision.Ignored

        val hint = parsed.dropoffHint
        val sig = "${"%.2f".format(Locale.US, payout)}|${"%.2f".format(Locale.US, miles)}|${normalizeHintForDedup(hint)}"
        val lastSeen = seenOffers[sig]
        if (lastSeen != null && (nowMs - lastSeen) < dedupCooldownMs) {
            return OfferFrameDecision.Ignored
        }
        seenOffers[sig] = nowMs
        if (seenOffers.size > 32) {
            val iter = seenOffers.entries.iterator()
            while (seenOffers.size > 32 && iter.hasNext()) {
                iter.next()
                iter.remove()
            }
        }

        val geo = if (!hint.isNullOrBlank()) {
            runCatching { geocoder.geocode(hint) }.getOrNull()
        } else {
            null
        }

        val arPct = currentArPct()
        val remoteEval = remoteEvaluator?.let { evaluator ->
            runCatching {
                evaluator.evaluate(
                    OfferEvalRequestDto(
                        payoutUsd = payout,
                        offerMiles = miles,
                        estMinutes = parsed.estMinutes,
                        dropoffLat = geo?.lat,
                        dropoffLon = geo?.lon,
                        dropoffHint = hint,
                        currentArPct = arPct,
                    ),
                )
            }.getOrNull()
        }

        val eval = remoteEval ?: OfferEvaluator.evaluate(
            payoutUsd = payout,
            offerMiles = miles,
            dropoffLat = geo?.lat,
            dropoffLon = geo?.lon,
            config = config,
            currentArPct = arPct,
            returnMilesKnown = (geo != null),
        )

        val capture = OfferCaptureDto(
            timestamp = Instant.ofEpochMilli(nowMs).toString(),
            source = "screen_ocr",
            packageName = "com.ubercab.driver",
            displayId = 0,
            rawTextNodes = lines,
            parsedPayoutUsd = payout,
            parsedOfferMiles = miles,
            parsedEstMinutes = parsed.estMinutes,
            parsedDropoffHint = hint,
            deviceLat = geo?.lat,
            deviceLon = geo?.lon,
        )
        return OfferFrameDecision.Alert(
            eval = eval,
            capture = capture,
            geocodeUsed = geo != null,
        )
    }

    companion object {
        private val DIACRITIC_RE = Regex("""\p{Mn}+""")
        private val NON_ALNUM_RE = Regex("""[^a-z0-9]+""")
        private val LEADING_SINGLE_PIN_LETTER_RE = Regex("""^(?![nsew]\b)[a-z]\s+(?=[a-z])""")
    }
}
