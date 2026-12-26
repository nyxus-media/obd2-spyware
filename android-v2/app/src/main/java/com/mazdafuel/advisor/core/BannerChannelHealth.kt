package com.mazdafuel.advisor.core

data class BannerChannelStatus(
    val channelId: String,
    val label: String,
    val importance: Int,
) {
    val isHealthy: Boolean
        get() = importance >= BannerChannelHealth.IMPORTANCE_HIGH
}

data class BannerChannelHealth(
    val notificationsEnabled: Boolean,
    val offerChannel: BannerChannelStatus,
    val ntfyChannel: BannerChannelStatus,
) {
    val degradedChannels: List<BannerChannelStatus>
        get() = listOf(offerChannel, ntfyChannel).filter { !it.isHealthy }

    val hasIssue: Boolean
        get() = !notificationsEnabled || degradedChannels.isNotEmpty()

    companion object {
        const val IMPORTANCE_HIGH = 4

        fun evaluate(
            notificationsEnabled: Boolean,
            offerChannelId: String,
            offerChannelImportance: Int,
            ntfyChannelId: String,
            ntfyChannelImportance: Int,
        ): BannerChannelHealth = BannerChannelHealth(
            notificationsEnabled = notificationsEnabled,
            offerChannel = BannerChannelStatus(
                channelId = offerChannelId,
                label = "Offer Advisor (Android Auto)",
                importance = offerChannelImportance,
            ),
            ntfyChannel = BannerChannelStatus(
                channelId = ntfyChannelId,
                label = "ntfy Alerts (Android Auto)",
                importance = ntfyChannelImportance,
            ),
        )
    }
}
