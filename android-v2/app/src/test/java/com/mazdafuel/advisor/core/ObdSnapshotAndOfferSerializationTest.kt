package com.mazdafuel.advisor.core

import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

class ObdSnapshotAndOfferSerializationTest {
    private val json = Json { ignoreUnknownKeys = true }

    @Test
    fun `ObdSnapshot fromOverview derives snapshot without second request`() {
        val emptyOverview = OverviewResponse(alertLevel = "OK", latestReading = null)
        assertNull(ObdSnapshot.fromOverview(emptyOverview))

        val reading = TelemetryReadingDto(
            timestamp = "2026-12-18T14:00:00Z",
            fuelPct = 62.5,
            lat = 38.3016,
            lon = -77.5096,
            speedMph = 35.0,
            source = "vlinker_fd_v2",
            rpm = 1950.0,
            coolantTempC = 89.0,
            controlModuleV = 14.2,
        )
        val overview = OverviewResponse(
            alertLevel = "LOW",
            smoothedFuelPct = 61.0,
            estimatedRangeMiles = 185.0,
            latestReading = reading,
        )
        val snap = ObdSnapshot.fromOverview(overview)
        assertNotNull(snap)
        assertEquals(61.0, snap!!.fuelPct!!, 0.01)
        assertEquals(185.0, snap.rangeMiles!!, 0.01)
        assertEquals(89.0, snap.coolantTempC!!, 0.01)
        assertEquals(14.2, snap.voltageV!!, 0.01)
        assertEquals(1950.0, snap.rpm!!, 0.01)
        assertEquals(35.0, snap.speedMph!!, 0.01)
        assertEquals("LOW", snap.alertLevel)
        assertEquals("vlinker_fd_v2", snap.source)

        val fallbackSnap = ObdSnapshot.fromOverview(
            overview.copy(latestReading = reading.copy(source = null)),
        )
        assertEquals("obd_server", fallbackSnap!!.source)
    }

    @Test
    fun `OfferEvalRequestDto and OfferEvalResult roundtrip snake_case JSON`() {
        val req = OfferEvalRequestDto(
            payoutUsd = 11.5,
            offerMiles = 8.0,
            estMinutes = 22,
            dropoffLat = 38.474,
            dropoffLon = -77.415,
            dropoffHint = "Garrisonville Rd, Stafford",
            currentArPct = 58.0,
        )
        val encoded = json.encodeToString(req)
        assertEquals(true, encoded.contains("\"payout_usd\":11.5"))
        assertEquals(true, encoded.contains("\"offer_miles\":8.0"))
        assertEquals(true, encoded.contains("\"est_minutes\":22"))

        val serverResponseJson = """
            {
              "payout_usd": 11.5,
              "offer_miles": 8.0,
              "return_deadhead_miles": 2.4,
              "total_miles": 10.4,
              "card_usd_per_mile": 1.44,
              "effective_usd_per_mile": 1.11,
              "verdict": "BORDERLINE",
              "banner_text": "BORDERLINE $1.11/mi ($11.50 | 8.0 mi, stay Stafford)",
              "strategy": "stay_hub",
              "recommended_hub": "Stafford",
              "minutes_left_in_shift": 150
            }
        """.trimIndent()
        val parsed = json.decodeFromString<OfferEvalResult>(serverResponseJson)
        assertEquals(11.5, parsed.payoutUsd, 0.01)
        assertEquals(2.4, parsed.returnDeadheadMiles, 0.01)
        assertEquals(10.4, parsed.totalMiles, 0.01)
        assertEquals(1.44, parsed.cardUsdPerMile, 0.01)
        assertEquals(1.11, parsed.effectiveUsdPerMile, 0.01)
        assertEquals("BORDERLINE", parsed.verdict)
    }
}
