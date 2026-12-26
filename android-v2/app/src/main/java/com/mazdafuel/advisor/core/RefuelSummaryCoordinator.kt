package com.mazdafuel.advisor.core

data class RefuelSummaryLoadOutcome(
    val summaryResult: Result<RefuelSummaryResponseDto>,
    val remainingPendingCount: Int,
)

class RefuelSummaryCoordinator(
    private val syncRepository: SyncRepository,
    private val transport: ApiTransport,
) {
    suspend fun loadSummary(isOnWifi: Boolean): RefuelSummaryLoadOutcome {
        val flushResult = syncRepository.flushPending(
            isOnWifi = isOnWifi,
            wifiOnlyEnabled = false,
        )
        val summaryResult = transport.getRefuelSummary()
        return RefuelSummaryLoadOutcome(
            summaryResult = summaryResult,
            remainingPendingCount = flushResult.remainingCount,
        )
    }
}
