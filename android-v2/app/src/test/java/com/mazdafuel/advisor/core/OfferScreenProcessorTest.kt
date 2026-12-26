package com.mazdafuel.advisor.core

import java.io.ByteArrayInputStream
import java.util.zip.GZIPInputStream
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

private class FakeDropoffGeocoder(
    private val handler: (String) -> GeoPoint?,
) : DropoffGeocoder {
    var callCount: Int = 0
    val queries = mutableListOf<String>()

    override suspend fun geocode(addressHint: String): GeoPoint? {
        callCount++
        queries.add(addressHint)
        return handler(addressHint)
    }
}

class OfferScreenProcessorTest {
    private val realCardLines = listOf(
        "Package (3)",
        "Exclusive",
        "$29.04",
        "Guaranteed (incl. tip)",
        "Customer verification",
        "1 hr 22 min (35.0 mi) total",
        "LOWE'S OF SPOTSYLVANIA COUNTY, VA",
        "2 dropoffs",
        "Ashburn Ln & United States Highway 17 S,",
        "Fredericksburg",
        "Customer verification",
        "Accept",
    )

    @Test
    fun `slice 1 parses real multi-stop offer card and computes Central Park return deadhead`() = runTest {
        val geocoder = FakeDropoffGeocoder { hint ->
            if (hint == "Ashburn Ln & United States Highway 17 S, Fredericksburg") {
                GeoPoint(38.395, -77.595)
            } else {
                null
            }
        }
        val processor = OfferScreenProcessor(geocoder = geocoder)

        val decision = processor.processOcrFrame(realCardLines, nowMs = 1_000L)

        assertTrue("Expected Alert, got $decision", decision is OfferFrameDecision.Alert)
        val alert = decision as OfferFrameDecision.Alert
        assertEquals(29.04, alert.eval.payoutUsd, 0.01)
        assertEquals(35.0, alert.eval.offerMiles, 0.01)
        assertEquals("SKIP", alert.eval.verdict)
        assertTrue(alert.eval.returnDeadheadMiles > 5.0)
        assertTrue(alert.eval.effectiveUsdPerMile < 0.75)
        assertTrue(alert.geocodeUsed)
        assertEquals("screen_ocr", alert.capture.source)
        assertEquals(82, alert.capture.parsedEstMinutes)
        assertEquals("Ashburn Ln & United States Highway 17 S, Fredericksburg", alert.capture.parsedDropoffHint)
    }

    @Test
    fun `slice 2 deduplicates repeated frames within cooldown and alerts immediately for new offer`() = runTest {
        val geocoder = FakeDropoffGeocoder { GeoPoint(38.3016, -77.5096) }
        val processor = OfferScreenProcessor(geocoder = geocoder, dedupCooldownMs = 60_000L)

        val first = processor.processOcrFrame(realCardLines, nowMs = 1_000L)
        assertTrue(first is OfferFrameDecision.Alert)
        assertEquals(1, geocoder.callCount)

        val dup = processor.processOcrFrame(realCardLines, nowMs = 2_000L)
        assertEquals(OfferFrameDecision.Ignored, dup)
        assertEquals(1, geocoder.callCount)

        val newCard = listOf(
            "Exclusive",
            "$12.00",
            "15 min (4.0 mi) total",
            "Carl D Silver Pkwy, Fredericksburg",
            "Accept",
        )
        val second = processor.processOcrFrame(newCard, nowMs = 3_000L)
        assertTrue(second is OfferFrameDecision.Alert)
        assertEquals("TAKE", (second as OfferFrameDecision.Alert).eval.verdict)
        assertEquals(2, geocoder.callCount)

        val afterCooldown = processor.processOcrFrame(realCardLines, nowMs = 65_000L)
        assertTrue(afterCooldown is OfferFrameDecision.Alert)
        assertEquals(3, geocoder.callCount)
    }

