package com.mazdafuel.advisor.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class RefuelFormValidatorTest {

    @Test
    fun `validates and builds RefuelEntryRequestDto with snake_case JSON parity`() {
        val result = RefuelFormValidator.validate(
            tripMilesRaw = "253.4",
            displayedMpgRaw = "31.5",
            pricePerGalRaw = "3.359",
            gallonsRaw = "8.891",
            cardUsedRaw = "Citi Costco",
            stationRaw = "",
            isFullTank = true,
            timestampIso = "2026-12-14T05:00:00Z",
        )
        assertTrue(result.isValid)
        val req = result.request!!
        assertEquals(253.4, req.tripMiles!!, 0.001)
        assertEquals(31.5, req.displayedMpg!!, 0.001)
        assertEquals(3.359, req.pricePerGal, 0.0001)
        assertEquals(8.891, req.gallons, 0.0001)
        assertEquals("Citi Costco", req.cardUsed)
        assertNull(req.station)
        assertTrue(req.isFullTank)

        val jsonText = SyncBatchBuilder.encodeRefuelJson(req)
        assertTrue(jsonText.contains("\"price_per_gal\":3.359"))
        assertTrue(jsonText.contains("\"trip_miles\":253.4"))
        assertTrue(jsonText.contains("\"displayed_mpg\":31.5"))
        assertTrue(jsonText.contains("\"card_used\":\"Citi Costco\""))
        assertTrue(jsonText.contains("\"is_full_tank\":true"))
    }

    @Test
    fun `rejects missing or non-positive gallons, price, and malformed optional numbers`() {
        val missingPrice = RefuelFormValidator.validate(
            tripMilesRaw = "200",
            displayedMpgRaw = "30",
            pricePerGalRaw = "",
            gallonsRaw = "8.5",
            cardUsedRaw = "AmEx",
            stationRaw = "Shell",
            isFullTank = true,
        )
        assertTrue(!missingPrice.isValid)
        assertNull(missingPrice.request)
        assertTrue(missingPrice.errorMessage!!.contains("price", ignoreCase = true))

        val zeroGallons = RefuelFormValidator.validate(
            tripMilesRaw = "",
            displayedMpgRaw = "",
            pricePerGalRaw = "3.10",
            gallonsRaw = "0",
            cardUsedRaw = "AmEx",
            stationRaw = "",
            isFullTank = false,
        )
        assertTrue(!zeroGallons.isValid)
        assertTrue(zeroGallons.errorMessage!!.contains("gallons", ignoreCase = true))

        val badTripMiles = RefuelFormValidator.validate(
            tripMilesRaw = "abc",
            displayedMpgRaw = "",
            pricePerGalRaw = "3.10",
            gallonsRaw = "8.0",
            cardUsedRaw = "AmEx",
            stationRaw = "",
            isFullTank = true,
        )
        assertTrue(!badTripMiles.isValid)
        assertTrue(badTripMiles.errorMessage!!.contains("trip miles", ignoreCase = true))
    }
}
