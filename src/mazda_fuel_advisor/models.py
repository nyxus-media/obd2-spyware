"""Shared domain models for mazda-fuel-advisor."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator


def ensure_utc(dt: datetime) -> datetime:
    """Normalize a datetime to timezone-aware UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class AlertLevel(str, Enum):
    """Fuel alert state machine levels."""

    OK = "OK"
    LOW = "LOW"
    CRITICAL = "CRITICAL"


class TripCategory(str, Enum):
    """Driver-selected or auto-inferred classification for a drive."""

    UBER_EATS_SHIFT = "uber_eats_shift"
    PERSONAL_ERRAND = "personal_errand"
    ROAD_TRIP = "road_trip"
    COMMUTE = "commute"


class TelemetryReading(BaseModel):
    """Single telemetry packet from the vehicle / Android edge layer."""

    timestamp: datetime
    fuel_pct: float = Field(..., ge=0.0, le=100.0)
    lat: float = Field(..., ge=-90.0, le=90.0)
    lon: float = Field(..., ge=-180.0, le=180.0)
    bearing: float | None = Field(default=None, ge=0.0, le=360.0)
    speed_mph: float = Field(default=0.0, ge=0.0)
    active_destination: str | None = None
    source: str | None = None
    raw_pid: str | None = None
    maf_gps: float | None = None
    commanded_lambda: float | None = None
    stft_pct: float | None = None
    ltft_pct: float | None = None
    fuel_rate_lph: float | None = None
    rpm: float | None = None
    engine_load_pct: float | None = None
    coolant_temp_c: float | None = None
    intake_air_temp_c: float | None = None
    ambient_temp_c: float | None = None
    throttle_pct: float | None = None
    run_time_sec: int | None = None
    dist_since_clear_km: float | None = None
    odometer_km: float | None = None
    control_module_v: float | None = None
    gps_altitude_m: float | None = None
    gps_accuracy_m: float | None = None

    @field_validator("timestamp")
    @classmethod
    def _normalize_timestamp(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class AlertState(BaseModel):
    """Persisted hysteresis and cooldown state."""

    level: AlertLevel = AlertLevel.OK
    last_alert_at: datetime | None = None
    last_alert_lat: float | None = None
    last_alert_lon: float | None = None
    readings_since_gap: int = 0
    last_reading_at: datetime | None = None
    last_smoothed_fuel_pct: float | None = None
    last_costco_closing_alert_date: str | None = None

    @field_validator("last_alert_at", "last_reading_at")
    @classmethod
    def _normalize_optional_dt(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value) if value is not None else None


class TelemetryEvaluation(BaseModel):
    """Result of evaluating a telemetry reading against history and alert state."""

    smoothed_fuel_pct: float
    estimated_range_miles: float
    mpg_used: float
    new_state: AlertState
    should_notify: bool
    staleness_ignored: bool = False
    refuel_detected: bool = False
    reason: str = ""
    opportunity_station_id: str | None = None
    opportunity_minutes_to_close: int | None = None


class StationCandidate(BaseModel):
    """Normalized gas station candidate from Places API, cache, or pinned config."""

    place_id: str
    name: str
    address: str
    lat: float
    lon: float
    is_costco: bool = False
    price_per_gal: float | None = None
    price_is_estimated: bool = False
    is_open: bool | None = None
    hours: dict[str, str] | None = None
    price_updated_at: datetime | None = None
    station_updated_at: datetime | None = None


class YtdGasSpend(BaseModel):
    """Year-to-date and quarter-to-date gas spend by credit card."""

    costco_visa_usd: float = 0.0
    usaa_amex_usd: float = 0.0
    discover_it_quarter_usd: float = 0.0


class RankedStation(BaseModel):
    """Station candidate scored with route detour, card cash back, and time cost."""

    place_id: str
    name: str
    address: str
    lat: float
    lon: float
    is_costco: bool
    pump_price_per_gal: float
    price_is_estimated: bool
    cash_back_rate: float
    recommended_card: str
    net_price_per_gal: float
    detour_miles: float
    detour_minutes: float
    wait_minutes: float
    detour_fuel_cost_usd: float
    detour_time_cost_usd: float
    estimated_fill_gallons: float
    total_effective_cost_usd: float
    navigation_url: str


class NtfyPayload(BaseModel):
    """Prepared ntfy push notification message and HTTP headers."""

    title: str
    body: str
    priority: int
    tags: list[str]
    click_url: str | None = None
    actions: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)


