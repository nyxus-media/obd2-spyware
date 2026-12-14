package com.mazdafuel.advisor.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

class UberNotificationClassifierTest {

    @Test
    fun `classifies uber driver offer pickup dropoff and ignores non-uber packages`() {
        val offer = UberNotificationClassifier.classify(
            packageName = "com.ubercab.driver",
            timestampIso = "2026-12-09T14:05:00Z",
            title = "Delivery Request",
            text = "$9.50 (3.2 mi) - Panera Bread",
        )
        assertNotNull(offer)
        assertEquals("offer", offer?.eventKind)
        assertEquals("com.ubercab.driver", offer?.packageName)

        val pickup = UberNotificationClassifier.classify(
            packageName = "com.ubercab.driver",
            timestampIso = "2026-12-09T14:10:00Z",
            title = "Order ready for pickup",
            text = "Head inside to pick up order",
        )
        assertEquals("pickup", pickup?.eventKind)

        val dropoff = UberNotificationClassifier.classify(
            packageName = "com.ubercab.driver",
            timestampIso = "2026-12-09T14:22:00Z",
            title = "Arrive at dropoff",
            text = "Leave at door",
        )
        assertEquals("dropoff", dropoff?.eventKind)

        val ignored = UberNotificationClassifier.classify(
            packageName = "com.google.android.gm",
            timestampIso = "2026-12-09T14:25:00Z",
            title = "New email",
            text = "Receipt",
        )
        assertNull(ignored)
    }
}
