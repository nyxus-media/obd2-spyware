package com.mazdafuel.advisor.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class NtfyBridgeMapperTest {

    private fun baseInput(
        packageName: String = "io.heckel.ntfy",
        notificationKey: String = "0|io.heckel.ntfy|10|null|10123",
        channelId: String? = "ntfy-default",
        isOngoing: Boolean = false,
        flags: Int = 0,
        title: String? = "Low Fuel: 18% (52 mi)",
        text: String? = "Costco Gas - 1.2 mi",
        bigText: String? = null,
        subText: String? = null,
        postTimeMs: Long = 1_766_200_000_000L,
    ) = NtfyNotificationInput(
        packageName = packageName,
        notificationKey = notificationKey,
        channelId = channelId,
        isOngoing = isOngoing,
        flags = flags,
        title = title,
        text = text,
        bigText = bigText,
        subText = subText,
        postTimeMs = postTimeMs,
    )

    @Test
    fun `prefers bigText over truncated text and uses title as senderName`() {
        val result = NtfyBridgeMapper.map(
            baseInput(
                title = "  Low Fuel: 18% (52 mi) -> Costco  ",
                text = "Costco Gas...",
                bigText = "  Costco Gas - 3101 Plank Rd  \n\n  Net: $2.74/gal | Tap Costco Visa  ",
            )
        )
        assertNotNull(result)
        assertEquals("Low Fuel: 18% (52 mi) -> Costco", result?.senderName)
        assertEquals("Costco Gas - 3101 Plank Rd\nNet: $2.74/gal | Tap Costco Visa", result?.messageText)
        assertEquals(1_766_200_000_000L, result?.timestampMs)
    }

    @Test
    fun `title-only and body-only alerts fall back to ntfy senderName`() {
        val titleOnly = NtfyBridgeMapper.map(
            baseInput(title = "Server backup completed", text = null, bigText = "   ")
        )
        assertNotNull(titleOnly)
        assertEquals("ntfy", titleOnly?.senderName)
        assertEquals("Server backup completed", titleOnly?.messageText)

        val bodyOnly = NtfyBridgeMapper.map(
            baseInput(title = "  ", text = "Disk usage at 85%")
        )
        assertNotNull(bodyOnly)
        assertEquals("ntfy", bodyOnly?.senderName)
        assertEquals("Disk usage at 85%", bodyOnly?.messageText)
    }

    @Test
    fun `ignores non-ntfy packages`() {
        assertNull(NtfyBridgeMapper.map(baseInput(packageName = "com.ubercab.driver")))
        assertNull(NtfyBridgeMapper.map(baseInput(packageName = "com.google.android.gm")))
        assertNotNull(NtfyBridgeMapper.map(baseInput(packageName = "io.heckel.ntfy.debug")))
    }

    @Test
    fun `ignores ongoing foreground service group summary and subscriber channel notifications`() {
        assertNull(NtfyBridgeMapper.map(baseInput(isOngoing = true)))
        assertNull(NtfyBridgeMapper.map(baseInput(flags = NtfyBridgeMapper.FLAG_FOREGROUND_SERVICE)))
        assertNull(NtfyBridgeMapper.map(baseInput(flags = NtfyBridgeMapper.FLAG_GROUP_SUMMARY)))
        assertNull(NtfyBridgeMapper.map(baseInput(flags = NtfyBridgeMapper.FLAG_ONGOING_EVENT)))
        assertNull(NtfyBridgeMapper.map(baseInput(channelId = "ntfy-subscriber")))
        assertNull(NtfyBridgeMapper.map(baseInput(channelId = "NTFY-SUBSCRIBER")))
    }

    @Test
    fun `ignores empty title and body`() {
        assertNull(NtfyBridgeMapper.map(baseInput(title = null, text = "   ", bigText = null, subText = "")))
    }

    @Test
    fun `notificationId always lands in 4300 to 4399 including Int MIN_VALUE hash`() {
        val minHashKey = "polygenelubricants"
        assertEquals(Int.MIN_VALUE, minHashKey.hashCode())
        val mapped = NtfyBridgeMapper.map(baseInput(notificationKey = minHashKey))
        assertNotNull(mapped)
        val id = mapped!!.notificationId
        assertTrue("Expected $id in 4300..4399", id in 4300..4399)
    }

    @Test
    fun `truncates long senderName and messageText with ellipsis`() {
        val longTitle = "A".repeat(80)
        val longBody = "B".repeat(450)
        val mapped = NtfyBridgeMapper.map(baseInput(title = longTitle, text = longBody))
        assertNotNull(mapped)
        assertEquals(NtfyBridgeMapper.MAX_SENDER_CHARS, mapped!!.senderName.length)
        assertTrue(mapped.senderName.endsWith("…"))
        assertEquals(NtfyBridgeMapper.MAX_BODY_CHARS, mapped.messageText.length)
        assertTrue(mapped.messageText.endsWith("…"))
    }

    @Test
    fun `deduplicator blocks duplicate within window and allows distinct or expired alerts`() {
        val dedup = NtfyBridgeDeduplicator(windowMs = 10_000L)
        val first = NtfyBridgeMapper.map(baseInput(title = "Fuel", text = "18%"))!!
        val distinct = NtfyBridgeMapper.map(baseInput(title = "Fuel", text = "10%"))!!

        assertTrue(dedup.shouldForward(first, nowMs = 1_000L))
        assertFalse(dedup.shouldForward(first, nowMs = 5_000L))
        assertTrue(dedup.shouldForward(distinct, nowMs = 5_000L))
        assertTrue(dedup.shouldForward(first, nowMs = 11_000L))
    }
}
