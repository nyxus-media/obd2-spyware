package com.mazdafuel.advisor.core

import java.time.Instant

sealed class RefuelSubmitOutcome {
    data class ValidationFailed(val errorMessage: String) : RefuelSubmitOutcome()
    data class SubmittedOnline(
        val response: RefuelEntryResponseDto,
        val resetDraft: RefuelDraft,
    ) : RefuelSubmitOutcome()

    data class QueuedOffline(
        val request: RefuelEntryRequestDto,
        val resetDraft: RefuelDraft,
    ) : RefuelSubmitOutcome()
}

class RefuelSubmissionCoordinator(
    private val transport: ApiTransport,
    private val enqueueOffline: suspend (RefuelEntryRequestDto) -> Unit,
    private val draftCache: RefuelDraftCache,
    private val timestampProvider: () -> String = { Instant.now().toString() },
) {
    suspend fun submit(draft: RefuelDraft): RefuelSubmitOutcome {
        val validation = RefuelFormValidator.validate(
            tripMilesRaw = draft.tripMiles,
            displayedMpgRaw = draft.displayedMpg,
            pricePerGalRaw = draft.pricePerGal,
            gallonsRaw = draft.gallons,
            cardUsedRaw = draft.resolvedCardUsed,
            stationRaw = draft.resolvedStation,
            isFullTank = draft.isFullTank,
            timestampIso = timestampProvider(),
        )
        if (!validation.isValid) {
            return RefuelSubmitOutcome.ValidationFailed(
                validation.errorMessage ?: "Invalid refuel entry.",
            )
        }
        val request = validation.request!!
        val res = transport.postRefuel(request)
        val response = res.getOrNull()
        if (response != null) {
            val resetDraft = draftCache.clear()
            return RefuelSubmitOutcome.SubmittedOnline(response = response, resetDraft = resetDraft)
        }
        enqueueOffline(request)
        val resetDraft = draftCache.clear()
        return RefuelSubmitOutcome.QueuedOffline(request = request, resetDraft = resetDraft)
    }
}