class RefuelEvent(BaseModel):
    """Logged refuel purchase for MPG tracking and card cap accounting."""

    timestamp: datetime
    gallons: float = Field(..., gt=0.0)
    price_per_gal: float = Field(..., gt=0.0)
    station: str
    odometer: float | None = Field(default=None, gt=0.0)
    card_used: str | None = None
    is_costco: bool | None = None
    is_full_tank: bool = True
    total_cost_usd: float | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("timestamp")
    @classmethod
    def _normalize_timestamp(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class EarningsTransaction(BaseModel):
    """Single itemized row from an Uber Eats weekly statement ledger."""

    processed_at: datetime
    event_at: datetime
    event_type: str
    raw_label: str
    earnings_usd: float = 0.0
    refund_expense_usd: float = 0.0
    balance_usd: float | None = None
    line_index: int = 0

    @field_validator("processed_at", "event_at")
    @classmethod
    def _normalize_dt(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class ParsedWeeklyStatement(BaseModel):
    """Parsed Uber Eats weekly earnings statement."""

    week_start_utc: datetime
    week_start_local: str
    period_start_utc: datetime
    period_end_utc: datetime
    starting_balance_usd: float
    gross_earnings_usd: float
    base_fare_usd: float
    tip_usd: float
    promo_other_earnings_usd: float = 0.0
    refunds_expenses_usd: float = 0.0
    oip_insurance_usd: float = 0.0
    ending_balance_usd: float
    source_filename: str
    file_sha256: str
    transactions: list[EarningsTransaction] = Field(default_factory=list)

    @field_validator("week_start_utc", "period_start_utc", "period_end_utc")
    @classmethod
    def _normalize_dt(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class ManualShiftMileage(BaseModel):
    """Manual Trip A / odometer mileage override for a specific delivery shift."""

    shift_date_local: str
    shift_index: int = Field(default=1, ge=1)
    miles: float = Field(..., gt=0.0)
    source: str = "trip_odometer"
    notes: str | None = None


class ShiftSummary(BaseModel):
    """Clustered delivery shift with optional GPS mileage and fuel attribution."""

    shift_index: int
    shift_date_local: str = ""
    day_shift_index: int = 1
    mileage_source: str = "none"
    fuel_source: str = "tank_avg"
    start_utc: datetime
    end_utc: datetime
    active_hours: float
    delivery_count: int
    dispatch_count: int
    gross_earnings_usd: float
    base_fare_usd: float = 0.0
    tip_usd: float = 0.0
    order_earnings_usd: float = 0.0
    incentives_usd: float = 0.0
    oip_insurance_usd: float
    active_delivery_miles: float | None = None
    in_shift_deadhead_miles: float | None = None
    shift_bookend_miles: float | None = None
    delivery_miles_core: float | None = None
    tax_deductible_miles: float | None = None
    oip_estimated_miles: float | None = None
    earnings_per_mile_usd: float | None = None
    net_fuel_cost_usd: float | None = None
    cash_flow_net_usd: float
    cash_flow_net_per_hr: float

    @field_validator("start_utc", "end_utc")
    @classmethod
    def _normalize_dt(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class WeeklyEarningsReport(BaseModel):
    """Computed weekly P&L, mileage attribution, and Schedule C tax summary."""

    week_start_utc: datetime
    week_start_local: str
    period_start_utc: datetime
    period_end_utc: datetime
    source_filename: str
    delivery_count: int
    dispatch_count: int
    shift_count: int
    active_hours: float
    gross_earnings_usd: float
    base_fare_usd: float
    tip_usd: float
    promo_other_earnings_usd: float = 0.0
    order_earnings_usd: float = 0.0
    oip_insurance_usd: float
    ending_balance_usd: float
    has_telemetry: bool
    fuel_source: str = "tank_avg"
    active_delivery_miles: float | None = None
    in_shift_deadhead_miles: float | None = None
    shift_bookend_miles: float | None = None
    personal_miles: float | None = None
    tax_deductible_miles: float | None = None
    oip_estimated_miles: float | None = None
    earnings_per_mile_usd: float | None = None
    net_fuel_cost_usd: float | None = None
    cash_flow_net_usd: float
    cash_flow_net_per_hr: float
    wear_cost_usd: float | None = None
    economic_net_usd: float | None = None
    irs_rate_per_mile_usd: float
    irs_mileage_deduction_usd: float | None = None
    business_use_pct: float | None = None
    actual_business_fuel_usd: float | None = None
    schedule_c_net_profit_usd: float | None = None
    estimated_tax_reserve_usd: float | None = None
    data_status: str
    shifts: list[ShiftSummary] = Field(default_factory=list)

    @field_validator("week_start_utc", "period_start_utc", "period_end_utc")
    @classmethod
    def _normalize_dt(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class EarningsImportFileResult(BaseModel):
    """Result of importing a single Uber Eats statement PDF."""

    filename: str
    status: str  # inserted | updated | skipped_unchanged | error
    week_start_local: str | None = None
    sheets_synced: bool = False
    sheets_error: str | None = None
    notified: bool = False
    error: str | None = None
    report: WeeklyEarningsReport | None = None


class EarningsImportBatchResult(BaseModel):
    """Aggregate result for an earnings folder or file import."""

    files_scanned: int
    inserted: int
    updated: int
    skipped_unchanged: int
    skipped_superseded: int = 0
    errors: int
    effective_hourly_time_value_usd: float
    results: list[EarningsImportFileResult] = Field(default_factory=list)


class CompanionSample(BaseModel):
    """Interval sample from the native Pixel companion app."""

    timestamp: datetime
    baro_hpa: float | None = None
    baro_rel_alt_m: float | None = None
    activity_type: str | None = None
    activity_confidence: int | None = None
    accel_harsh_brake_count: int = 0
    accel_harsh_accel_count: int = 0
    accel_rms: float | None = None
    trip_category: TripCategory = TripCategory.PERSONAL_ERRAND
    shift_mode_active: bool = False
    lat: float | None = None
    lon: float | None = None
    speed_mph: float | None = None

    @field_validator("timestamp")
    @classmethod
    def _normalize_timestamp(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class NotificationEvent(BaseModel):
    """Locally captured delivery-app notification signal."""

    timestamp: datetime
    package_name: str
    event_kind: str
    title: str | None = None
    summary: str | None = None

    @field_validator("timestamp")
    @classmethod
    def _normalize_timestamp(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class TimelineVisit(BaseModel):
    """Stationary place stay imported from Google Maps Timeline.json."""

    start_utc: datetime
    end_utc: datetime
    place_id: str | None = None
    semantic_type: str | None = None
    place_name: str | None = None
    lat: float | None = None
    lon: float | None = None

    @field_validator("start_utc", "end_utc")
    @classmethod
    def _normalize_dt(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class WeatherObservation(BaseModel):
    """Cached hourly weather observation for historical trip enrichment."""

    hour_utc: datetime
    station_or_grid: str
    temp_c: float | None = None
    precip_mm: float | None = None
    wind_kph: float | None = None
    wind_dir_deg: float | None = None
    source: str = "open_meteo"

    @field_validator("hour_utc")
    @classmethod
    def _normalize_dt(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class TorqueCsvImportResult(BaseModel):
    """Summary of a Torque Pro CSV backfill import run."""

    files_scanned: int
    rows_parsed: int
    inserted: int
    updated: int
    skipped_duplicate: int
    skipped_invalid: int


class TimelineImportResult(BaseModel):
    """Summary of an on-device Google Maps Timeline.json import run."""

    files_scanned: int
    visits_parsed: int
    inserted: int
    updated: int
    skipped_unchanged: int
    activities_ignored_distance_count: int


class CalibrationResult(BaseModel):
    """Pump-calibrated MAF multiplier across recent Full-Tank Refuel windows."""

    calibration_factor: float = 1.0
    full_tank_windows_used: int = 0
    total_pump_gallons: float = 0.0
    total_raw_maf_gallons: float = 0.0
    is_calibrated: bool = False


class IgnitionCycleSummary(BaseModel):
    """One continuous engine-on-to-engine-off run."""

    start_utc: datetime
    end_utc: datetime
    duration_seconds: float
    is_cold_start: bool
    start_coolant_c: float | None = None
    end_coolant_c: float | None = None
    max_coolant_c: float | None = None
    max_coolant_15m_c: float | None = None
    ambient_temp_c: float | None = None
    weather_temp_c: float | None = None
    weather_precip_mm: float | None = None
    weather_wind_kph: float | None = None
    warmup_seconds: int | None = None
    resting_voltage_v: float | None = None
    avg_charging_voltage_v: float | None = None
    sustained_bad_charging: bool = False
    sustained_undercharging: bool = False
    sustained_overcharging: bool = False
    distance_miles: float = 0.0
    fuel_gallons: float = 0.0

    @field_validator("start_utc", "end_utc")
    @classmethod
    def _normalize_dt(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class SpeedBandMetrics(BaseModel):
    """Distance, fuel, and duration bucketed by speed regime."""

    band: str
    miles: float
    gallons: float
    mpg: float | None = None
    seconds: float


class TripSummary(BaseModel):
    """Logical A-to-B drive or unified Shift Mode session with physical fuel breakdown."""

    start_utc: datetime
    end_utc: datetime
    trip_category: TripCategory
    shift_mode_active: bool = False
    reconciled_shift: bool = False
    fuel_source: str = "obd_maf"
    distance_miles: float = 0.0
    fuel_gallons: float = 0.0
    mpg: float | None = None
    idle_gallons: float = 0.0
    idle_seconds: float = 0.0
    cold_start_gallons: float = 0.0
    moving_gallons: float = 0.0
    climb_meters: float = 0.0
    descent_meters: float = 0.0
    restart_count: int = 0
    cold_start_count: int = 0
    median_warm_ltft_pct: float | None = None
    harsh_brake_count: int = 0
    harsh_accel_count: int = 0
    walk_seconds: float = 0.0
    place_label: str | None = None
    weather_temp_c: float | None = None
    weather_precip_mm: float | None = None
    weather_wind_kph: float | None = None
    speed_bands: list[SpeedBandMetrics] = Field(default_factory=list)
    cycles: list[IgnitionCycleSummary] = Field(default_factory=list)

    @field_validator("start_utc", "end_utc")
    @classmethod
    def _normalize_dt(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class HealthAnomaly(BaseModel):
    """Persistent vehicle-health anomaly ready for ntfy notification."""

    anomaly_key: str
    severity: str
    title: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class TripEnrichmentResult(BaseModel):
    """Result of async post-trip USGS elevation and Open-Meteo/NWS weather enrichment."""

    trip_start_utc: datetime
    points_total: int
    elevation_cache_hits: int
    elevation_fetched: int
    elevation_failed: int
    climb_meters: float
    descent_meters: float
    weather_cache_hit: bool
    weather_hours_fetched: int = 0
    weather_hours_cache_hits: int = 0
    weather: WeatherObservation | None = None

    @field_validator("trip_start_utc")
    @classmethod
    def _normalize_dt(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class RefuelObdComparison(BaseModel):
    """Comparison of a manual pump refuel against OBD2 telemetry over the same tank window."""

    refuel_timestamp: datetime
    window_start_utc: datetime
    station: str
    card_used: str | None = None
    is_full_tank: bool = True
    manual_trip_miles: float | None = None
    manual_odometer: float | None = None
    manual_gallons: float
    manual_mpg: float | None = None
    displayed_mpg: float | None = None
    manual_price_per_gal: float
    manual_cost_usd: float
    obd_sample_count: int = 0
    obd_miles: float = 0.0
    obd_raw_maf_gallons: float = 0.0
    obd_cal_maf_gallons: float = 0.0
    obd_fuel_level_drop_gallons: float | None = None
    obd_mpg: float | None = None
    obd_est_cost_usd: float | None = None
    miles_delta: float | None = None
    gallons_delta: float | None = None
    gallons_error_pct: float | None = None
    mpg_delta: float | None = None
    cost_delta_usd: float | None = None
    implied_calibration_factor: float | None = None
    coverage_status: str = "No OBD2"
    distance_source: str = "none"

    @field_validator("refuel_timestamp", "window_start_utc")
    @classmethod
    def _normalize_refuel_dt(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class OpenTankObdSummary(BaseModel):
    """Live OBD2 distance and fuel burn accumulated since the most recent refuel."""

    since_refuel_utc: datetime | None = None
    obd_sample_count: int = 0
    obd_miles: float = 0.0
    obd_raw_maf_gallons: float = 0.0
    obd_cal_maf_gallons: float = 0.0
    obd_mpg: float | None = None
    distance_source: str = "none"
    anchor_odometer_miles: float | None = None
    latest_odometer_miles: float | None = None
    unlogged_refuel_detected: bool = False
    unlogged_refuel_utc: datetime | None = None
    warning: str | None = None

    @field_validator("since_refuel_utc", "unlogged_refuel_utc")
    @classmethod
    def _normalize_optional_since_dt(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value) if value is not None else None


class GeocodeResult(BaseModel):
    """Reverse-geocoded Delivery Area result cached on a ~200 m spatial grid."""

    raw_area: str
    neighborhood: str | None = None
    city: str | None = None
    county: str | None = None
    postcode: str | None = None
    source: str = "nominatim"


class DeliveryOrder(BaseModel):
    """A single fulfilled Uber Eats dispatch extracted from statement transactions."""

    event_at: datetime
    delivery_processed_at: datetime | None = None
    base_fare_usd: float = 0.0
    tip_usd: float = 0.0
    oip_insurance_usd: float = 0.0
    is_stacked: bool = False
    settlement_clamped: bool = False

    @field_validator("event_at")
    @classmethod
    def _normalize_event_dt(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @field_validator("delivery_processed_at")
    @classmethod
    def _normalize_opt_dt(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value) if value is not None else None


class OrderTagRecord(BaseModel):
    """Persisted pickup/dropoff Delivery Area attribution and manual overrides."""

    order_event_at: datetime
    delivery_processed_at: datetime | None = None
    base_fare_usd: float = 0.0
    tip_usd: float = 0.0
    is_stacked: bool = False
    pickup_lat: float | None = None
    pickup_lon: float | None = None
    pickup_raw_area: str | None = None
    pickup_source: str = "unassigned"
    dropoff_lat: float | None = None
    dropoff_lon: float | None = None
    dropoff_raw_area: str | None = None
    dropoff_source: str = "unassigned"
    manual_pickup_area: str | None = None
    manual_dropoff_area: str | None = None
    manual_notes: str | None = None
    tagged_at: datetime | None = None

    @field_validator("order_event_at")
    @classmethod
    def _normalize_order_dt(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @field_validator("delivery_processed_at", "tagged_at")
    @classmethod
    def _normalize_opt_dt(cls, value: datetime | None) -> datetime | None:
        return ensure_utc(value) if value is not None else None


class OrderTagEnrichmentResult(BaseModel):
    """Summary of an order-area enrichment run."""

    orders_scanned: int
    orders_tagged: int
    orders_unassigned: int
    skipped_oip_only: int
    geocode_cache_hits: int
    geocode_fetched: int
    geocode_failed: int


class OfferCapture(BaseModel):
    """Passively captured Uber Driver offer UI snapshot or notification extras."""

    timestamp: datetime
    source: str  # accessibility_node | notification_extras | manual_test
    package_name: str
    display_id: int = 0
    raw_text_nodes: list[str] = Field(default_factory=list)
    raw_node_ids: list[str] = Field(default_factory=list)
    extras_json: str | None = None
    parsed_payout_usd: float | None = None
    parsed_offer_miles: float | None = None
    parsed_est_minutes: int | None = None
    parsed_dropoff_hint: str | None = None
    device_lat: float | None = None
    device_lon: float | None = None

    @field_validator("timestamp")
    @classmethod
    def _normalize_capture_dt(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class OfferEvaluation(BaseModel):
    """Evaluated offer $/mi including estimated return deadhead to the staging hub."""

    payout_usd: float
    offer_miles: float
    return_deadhead_miles: float
    total_miles: float
    card_usd_per_mile: float
    effective_usd_per_mile: float
    verdict: str  # SKIP | BORDERLINE | TAKE
    banner_text: str
    strategy: str | None = None
    recommended_hub: str | None = None
    minutes_left_in_shift: int | None = None
