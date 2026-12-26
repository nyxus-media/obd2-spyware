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

    @Test
    fun `OpenTankObdSummaryDto and DashboardResponse decode snake_case JSON`() {
        val openTankJson = """
            {
              "since_refuel_utc": "2026-12-24T02:30:31Z",
              "obd_sample_count": 3056,
              "obd_miles": 161.49,
              "obd_raw_maf_gallons": 4.22,
              "obd_cal_maf_gallons": 4.44,
              "obd_mpg": 36.4,
              "distance_source": "obd_odometer",
              "anchor_odometer_miles": 40090.05,
              "latest_odometer_miles": 40251.54,
              "unlogged_refuel_detected": true,
              "unlogged_refuel_utc": "2026-12-20T05:05:55Z",
              "warning": "Unlogged fill-up detected"
            }
        """.trimIndent()
        val openTank = json.decodeFromString<OpenTankObdSummaryDto>(openTankJson)
        assertEquals("obd_odometer", openTank.distanceSource)
        assertEquals(161.49, openTank.obdMiles, 0.01)
        assertEquals(true, openTank.unloggedRefuelDetected)
        assertEquals("Unlogged fill-up detected", openTank.warning)

        val dashJson = """
            {
              "generated_at_utc": "2026-12-25T23:00:00Z",
              "sheets_configured": true,
              "spreadsheet_url": "https://docs.google.com/spreadsheets/d/abc/edit",
              "fuel_efficiency": {
                "days": 30,
                "totals": { "trips": 21, "miles": 1124.28, "gallons": 35.662, "mpg": 31.5 },
                "rolling_tank_mpg": 28.5,
                "calibration": { "calibration_factor": 1.0527, "full_tank_windows_used": 2, "is_calibrated": true },
                "by_speed_band": [
                  { "key": "urban_0_25", "label": "0-25 mph Urban", "miles": 155.3, "gallons": 8.84, "mpg": 17.6, "minutes": 789.5 }
                ],
                "by_category": [
                  { "key": "uber_eats_shift", "label": "Uber Eats Shift", "trips": 12, "miles": 996.5, "gallons": 31.58, "mpg": 31.6, "idle_gallons": 1.98, "cold_start_gallons": 24.0 }
                ],
                "health_status": { "active_anomaly_count": 1, "is_all_clear": false, "summary_label": "Slow Thermostat Warmup Detected", "anomaly_titles": ["Slow Thermostat Warmup Detected"] }
              },
              "uber_eats_weeks": [
                { "week_start_local": "2026-12-14", "week_end_local": "2026-12-20", "delivery_count": 55, "shift_count": 4, "active_hours": 31.27, "gross_earnings_usd": 522.65, "base_fare_usd": 214.17, "tip_usd": 232.48, "oip_insurance_usd": 6.05, "delivery_miles": 402.74, "bookend_miles": 6.94, "net_fuel_cost_usd": 43.2, "cash_flow_net_usd": 479.45, "cash_flow_net_per_hr": 15.33, "data_status": "full_telemetry" }
              ],
              "recent_trips": [
                { "start_utc": "2026-12-25T03:53:00Z", "end_utc": "2026-12-25T08:24:00Z", "duration_minutes": 270.9, "trip_category": "uber_eats_shift", "category_label": "Uber Eats Shift", "destination": "Delivery Shift", "distance_miles": 121.3, "fuel_gallons": 3.563, "mpg": 34.0, "idle_gallons": 0.14, "idle_minutes": 27.5, "restart_count": 12, "weather_temp_c": 4.2 }
              ],
              "refuel_history": {
                "open_tank": { "obd_miles": 161.49, "distance_source": "obd_odometer" },
                "last_odometer": 40090.0,
                "recent_refuels": []
              }
            }
        """.trimIndent()
        val dash = json.decodeFromString<DashboardResponse>(dashJson)
        assertEquals(true, dash.sheetsConfigured)
        assertEquals(31.5, dash.fuelEfficiency.totals.mpg!!, 0.01)
        assertEquals("Delivery Shift", dash.recentTrips[0].destination)
        assertEquals(161.49, dash.refuelHistory.openTank.obdMiles, 0.01)
    }
}
