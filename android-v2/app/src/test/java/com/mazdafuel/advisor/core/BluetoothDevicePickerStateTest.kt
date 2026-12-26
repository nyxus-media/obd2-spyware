package com.mazdafuel.advisor.core

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class BluetoothDevicePickerStateTest {
    @Test
    fun `starts collapsed when an adapter address is already selected`() {
        val state = BluetoothDevicePickerState.initial(selectedAddress = "00:1D:A5:68:98:8B")
        assertFalse(state.isExpanded)
    }

    @Test
    fun `starts expanded when no adapter address is selected`() {
        val state = BluetoothDevicePickerState.initial(selectedAddress = "   ")
        assertTrue(state.isExpanded)
    }

    @Test
    fun `scan paired expands, select device collapses, toggle flips`() {
        val initial = BluetoothDevicePickerState.initial(selectedAddress = "00:1D:A5:68:98:8B")
        assertFalse(initial.isExpanded)

        val afterScan = initial.onScanPaired()
        assertTrue(afterScan.isExpanded)

        val afterSelect = afterScan.onSelectDevice()
        assertFalse(afterSelect.isExpanded)

        val afterToggle = afterSelect.onToggle()
        assertTrue(afterToggle.isExpanded)
    }
}
