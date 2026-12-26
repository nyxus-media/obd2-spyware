package com.mazdafuel.advisor.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class BannerChannelHealthTest {
    @Test
    fun `both channels at IMPORTANCE_HIGH and notifications enabled reports healthy`() {
        val health = BannerChannelHealth.evaluate(
            notificationsEnabled = true,
            offerChannelId = "offer_advisor_aa_v2",
            offerChannelImportance = BannerChannelHealth.IMPORTANCE_HIGH,
            ntfyChannelId = "ntfy_bridge_aa_v1",
            ntfyChannelImportance = BannerChannelHealth.IMPORTANCE_HIGH,
        )
        assertFalse(health.hasIssue)
        assertTrue(health.offerChannel.isHealthy)
        assertTrue(health.ntfyChannel.isHealthy)
        assertTrue(health.degradedChannels.isEmpty())
    }

    @Test
    fun `downgraded offer channel reports issue and lists only offer channel`() {
        val health = BannerChannelHealth.evaluate(
            notificationsEnabled = true,
            offerChannelId = "offer_advisor_aa_v2",
            offerChannelImportance = 3,
            ntfyChannelId = "ntfy_bridge_aa_v1",
            ntfyChannelImportance = BannerChannelHealth.IMPORTANCE_HIGH,
        )
        assertTrue(health.hasIssue)
        assertFalse(health.offerChannel.isHealthy)
        assertTrue(health.ntfyChannel.isHealthy)
        assertEquals(listOf("offer_advisor_aa_v2"), health.degradedChannels.map { it.channelId })
    }

    @Test
    fun `downgraded ntfy channel reports issue and lists only ntfy channel`() {
        val health = BannerChannelHealth.evaluate(
            notificationsEnabled = true,
            offerChannelId = "offer_advisor_aa_v2",
            offerChannelImportance = BannerChannelHealth.IMPORTANCE_HIGH,
            ntfyChannelId = "ntfy_bridge_aa_v1",
            ntfyChannelImportance = 2,
        )
        assertTrue(health.hasIssue)
        assertTrue(health.offerChannel.isHealthy)
        assertFalse(health.ntfyChannel.isHealthy)
        assertEquals(listOf("ntfy_bridge_aa_v1"), health.degradedChannels.map { it.channelId })
    }

    @Test
    fun `disabled app notifications reports issue`() {
        val health = BannerChannelHealth.evaluate(
            notificationsEnabled = false,
            offerChannelId = "offer_advisor_aa_v2",
            offerChannelImportance = BannerChannelHealth.IMPORTANCE_HIGH,
            ntfyChannelId = "ntfy_bridge_aa_v1",
            ntfyChannelImportance = BannerChannelHealth.IMPORTANCE_HIGH,
        )
        assertTrue(health.hasIssue)
        assertFalse(health.notificationsEnabled)
    }
}
