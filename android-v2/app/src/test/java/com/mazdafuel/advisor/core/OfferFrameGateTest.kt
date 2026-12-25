package com.mazdafuel.advisor.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class OfferFrameGateTest {
    @Test
    fun `slice 1 detects Uber green Accept and blue Match CTA bars while ignoring dark nav and stray pins`() {
        val darkNav = IntArray(24) { 0xFF141414.toInt() }
        assertFalse(OfferFrameGate.hasActionButtonPixels(darkNav))

        val strayPins = IntArray(24) { 0xFF141414.toInt() }.apply {
            this[2] = 0xFF06C167.toInt()
            this[9] = 0xFF06C167.toInt()
        }
        assertFalse(OfferFrameGate.hasActionButtonPixels(strayPins))

        val acceptBar = IntArray(24) { 0xFF141414.toInt() }.apply {
            for (i in 8..15) this[i] = 0xFF06C167.toInt()
        }
        assertTrue(OfferFrameGate.hasActionButtonPixels(acceptBar))

        val matchBar = IntArray(24) { 0xFF141414.toInt() }.apply {
            for (i in 8..15) this[i] = 0xFF276EF1.toInt()
        }
        assertTrue(OfferFrameGate.hasActionButtonPixels(matchBar))
    }

    @Test
    fun `slice 2 throttles OCR under moderate thermal load and pauses on severe heat`() {
        assertEquals(ThermalPollPolicy(pollDelayMs = 1_000L, allowOcr = true), OfferFrameGate.thermalPolicyFor(0))
        assertEquals(ThermalPollPolicy(pollDelayMs = 1_000L, allowOcr = true), OfferFrameGate.thermalPolicyFor(1))
        assertEquals(ThermalPollPolicy(pollDelayMs = 3_000L, allowOcr = true), OfferFrameGate.thermalPolicyFor(2))
        assertEquals(ThermalPollPolicy(pollDelayMs = 10_000L, allowOcr = false), OfferFrameGate.thermalPolicyFor(3))
        assertEquals(ThermalPollPolicy(pollDelayMs = 10_000L, allowOcr = false), OfferFrameGate.thermalPolicyFor(4))
    }
}
