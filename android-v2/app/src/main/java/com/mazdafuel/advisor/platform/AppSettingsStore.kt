package com.mazdafuel.advisor.platform

import android.content.Context
import com.mazdafuel.advisor.core.RefuelDraftStorage
import com.mazdafuel.advisor.core.TripCategory

class AppSettingsStore(context: Context) {
    private val prefs = context.getSharedPreferences("obd2_spyware_prefs", Context.MODE_PRIVATE)

    var serverBaseUrl: String
        get() = prefs.getString("server_base_url", "http://100.64.0.1:8742") ?: "http://100.64.0.1:8742"
        set(value) = prefs.edit().putString("server_base_url", value.trim().trimEnd('/')).apply()

    var apiKey: String
        get() = prefs.getString("api_key", "") ?: ""
        set(value) = prefs.edit().putString("api_key", value.trim()).apply()

    var wifiOnlyBatchSync: Boolean
        get() = prefs.getBoolean("wifi_only_batch_sync", false)
        set(value) = prefs.edit().putBoolean("wifi_only_batch_sync", value).apply()

    var shiftModeActive: Boolean
        get() = prefs.getBoolean("shift_mode_active", false)
        set(value) = prefs.edit().putBoolean("shift_mode_active", value).apply()

    var tripCategory: TripCategory
        get() {
            val raw = prefs.getString("trip_category", TripCategory.PERSONAL_ERRAND.name)
            return runCatching { TripCategory.valueOf(raw ?: "") }
                .getOrDefault(TripCategory.PERSONAL_ERRAND)
        }
        set(value) = prefs.edit().putString("trip_category", value.name).apply()

    var recordingActive: Boolean
        get() = prefs.getBoolean("recording_active", false)
        set(value) = prefs.edit().putBoolean("recording_active", value).apply()

    var obdDeviceAddress: String
        get() = prefs.getString("obd_device_address", "") ?: ""
        set(value) = prefs.edit().putString("obd_device_address", value.trim()).apply()

    var obdDeviceName: String
        get() = prefs.getString("obd_device_name", "") ?: ""
        set(value) = prefs.edit().putString("obd_device_name", value.trim()).apply()

    var passiveOfferCaptureEnabled: Boolean
        get() = prefs.getBoolean("passive_offer_capture_enabled", true)
        set(value) = prefs.edit().putBoolean("passive_offer_capture_enabled", value).apply()

    var mirrorNtfyToAndroidAuto: Boolean
        get() = prefs.getBoolean("mirror_ntfy_to_android_auto", true)
        set(value) = prefs.edit().putBoolean("mirror_ntfy_to_android_auto", value).apply()

    var mirrorNtfyOnlyInCar: Boolean
        get() = prefs.getBoolean("mirror_ntfy_only_in_car", true)
        set(value) = prefs.edit().putBoolean("mirror_ntfy_only_in_car", value).apply()

    var refuelDraftJson: String?
        get() = prefs.getString("refuel_draft_json", null)
        set(value) {
            val editor = prefs.edit()
            if (value == null) editor.remove("refuel_draft_json") else editor.putString("refuel_draft_json", value)
            editor.apply()
        }

    fun asRefuelDraftStorage(): RefuelDraftStorage = object : RefuelDraftStorage {
        override fun read(): String? = refuelDraftJson
        override fun write(value: String) {
            refuelDraftJson = value
        }
        override fun clear() {
            refuelDraftJson = null
        }
    }
}
