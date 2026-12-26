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
data class OfferCaptureDto(
    val timestamp: String,
    val source: String,
    @SerialName("package_name") val packageName: String,
    @SerialName("display_id") val displayId: Int = 0,
    @SerialName("raw_text_nodes") val rawTextNodes: List<String> = emptyList(),
    @SerialName("raw_node_ids") val rawNodeIds: List<String> = emptyList(),
    @SerialName("extras_json") val extrasJson: String? = null,
    @SerialName("parsed_payout_usd") val parsedPayoutUsd: Double? = null,
    @SerialName("parsed_offer_miles") val parsedOfferMiles: Double? = null,
    @SerialName("parsed_est_minutes") val parsedEstMinutes: Int? = null,
    @SerialName("parsed_dropoff_hint") val parsedDropoffHint: String? = null,
    @SerialName("device_lat") val deviceLat: Double? = null,
    @SerialName("device_lon") val deviceLon: Double? = null,
)

@Serializable
data class CompanionBatchPayload(
    val samples: List<CompanionSampleDto> = emptyList(),
    val notifications: List<NotificationEventDto> = emptyList(),
    @SerialName("offer_captures") val offerCaptures: List<OfferCaptureDto> = emptyList(),
)

@Serializable
data class BatchAck(
    val status: String = "ok",
    @SerialName("samples_inserted") val samplesInserted: Int = 0,
    @SerialName("samples_skipped") val samplesSkipped: Int = 0,
    @SerialName("notifications_inserted") val notificationsInserted: Int = 0,
    @SerialName("notifications_skipped") val notificationsSkipped: Int = 0,
    @SerialName("offers_inserted") val offersInserted: Int = 0,
    @SerialName("offers_skipped") val offersSkipped: Int = 0,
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
    val bearing: Double? = null,
    @SerialName("speed_mph") val speedMph: Double = 0.0,
    val source: String? = "vlinker_fd_v2",
    @SerialName("raw_pid") val rawPid: String? = null,
    @SerialName("maf_gps") val mafGps: Double? = null,
    @SerialName("commanded_lambda") val commandedLambda: Double? = null,
    @SerialName("stft_pct") val stftPct: Double? = null,
    @SerialName("ltft_pct") val ltftPct: Double? = null,
    @SerialName("fuel_rate_lph") val fuelRateLph: Double? = null,
    val rpm: Double? = null,
    @SerialName("engine_load_pct") val engineLoadPct: Double? = null,
    @SerialName("coolant_temp_c") val coolantTempC: Double? = null,
    @SerialName("intake_air_temp_c") val intakeAirTempC: Double? = null,
    @SerialName("ambient_temp_c") val ambientTempC: Double? = null,
    @SerialName("throttle_pct") val throttlePct: Double? = null,
    @SerialName("run_time_sec") val runTimeSec: Int? = null,
    @SerialName("dist_since_clear_km") val distSinceClearKm: Double? = null,
    @SerialName("odometer_km") val odometerKm: Double? = null,
    @SerialName("control_module_v") val controlModuleV: Double? = null,
    @SerialName("gps_altitude_m") val gpsAltitudeM: Double? = null,
    @SerialName("gps_accuracy_m") val gpsAccuracyM: Double? = null,
)

@Serializable
data class TelemetryBatchPayload(
    val readings: List<TelemetryReadingDto> = emptyList(),
)