    @Test
    fun `slice 3 falls back to card-only dollar per mile marked no ret est when geocoder fails or returns null`() = runTest {
        val nullProcessor = OfferScreenProcessor(geocoder = FakeDropoffGeocoder { null })
        val nullDecision = nullProcessor.processOcrFrame(realCardLines, nowMs = 1_000L) as OfferFrameDecision.Alert
        assertTrue(!nullDecision.geocodeUsed)
        assertEquals(0.0, nullDecision.eval.returnDeadheadMiles, 0.01)
        assertEquals(nullDecision.eval.cardUsdPerMile, nullDecision.eval.effectiveUsdPerMile, 0.01)
        assertTrue(nullDecision.eval.bannerText.contains("no ret est"))
        assertTrue(!nullDecision.eval.bannerText.contains("in-zone"))

        val throwingProcessor = OfferScreenProcessor(
            geocoder = FakeDropoffGeocoder { throw RuntimeException("offline") },
        )
        val errDecision = throwingProcessor.processOcrFrame(realCardLines, nowMs = 1_000L) as OfferFrameDecision.Alert
        assertTrue(!errDecision.geocodeUsed)
        assertEquals(0.0, errDecision.eval.returnDeadheadMiles, 0.01)
        assertTrue(errDecision.eval.bannerText.contains("no ret est"))
    }

    @Test
    fun `slice 4 ignores non-offer screens and cards missing miles without calling geocoder`() = runTest {
        val geocoder = FakeDropoffGeocoder { GeoPoint(38.3016, -77.5096) }
        val processor = OfferScreenProcessor(geocoder = geocoder)

        val homeMap = listOf("Last Delivery trip", "$20.85", "18 points", "You're online")
        val activeNav = listOf("Home", "$10.07", "Safety Toolkit", "0.4 mi", "2 min", "Pick up 1 order", "Waybill")
        val earningsActivity = listOf("Earnings Activity", "$7.86", "Delivery · 18 min · 6.33 mi")
        val missingMiles = listOf("Exclusive", "$15.00", "Accept")

        for ((idx, screen) in listOf(homeMap, activeNav, earningsActivity, missingMiles).withIndex()) {
            val res = processor.processOcrFrame(screen, nowMs = 1_000L + idx * 100L)
            assertEquals("Expected Ignored for screen #$idx", OfferFrameDecision.Ignored, res)
        }
        assertEquals(0, geocoder.callCount)
    }

    @Test
    fun `slice 5 formats borderline offer with acceptance rate cushion`() = runTest {
        val processor = OfferScreenProcessor(
            geocoder = FakeDropoffGeocoder { GeoPoint(38.3016, -77.5096) },
            currentArPct = { 63.0 },
        )
        val borderlineCard = listOf(
            "Exclusive",
            "$5.00",
            "15 min (5.0 mi) total",
            "Carl D Silver Pkwy, Fredericksburg",
            "Accept",
        )
        val decision = processor.processOcrFrame(borderlineCard, nowMs = 1_000L) as OfferFrameDecision.Alert
        assertEquals("BORDERLINE", decision.eval.verdict)
        assertTrue(decision.eval.bannerText.contains("AR +13%"))
    }

    @Test
    fun `slice 6 SyncBatchBuilder serializes screen_ocr capture to companion batch schema`() = runTest {
        val processor = OfferScreenProcessor(
            geocoder = FakeDropoffGeocoder { GeoPoint(38.395, -77.595) },
        )
        val alert = processor.processOcrFrame(realCardLines, nowMs = 1_000L) as OfferFrameDecision.Alert
        val gz = SyncBatchBuilder.encodeGzip(
            samples = emptyList(),
            notifications = emptyList(),
            offerCaptures = listOf(alert.capture),
        )
        val jsonText = GZIPInputStream(ByteArrayInputStream(gz)).bufferedReader().readText()
        assertTrue(jsonText.contains("screen_ocr"))
        assertTrue(jsonText.contains("29.04"))
        assertTrue(jsonText.contains("35.0"))
        assertTrue(jsonText.contains("82"))
        assertTrue(jsonText.contains("Ashburn Ln & United States Highway 17 S, Fredericksburg"))
    }

