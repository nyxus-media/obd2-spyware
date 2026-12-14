package com.mazdafuel.advisor.core

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

@Serializable
enum class TripCategory(val label: String) {
    @SerialName("uber_eats_shift")
    UBER_EATS_SHIFT("Uber Eats Shift"),

    @SerialName("personal_errand")
    PERSONAL_ERRAND("Personal Errand"),

    @SerialName("road_trip")
    ROAD_TRIP("Road Trip"),

    @SerialName("commute")
    COMMUTE("Commute"),
}

@Serializable
data class CompanionSampleDto(
    val timestamp: String,
    @SerialName("baro_hpa") val baroHpa: Double? = null,
    @SerialName("baro_rel_alt_m") val baroRelAltM: Double? = null,
    @SerialName("activity_type") val activityType: String? = null,
    @SerialName("activity_confidence") val activityConfidence: Int? = null,
    @SerialName("accel_harsh_brake_count") val accelHarshBrakeCount: Int = 0,
    @SerialName("accel_harsh_accel_count") val accelHarshAccelCount: Int = 0,
    @SerialName("accel_rms") val accelRms: Double? = null,
    @SerialName("trip_category") val tripCategory: TripCategory = TripCategory.PERSONAL_ERRAND,
    @SerialName("shift_mode_active") val shiftModeActive: Boolean = false,
    val lat: Double? = null,
    val lon: Double? = null,
    @SerialName("speed_mph") val speedMph: Double? = null,
)

@Serializable
data class NotificationEventDto(
    val timestamp: String,
    @SerialName("package_name") val packageName: String,
    @SerialName("event_kind") val eventKind: String,
    val title: String? = null,
    val summary: String? = null,
)

@Serializable
data class CompanionBatchPayload(
    val samples: List<CompanionSampleDto> = emptyList(),
    val notifications: List<NotificationEventDto> = emptyList(),
)

@Serializable
data class BatchAck(
    val status: String = "ok",
    @SerialName("samples_inserted") val samplesInserted: Int = 0,
    @SerialName("samples_skipped") val samplesSkipped: Int = 0,
    @SerialName("notifications_inserted") val notificationsInserted: Int = 0,
    @SerialName("notifications_skipped") val notificationsSkipped: Int = 0,
)

@Serializable
data class CalibrationDto(
    @SerialName("calibration_factor") val calibrationFactor: Double = 1.0,
    @SerialName("full_tank_windows_used") val fullTankWindowsUsed: Int = 0,
    @SerialName("is_calibrated") val isCalibrated: Boolean = false,
)

@Serializable
data class TelemetryReadingDto(
    val timestamp: String,
    @SerialName("fuel_pct") val fuelPct: Double,
    val lat: Double,
    val lon: Double,
    @SerialName("speed_mph") val speedMph: Double = 0.0,
    val rpm: Double? = null,
    @SerialName("coolant_temp_c") val coolantTempC: Double? = null,
    @SerialName("control_module_v") val controlModuleV: Double? = null,
    @SerialName("ltft_pct") val ltftPct: Double? = null,
    @SerialName("maf_gps") val mafGps: Double? = null,
)

@Serializable
data class Summary7dDto(
    val trips: Int = 0,
    val miles: Double = 0.0,
    @SerialName("fuel_gallons") val fuelGallons: Double = 0.0,
    val mpg: Double? = null,
)

@Serializable
data class OverviewResponse(
    @SerialName("alert_level") val alertLevel: String = "OK",
    @SerialName("smoothed_fuel_pct") val smoothedFuelPct: Double? = null,
    @SerialName("estimated_range_miles") val estimatedRangeMiles: Double? = null,
    @SerialName("rolling_tank_mpg") val rollingTankMpg: Double = 26.0,
    @SerialName("latest_reading") val latestReading: TelemetryReadingDto? = null,
    @SerialName("shift_mode_active") val shiftModeActive: Boolean = false,
    @SerialName("trip_category") val tripCategory: TripCategory = TripCategory.PERSONAL_ERRAND,
    val calibration: CalibrationDto = CalibrationDto(),
    @SerialName("active_anomaly_count") val activeAnomalyCount: Int = 0,
    @SerialName("summary_7d") val summary7d: Summary7dDto = Summary7dDto(),
)

@Serializable
data class SpeedBandDto(
    val band: String,
    val miles: Double = 0.0,
    val gallons: Double = 0.0,
    val mpg: Double? = null,
    val seconds: Double = 0.0,
)

