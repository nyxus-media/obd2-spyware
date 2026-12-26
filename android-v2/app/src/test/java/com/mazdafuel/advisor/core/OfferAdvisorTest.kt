package com.mazdafuel.advisor.core

import java.io.ByteArrayInputStream
import java.util.zip.GZIPInputStream
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class OfferAdvisorTest {
    @Test
    fun `parser detects and extracts payout miles minutes and dropoff`() {
        val nodes = listOf(
            "Exclusive",
            "$11.43",
            "28 min (6.8 mi)",
            "Plank Rd & Central Park Blvd, Fredericksburg, VA",
            "Accept",
        )
        assertTrue(OfferTextParser.looksLikeOffer(nodes))
        val parsed = OfferTextParser.parse(nodes)
        assertEquals(11.43, parsed.payoutUsd!!, 0.01)
        assertEquals(6.8, parsed.offerMiles!!, 0.01)
        assertEquals(28, parsed.estMinutes)
        assertEquals("Plank Rd & Central Park Blvd, Fredericksburg, VA", parsed.dropoffHint)

        assertFalse(OfferTextParser.looksLikeOffer(listOf("You are currently online.")))
        assertFalse(
            OfferTextParser.looksLikeOffer(
                listOf("Last Delivery trip", "$20.85", "18 points", "You're online"),
            ),
        )
        assertTrue(
            OfferTextParser.looksLikeOffer(
                listOf("Last Delivery trip", "$20.85", "Safety Toolkit", "Exclusive", "$11.50", "24 min (5.2 mi)", "Accept"),
            ),
        )
        assertFalse(
            OfferTextParser.looksLikeOffer(
                listOf("Home", "$10.07", "Safety Toolkit", "0.4 mi", "2 min", "Pick up 1 order", "Waybill"),
            ),
        )
        assertFalse(
            OfferTextParser.looksLikeOffer(
                listOf("Home", "$0.00", "Safety Toolkit", "Trip Radar", "0.4 mi", "Finding trips"),
            ),
        )
        assertTrue(
            OfferTextParser.looksLikeOffer(
                listOf("$11.50", "24 min (5.2 mi)", "Wawa"),
            ),
        )
        assertFalse(
            OfferTextParser.looksLikeOffer(
                listOf("Earnings Activity", "$7.86", "\u2068Delivery\u2069 · \u206818 min 22 sec\u2069 · \u20686.33 mi\u2069"),
            ),
        )
    }

    @Test
    fun `parser strips Unicode isolates from miles and minutes`() {
        val nodes = listOf(
            "Exclusive",
            "$7.86",
            "\u2068Delivery\u2069 · \u206818 min 22 sec\u2069 · \u20686.33 mi\u2069",
            "Accept",
        )
        assertTrue(OfferTextParser.looksLikeOffer(nodes))
        val parsed = OfferTextParser.parse(nodes)
        assertEquals(7.86, parsed.payoutUsd!!, 0.01)
        assertEquals(6.33, parsed.offerMiles!!, 0.01)
        assertEquals(18, parsed.estMinutes)
    }

    @Test
    fun `evaluator applies Central Park return deadhead and AR cushion`() {
        val cfg = StagingHubConfig()

        val inZone = OfferEvaluator.evaluate(
            payoutUsd = 10.0,
            offerMiles = 5.0,
            dropoffLat = 38.3016,
            dropoffLon = -77.5096,
            config = cfg,
        )
        assertEquals(0.0, inZone.returnDeadheadMiles, 0.01)
        assertEquals(2.0, inZone.effectiveUsdPerMile, 0.01)
        assertEquals("TAKE", inZone.verdict)

        val outOfZone = OfferEvaluator.evaluate(
            payoutUsd = 10.0,
            offerMiles = 6.0,
            dropoffLat = 38.1745,
            dropoffLon = -77.3865,
            config = cfg,
        )
        assertTrue(outOfZone.returnDeadheadMiles > 10.0)
        assertTrue(outOfZone.effectiveUsdPerMile < 0.75)
        assertEquals("SKIP", outOfZone.verdict)

        val borderline = OfferEvaluator.evaluate(
            payoutUsd = 5.00,
            offerMiles = 5.0,
            dropoffLat = 38.3016,
            dropoffLon = -77.5096,
            config = cfg,
            currentArPct = 62.0,
        )
        assertEquals("BORDERLINE", borderline.verdict)
        assertTrue(borderline.bannerText.contains("AR +12%"))
    }

    @Test
    fun `SyncBatchBuilder encodes offer_captures into gzipped companion payload`() {
        val cap = OfferCaptureDto(
            timestamp = "2026-12-18T03:45:00Z",
            source = "accessibility_node",
            packageName = "com.ubercab.driver",
            displayId = 0,
            rawTextNodes = listOf("$10.00", "5.0 mi"),
            parsedPayoutUsd = 10.0,
            parsedOfferMiles = 5.0,
        )
        val gz = SyncBatchBuilder.encodeGzip(
            samples = emptyList(),
            notifications = emptyList(),
            offerCaptures = listOf(cap),
        )
        val jsonText = GZIPInputStream(ByteArrayInputStream(gz)).bufferedReader().readText()
        assertTrue(jsonText.contains("offer_captures"))
        assertTrue(jsonText.contains("accessibility_node"))
        assertTrue(jsonText.contains("10.0"))
    }

    @Test
    fun `parser recovers missing decimal on OCR payout and strips leading non-ASCII pin glyph`() {
        val droppedDecimal = OfferTextParser.parse(
            listOf("Delivery Exclusive", "$3746", "30 min (11.9 mi) total", "\u00dc Corporate Dr, Stafford", "Accept"),
        )
        assertEquals(37.46, droppedDecimal.payoutUsd!!, 0.001)
        assertEquals("Corporate Dr, Stafford", droppedDecimal.dropoffHint)

        val threeDigitDropped = OfferTextParser.parse(
            listOf("Delivery Exclusive", "$850", "15 min (4.0 mi) total", "\u1ee6 Corporate Dr, Stafford", "Accept"),
        )
        assertEquals(8.50, threeDigitDropped.payoutUsd!!, 0.001)
        assertEquals("Corporate Dr, Stafford", threeDigitDropped.dropoffHint)

        val implausible = OfferTextParser.parse(
            listOf("Delivery Exclusive", "$99999", "15 min (4.0 mi) total", "Accept"),
        )
        assertEquals(null, implausible.payoutUsd)

        val normalDecimal = OfferTextParser.parse(
            listOf("Delivery Exclusive", "$37.46", "30 min (11.9 mi) total", "Accept"),
        )
        assertEquals(37.46, normalDecimal.payoutUsd!!, 0.001)

        val normalLow = OfferTextParser.parse(
            listOf("Delivery Exclusive", "$12.00", "15 min (4.0 mi) total", "Accept"),
        )
        assertEquals(12.00, normalLow.payoutUsd!!, 0.001)
    }
}