    @Test
    fun `slice 7 prefers PC contextual verdict when reachable and falls back locally on failure`() = runTest {
        val staffordCard = listOf(
            "Exclusive",
            "$11.00",
            "25 min (11.0 mi) total",
            "Garrisonville Rd, Stafford",
            "Accept",
        )
        val pcEval = OfferEvalResult(
            payoutUsd = 11.0,
            offerMiles = 11.0,
            returnDeadheadMiles = 1.9,
            totalMiles = 12.9,
            cardUsdPerMile = 1.0,
            effectiveUsdPerMile = 0.85,
            verdict = "BORDERLINE",
            bannerText = "BORDERLINE $0.85/mi ($11.00 | 11.0 mi, stay Stafford • 2.6h left)",
        )
        val onlineProcessor = OfferScreenProcessor(
            geocoder = FakeDropoffGeocoder { GeoPoint(38.474, -77.415) },
            remoteEvaluator = object : RemoteOfferEvaluator {
                override suspend fun evaluate(request: OfferEvalRequestDto): OfferEvalResult = pcEval
            },
        )
        val onlineRes = onlineProcessor.processOcrFrame(staffordCard, nowMs = 1_000L) as OfferFrameDecision.Alert
        assertEquals(pcEval.bannerText, onlineRes.eval.bannerText)

        val offlineProcessor = OfferScreenProcessor(
            geocoder = FakeDropoffGeocoder { GeoPoint(38.474, -77.415) },
            remoteEvaluator = object : RemoteOfferEvaluator {
                override suspend fun evaluate(request: OfferEvalRequestDto): OfferEvalResult? {
                    throw RuntimeException("Tailscale offline")
                }
            },
        )
        val fallbackRes = offlineProcessor.processOcrFrame(staffordCard, nowMs = 1_000L) as OfferFrameDecision.Alert
        assertEquals("SKIP", fallbackRes.eval.verdict)
        assertTrue(fallbackRes.eval.returnDeadheadMiles > 10.0)
    }

    @Test
    fun `slice 8 deduplicates real 6237-6239 OCR decimal drop and diacritic pin jitter`() = runTest {
        val geocoder = FakeDropoffGeocoder { GeoPoint(38.474, -77.415) }
        val processor = OfferScreenProcessor(geocoder = geocoder, dedupCooldownMs = 60_000L)

        val frame6237 = listOf(
            "Y? Delivery",
            "95",
            "Exclusive",
            "$37.46",
            "Guaranteed (incl. tip)",
            "O 30 min (11.9 mi) total",
            "Burger King (269 Garrisonvile Road)",
            "\u1ee6 Corporate Dr, Stafford",
            "Accept",
            "X",
        )
        val frame6238 = listOf(
            "95",
            "Y? Delivery Exclusive",
            "$3746",
            "Guaranteed (incl. tip)",
            "O 30 min (11.9 mi) total",
            "Burger King (269 Garrisonville Road)",
            "\u00dc Corporate Dr, Stafford",
            "Accept",
            "X",
        )
        val frame6239 = listOf(
            "95",
            "Y? Delivery Exclusive",
            "$37.46",
            "Guaranteed (incl. tip)",
            ") 30 min (11.9 mi) total",
            "Burger King (269 Garrisonville Road)",
            "\u00dc Corporate Dr, Stafford",
            "Accept",
            "X",
        )

        val first = processor.processOcrFrame(frame6237, nowMs = 10_000L)
        assertTrue("Expected Alert for frame 6237, got $first", first is OfferFrameDecision.Alert)
        val alert = first as OfferFrameDecision.Alert
        assertEquals(37.46, alert.eval.payoutUsd, 0.001)
        assertEquals("Corporate Dr, Stafford", alert.capture.parsedDropoffHint)
        assertEquals(1, geocoder.callCount)

        val second = processor.processOcrFrame(frame6238, nowMs = 15_000L)
        assertEquals(OfferFrameDecision.Ignored, second)
        assertEquals(1, geocoder.callCount)

        val third = processor.processOcrFrame(frame6239, nowMs = 17_000L)
        assertEquals(OfferFrameDecision.Ignored, third)
        assertEquals(1, geocoder.callCount)

        // Leading single non-cardinal letter OCR pin jitter deduplicates; cardinal directions stay distinct.
        val pinJitter = listOf(
            "Delivery Exclusive",
            "$37.46",
            "30 min (11.9 mi) total",
            "O Corporate Dr, Stafford",
            "Accept",
        )
        assertEquals(OfferFrameDecision.Ignored, processor.processOcrFrame(pinJitter, nowMs = 18_000L))
        assertEquals(1, geocoder.callCount)

        val northMain = listOf("Exclusive", "$10.00", "15 min (5.0 mi) total", "N Main St", "Accept")
        val southMain = listOf("Exclusive", "$10.00", "15 min (5.0 mi) total", "S Main St", "Accept")
        assertTrue(processor.processOcrFrame(northMain, nowMs = 20_000L) is OfferFrameDecision.Alert)
        assertTrue(processor.processOcrFrame(southMain, nowMs = 21_000L) is OfferFrameDecision.Alert)
        assertEquals(3, geocoder.callCount)
    }
}