@Serializable
data class TripSummaryDto(
    @SerialName("start_utc") val startUtc: String,
    @SerialName("end_utc") val endUtc: String,
    @SerialName("trip_category") val tripCategory: TripCategory,
    @SerialName("shift_mode_active") val shiftModeActive: Boolean = false,
    @SerialName("reconciled_shift") val reconciledShift: Boolean = false,
    @SerialName("fuel_source") val fuelSource: String = "obd_maf",
    @SerialName("distance_miles") val distanceMiles: Double = 0.0,
    @SerialName("fuel_gallons") val fuelGallons: Double = 0.0,
    val mpg: Double? = null,
    @SerialName("idle_gallons") val idleGallons: Double = 0.0,
    @SerialName("idle_seconds") val idleSeconds: Double = 0.0,
    @SerialName("cold_start_gallons") val coldStartGallons: Double = 0.0,
    @SerialName("moving_gallons") val movingGallons: Double = 0.0,
    @SerialName("climb_meters") val climbMeters: Double = 0.0,
    @SerialName("restart_count") val restartCount: Int = 0,
    @SerialName("cold_start_count") val coldStartCount: Int = 0,
    @SerialName("place_label") val placeLabel: String? = null,
    @SerialName("weather_temp_c") val weatherTempC: Double? = null,
    @SerialName("speed_bands") val speedBands: List<SpeedBandDto> = emptyList(),
)

@Serializable
data class TripsResponse(
    val calibration: CalibrationDto = CalibrationDto(),
    @SerialName("total_trips") val totalTrips: Int = 0,
    val trips: List<TripSummaryDto> = emptyList(),
)

@Serializable
data class RoutePointDto(
    val timestamp: String,
    val lat: Double,
    val lon: Double,
    @SerialName("speed_mph") val speedMph: Double = 0.0,
    @SerialName("elevation_m") val elevationM: Double? = null,
)

@Serializable
data class TripDetailResponse(
    val trip: TripSummaryDto,
    @SerialName("route_points") val routePoints: List<RoutePointDto> = emptyList(),
)

@Serializable
data class EfficiencyTotalsDto(
    val trips: Int = 0,
    val miles: Double = 0.0,
    val gallons: Double = 0.0,
    val mpg: Double? = null,
    @SerialName("idle_gallons") val idleGallons: Double = 0.0,
    @SerialName("cold_start_gallons") val coldStartGallons: Double = 0.0,
    @SerialName("moving_gallons") val movingGallons: Double = 0.0,
    @SerialName("climb_meters") val climbMeters: Double = 0.0,
    @SerialName("restart_count") val restartCount: Int = 0,
)

@Serializable
data class CategoryMetricsDto(
    val trips: Int = 0,
    val miles: Double = 0.0,
    val gallons: Double = 0.0,
    val mpg: Double? = null,
    @SerialName("idle_gallons") val idleGallons: Double = 0.0,
    @SerialName("cold_start_gallons") val coldStartGallons: Double = 0.0,
)

@Serializable
data class EfficiencyResponse(
    val days: Int = 30,
    val calibration: CalibrationDto = CalibrationDto(),
    val totals: EfficiencyTotalsDto = EfficiencyTotalsDto(),
    @SerialName("by_speed_band") val bySpeedBand: Map<String, SpeedBandDto> = emptyMap(),
    @SerialName("by_category") val byCategory: Map<String, CategoryMetricsDto> = emptyMap(),
)

@Serializable
data class HealthAnomalyDto(
    @SerialName("anomaly_key") val anomalyKey: String,
    val severity: String,
    val title: String,
    val message: String,
)

@Serializable
data class LtftPointDto(
    val timestamp: String,
    @SerialName("median_warm_ltft_pct") val medianWarmLtftPct: Double,
)

@Serializable
data class VoltagePointDto(
    val timestamp: String,
    @SerialName("resting_voltage_v") val restingVoltageV: Double? = null,
    @SerialName("avg_charging_voltage_v") val avgChargingVoltageV: Double? = null,
)

@Serializable
data class WarmupPointDto(
    val timestamp: String,
    @SerialName("start_coolant_c") val startCoolantC: Double? = null,
    @SerialName("warmup_seconds") val warmupSeconds: Int? = null,
)

@Serializable
data class HealthResponse(
    @SerialName("active_anomalies") val activeAnomalies: List<HealthAnomalyDto> = emptyList(),
    @SerialName("alert_history") val alertHistory: Map<String, String> = emptyMap(),
    @SerialName("ltft_series") val ltftSeries: List<LtftPointDto> = emptyList(),
    @SerialName("voltage_series") val voltageSeries: List<VoltagePointDto> = emptyList(),
    @SerialName("warmup_series") val warmupSeries: List<WarmupPointDto> = emptyList(),
)

@Serializable
data class TimelineImportResponse(
    @SerialName("visits_parsed") val visitsParsed: Int = 0,
    val inserted: Int = 0,
    val updated: Int = 0,
    @SerialName("skipped_unchanged") val skippedUnchanged: Int = 0,
)
