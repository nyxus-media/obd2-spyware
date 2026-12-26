package com.mazdafuel.advisor.core

data class BluetoothDevicePickerState(
    val isExpanded: Boolean,
) {
    fun onScanPaired(): BluetoothDevicePickerState = copy(isExpanded = true)

    fun onSelectDevice(): BluetoothDevicePickerState = copy(isExpanded = false)

    fun onToggle(): BluetoothDevicePickerState = copy(isExpanded = !isExpanded)

    companion object {
        fun initial(selectedAddress: String): BluetoothDevicePickerState =
            BluetoothDevicePickerState(isExpanded = selectedAddress.isBlank())
    }
}
