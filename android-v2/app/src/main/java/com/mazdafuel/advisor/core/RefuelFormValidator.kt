package com.mazdafuel.advisor.core

import java.time.Instant

data class RefuelValidationResult(
    val request: RefuelEntryRequestDto? = null,
    val errorMessage: String? = null,
) {
    val isValid: Boolean get() = request != null && errorMessage == null
}

object RefuelFormValidator {
    fun validate(
        tripMilesRaw: String,
        displayedMpgRaw: String,
        pricePerGalRaw: String,
        gallonsRaw: String,
        cardUsedRaw: String,
        stationRaw: String,
        isFullTank: Boolean,
        timestampIso: String = Instant.now().toString(),
    ): RefuelValidationResult {
        val price = pricePerGalRaw.trim().toDoubleOrNull()
        if (price == null || !price.isFinite() || price <= 0.0) {
            return RefuelValidationResult(errorMessage = "Enter a valid Gas price ($/gal) greater than 0.")
        }

        val gallons = gallonsRaw.trim().toDoubleOrNull()
        if (gallons == null || !gallons.isFinite() || gallons <= 0.0) {
            return RefuelValidationResult(errorMessage = "Enter valid Gallons greater than 0.")
        }

        val tripMilesTrim = tripMilesRaw.trim()
        val tripMiles = if (tripMilesTrim.isEmpty()) {
            null
        } else {
            val parsed = tripMilesTrim.toDoubleOrNull()
            if (parsed == null || !parsed.isFinite() || parsed <= 0.0) {
                return RefuelValidationResult(errorMessage = "Trip Miles must be a positive number.")
            }
            parsed
        }

        val mpgTrim = displayedMpgRaw.trim()
        val displayedMpg = if (mpgTrim.isEmpty()) {
            null
        } else {
            val parsed = mpgTrim.toDoubleOrNull()
            if (parsed == null || !parsed.isFinite() || parsed <= 0.0) {
                return RefuelValidationResult(errorMessage = "Displayed MPG must be a positive number.")
            }
            parsed
        }

        val card = cardUsedRaw.trim().ifEmpty { null }
        val station = stationRaw.trim().ifEmpty { null }

        return RefuelValidationResult(
            request = RefuelEntryRequestDto(
                timestamp = timestampIso,
                gallons = gallons,
                pricePerGal = price,
                tripMiles = tripMiles,
                displayedMpg = displayedMpg,
                cardUsed = card,
                station = station,
                isFullTank = isFullTank,
            )
        )
    }
}