@Serializable
data class TelemetryBatchAck(
    val status: String = "ok",
    val inserted: Int = 0,
    val updated: Int = 0,
    @SerialName("skipped_duplicate") val skippedDuplicate: Int = 0,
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

@Serializable
data class SheetTabDto(
    val name: String,
    val gid: Long = 0L,
    val url: String = "",
)

@Serializable
data class SheetPreviewResponse(
    val configured: Boolean = false,
    @SerialName("spreadsheet_title") val spreadsheetTitle: String = "",
    @SerialName("active_tab") val activeTab: String = "",
    @SerialName("active_url") val activeUrl: String = "",
    @SerialName("available_tabs") val availableTabs: List<SheetTabDto> = emptyList(),
    val rows: List<List<String>> = emptyList(),
)

@Serializable
data class SheetSyncResponse(
    val synced: Boolean = false,
    @SerialName("trips_synced") val tripsSynced: Int = 0,
    @SerialName("spreadsheet_url") val spreadsheetUrl: String = "",
)

@Serializable
data class RefuelEntryRequestDto(
    val timestamp: String? = null,
    val gallons: Double,
    @SerialName("price_per_gal") val pricePerGal: Double,
    @SerialName("trip_miles") val tripMiles: Double? = null,
    val odometer: Double? = null,
    @SerialName("displayed_mpg") val displayedMpg: Double? = null,
    @SerialName("card_used") val cardUsed: String? = null,
    val station: String? = null,
    @SerialName("is_full_tank") val isFullTank: Boolean = true,
)

@Serializable
data class RefuelComparisonDto(
    @SerialName("refuel_timestamp") val refuelTimestamp: String,
    @SerialName("window_start_utc") val windowStartUtc: String,
    val station: String = "",
    @SerialName("card_used") val cardUsed: String? = null,
    @SerialName("is_full_tank") val isFullTank: Boolean = true,
    @SerialName("manual_trip_miles") val manualTripMiles: Double? = null,
    @SerialName("manual_odometer") val manualOdometer: Double? = null,
    @SerialName("manual_gallons") val manualGallons: Double = 0.0,
    @SerialName("manual_mpg") val manualMpg: Double? = null,
    @SerialName("displayed_mpg") val displayedMpg: Double? = null,
    @SerialName("manual_price_per_gal") val manualPricePerGal: Double = 0.0,
    @SerialName("manual_cost_usd") val manualCostUsd: Double = 0.0,
    @SerialName("obd_sample_count") val obdSampleCount: Int = 0,
    @SerialName("obd_miles") val obdMiles: Double = 0.0,
    @SerialName("obd_raw_maf_gallons") val obdRawMafGallons: Double = 0.0,
    @SerialName("obd_cal_maf_gallons") val obdCalMafGallons: Double = 0.0,
    @SerialName("obd_fuel_level_drop_gallons") val obdFuelLevelDropGallons: Double? = null,
    @SerialName("obd_mpg") val obdMpg: Double? = null,
    @SerialName("obd_est_cost_usd") val obdEstCostUsd: Double? = null,
    @SerialName("miles_delta") val milesDelta: Double? = null,
    @SerialName("gallons_delta") val gallonsDelta: Double? = null,
    @SerialName("gallons_error_pct") val gallonsErrorPct: Double? = null,
    @SerialName("mpg_delta") val mpgDelta: Double? = null,
    @SerialName("cost_delta_usd") val costDeltaUsd: Double? = null,
    @SerialName("implied_calibration_factor") val impliedCalibrationFactor: Double? = null,
    @SerialName("coverage_status") val coverageStatus: String = "No OBD2",
    @SerialName("distance_source") val distanceSource: String = "none",
)

@Serializable
data class OpenTankObdSummaryDto(
    @SerialName("since_refuel_utc") val sinceRefuelUtc: String? = null,
    @SerialName("obd_sample_count") val obdSampleCount: Int = 0,
    @SerialName("obd_miles") val obdMiles: Double = 0.0,
    @SerialName("obd_raw_maf_gallons") val obdRawMafGallons: Double = 0.0,
    @SerialName("obd_cal_maf_gallons") val obdCalMafGallons: Double = 0.0,
    @SerialName("obd_mpg") val obdMpg: Double? = null,
    @SerialName("distance_source") val distanceSource: String = "none",
    @SerialName("anchor_odometer_miles") val anchorOdometerMiles: Double? = null,
    @SerialName("latest_odometer_miles") val latestOdometerMiles: Double? = null,
    @SerialName("unlogged_refuel_detected") val unloggedRefuelDetected: Boolean = false,
    @SerialName("unlogged_refuel_utc") val unloggedRefuelUtc: String? = null,
    val warning: String? = null,
)

@Serializable
data class DashboardSpeedBandDto(
    val key: String = "",
    val label: String = "",
    val miles: Double = 0.0,
    val gallons: Double = 0.0,
    val mpg: Double? = null,
    val minutes: Double = 0.0,
)

@Serializable
data class DashboardCategoryDto(
    val key: String = "",
    val label: String = "",
    val trips: Int = 0,
    val miles: Double = 0.0,
    val gallons: Double = 0.0,
    val mpg: Double? = null,
    @SerialName("idle_gallons") val idleGallons: Double = 0.0,
    @SerialName("cold_start_gallons") val coldStartGallons: Double = 0.0,
)

@Serializable
data class DashboardHealthStatusDto(
    @SerialName("active_anomaly_count") val activeAnomalyCount: Int = 0,
    @SerialName("is_all_clear") val isAllClear: Boolean = true,
    @SerialName("summary_label") val summaryLabel: String = "All clear",
    @SerialName("anomaly_titles") val anomalyTitles: List<String> = emptyList(),
)

@Serializable
data class DashboardFuelEfficiencyDto(
    val days: Int = 30,
    val totals: EfficiencyTotalsDto = EfficiencyTotalsDto(),
    @SerialName("rolling_tank_mpg") val rollingTankMpg: Double = 26.0,
    val calibration: CalibrationDto = CalibrationDto(),
    @SerialName("by_speed_band") val bySpeedBand: List<DashboardSpeedBandDto> = emptyList(),
    @SerialName("by_category") val byCategory: List<DashboardCategoryDto> = emptyList(),
    @SerialName("health_status") val healthStatus: DashboardHealthStatusDto = DashboardHealthStatusDto(),
)

@Serializable
data class DashboardUberWeekDto(
    @SerialName("week_start_local") val weekStartLocal: String = "",
    @SerialName("week_end_local") val weekEndLocal: String = "",
    @SerialName("delivery_count") val deliveryCount: Int = 0,
    @SerialName("shift_count") val shiftCount: Int = 0,
    @SerialName("active_hours") val activeHours: Double = 0.0,
    @SerialName("gross_earnings_usd") val grossEarningsUsd: Double = 0.0,
    @SerialName("base_fare_usd") val baseFareUsd: Double = 0.0,
    @SerialName("tip_usd") val tipUsd: Double = 0.0,
    @SerialName("oip_insurance_usd") val oipInsuranceUsd: Double = 0.0,
    @SerialName("delivery_miles") val deliveryMiles: Double? = null,
    @SerialName("bookend_miles") val bookendMiles: Double? = null,
    @SerialName("net_fuel_cost_usd") val netFuelCostUsd: Double? = null,
    @SerialName("cash_flow_net_usd") val cashFlowNetUsd: Double = 0.0,
    @SerialName("cash_flow_net_per_hr") val cashFlowNetPerHr: Double = 0.0,
    @SerialName("economic_net_usd") val economicNetUsd: Double? = null,
    @SerialName("irs_mileage_deduction_usd") val irsMileageDeductionUsd: Double? = null,
    @SerialName("estimated_tax_reserve_usd") val estimatedTaxReserveUsd: Double? = null,
    @SerialName("data_status") val dataStatus: String = "",
)

@Serializable
data class DashboardTripDto(
    @SerialName("start_utc") val startUtc: String = "",
    @SerialName("end_utc") val endUtc: String = "",
    @SerialName("duration_minutes") val durationMinutes: Double = 0.0,
    @SerialName("trip_category") val tripCategory: String = "",
    @SerialName("category_label") val categoryLabel: String = "",
    val destination: String = "",
    @SerialName("distance_miles") val distanceMiles: Double = 0.0,
    @SerialName("fuel_gallons") val fuelGallons: Double = 0.0,
    val mpg: Double? = null,
    @SerialName("idle_gallons") val idleGallons: Double = 0.0,
    @SerialName("idle_minutes") val idleMinutes: Double = 0.0,
    @SerialName("restart_count") val restartCount: Int = 0,
    @SerialName("weather_temp_c") val weatherTempC: Double? = null,
)

@Serializable
data class DashboardRefuelHistoryDto(
    @SerialName("open_tank") val openTank: OpenTankObdSummaryDto = OpenTankObdSummaryDto(),
    @SerialName("last_odometer") val lastOdometer: Double? = null,
    @SerialName("recent_refuels") val recentRefuels: List<RefuelComparisonDto> = emptyList(),
)

@Serializable
data class DashboardResponse(
    @SerialName("generated_at_utc") val generatedAtUtc: String = "",
    @SerialName("sheets_configured") val sheetsConfigured: Boolean = false,
    @SerialName("spreadsheet_url") val spreadsheetUrl: String = "",
    @SerialName("fuel_efficiency") val fuelEfficiency: DashboardFuelEfficiencyDto = DashboardFuelEfficiencyDto(),
    @SerialName("uber_eats_weeks") val uberEatsWeeks: List<DashboardUberWeekDto> = emptyList(),
    @SerialName("recent_trips") val recentTrips: List<DashboardTripDto> = emptyList(),
    @SerialName("refuel_history") val refuelHistory: DashboardRefuelHistoryDto = DashboardRefuelHistoryDto(),
)

@Serializable
data class RefuelEntryResponseDto(
    val status: String = "logged",
    val timestamp: String = "",
    val station: String = "",
    val odometer: Double? = null,
    @SerialName("trip_miles") val tripMiles: Double? = null,
    @SerialName("card_used") val cardUsed: String? = null,
    @SerialName("is_full_tank") val isFullTank: Boolean = true,
    @SerialName("total_cost_usd") val totalCostUsd: Double = 0.0,
    @SerialName("effective_mpg") val effectiveMpg: Double = 26.0,
    @SerialName("synced_to_sheets") val syncedToSheets: Boolean = false,
    @SerialName("dashboard_synced") val dashboardSynced: Boolean = false,
    val comparison: RefuelComparisonDto? = null,
)

@Serializable
data class RefuelSummaryResponseDto(
    @SerialName("last_odometer") val lastOdometer: Double? = null,
    @SerialName("last_refuel_timestamp") val lastRefuelTimestamp: String? = null,
    val calibration: CalibrationDto = CalibrationDto(),
    @SerialName("open_tank") val openTank: OpenTankObdSummaryDto = OpenTankObdSummaryDto(),
    @SerialName("recent_comparisons") val recentComparisons: List<RefuelComparisonDto> = emptyList(),
)
