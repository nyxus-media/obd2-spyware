"""Configuration and runtime environment loaders."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class VehicleConfig(BaseModel):
    tank_gallons: float = 13.2
    baseline_mpg: float = 26.0
    fuel_type: str = "REGULAR_UNLEADED"
    timezone: str = "America/New_York"
    torque_fuel_pid_keys: list[str] = Field(default_factory=lambda: ["k2f", "k2261b1"])
    mpg_window_fillups: int = 5
    mpg_since_date: str | None = None
    mpg_safety_factor: float = 1.0


class SmoothingConfig(BaseModel):
    window_minutes: float = 4.0
    max_reading_age_minutes: float = 5.0
    short_stop_gap_minutes: float = 30.0
    min_readings_after_gap: int = 3


class AlertsConfig(BaseModel):
    low_fuel_pct: float = 20.0
    low_range_miles: float = 45.0
    critical_fuel_pct: float = 10.0
    critical_range_miles: float = 20.0
    reset_fuel_pct: float = 35.0
    refuel_jump_pct: float = 15.0
    low_cooldown_minutes: float = 30.0
    low_retrigger_distance_miles: float = 10.0
    critical_cooldown_minutes: float = 10.0


class CorridorConfig(BaseModel):
    min_moving_speed_mph: float = 10.0
    lookahead_miles: float = 10.0
    max_off_route_miles: float = 2.5
    stationary_radius_miles: float = 5.0
    default_detour_speed_mph: float = 25.0
    detour_road_factor: float = 1.3


class RankingConfig(BaseModel):
    hourly_time_value_usd: float = 20.0
    costco_wait_minutes: float = 5.0
    costco_assumed_discount_per_gal: float = 0.15
    fallback_price_per_gal: float = 3.10
    max_results: int = 3


class CostcoVisaConfig(BaseModel):
    costco_rate: float = 0.05
    other_gas_rate: float = 0.04
    annual_cap_usd: float = 7000.0
    post_cap_rate: float = 0.01


class UsaaAmexConfig(BaseModel):
    other_gas_rate: float = 0.05
    annual_cap_usd: float = 3000.0
    post_cap_rate: float = 0.01


class DiscoverItConfig(BaseModel):
    active_gas_quarter: bool = False
    gas_rate: float = 0.05
    quarterly_cap_usd: float = 1500.0


class CardsConfig(BaseModel):
    costco_visa: CostcoVisaConfig = Field(default_factory=CostcoVisaConfig)
    usaa_amex: UsaaAmexConfig = Field(default_factory=UsaaAmexConfig)
    discover_it: DiscoverItConfig = Field(default_factory=DiscoverItConfig)


class PinnedStationConfig(BaseModel):
    place_id: str
    name: str
    address: str
    lat: float
    lon: float
    is_costco: bool = False
    hours: dict[str, str] | None = None


class CacheConfig(BaseModel):
    price_ttl_minutes: int = 60
    station_ttl_days: int = 7


class CostcoClosingOpportunityConfig(BaseModel):
    enabled: bool = True
    max_fuel_pct: float = 50.0
    max_distance_miles: float = 4.0
    min_minutes_before_close: int = 10
    max_minutes_before_close: int = 45


class IrsMileageRateConfig(BaseModel):
    effective_from: str
    rate_per_mile_usd: float


class DynamicTimeValueConfig(BaseModel):
    enabled: bool = True
    rolling_days: int = 14
    min_shift_hours: float = 3.0
    min_usd_per_hr: float = 12.0
    max_usd_per_hr: float = 45.0


class EarningsConfig(BaseModel):
    folder_path: str = "./earnings_pdfs"
    shift_gap_minutes: float = 90.0
    park_gap_minutes: float = 20.0
    bookend_max_minutes: float = 45.0
    include_bookends_in_tax: bool = False
    oip_rate_per_mile_usd: float = 0.0375
    wear_cost_per_mile_usd: float = 0.20
    tax_reserve_rate: float = 0.25
    sheets_worksheet_name: str = "Uber Eats"
    irs_mileage_rates: list[IrsMileageRateConfig] = Field(
        default_factory=lambda: [
            IrsMileageRateConfig(effective_from="2025-01-01", rate_per_mile_usd=0.700),
            IrsMileageRateConfig(effective_from="2026-01-01", rate_per_mile_usd=0.725),
            IrsMileageRateConfig(effective_from="2026-07-01", rate_per_mile_usd=0.760),
        ]
    )
    dynamic_time_value: DynamicTimeValueConfig = Field(
        default_factory=DynamicTimeValueConfig
    )


class TimeOfDayBlockConfig(BaseModel):
    name: str
    start_hour: int
    end_hour: int


class OrderTaggingConfig(BaseModel):
    gps_tolerance_minutes: float = 5.0
    max_settlement_lag_hours: float = 6.0
    nominatim_min_interval_seconds: float = 1.0
    nominatim_user_agent: str = "obd2-spyware/0.4 (local delivery area analytics)"
    time_of_day_blocks: list[TimeOfDayBlockConfig] = Field(
        default_factory=lambda: [
            TimeOfDayBlockConfig(name="breakfast", start_hour=6, end_hour=11),
            TimeOfDayBlockConfig(name="lunch", start_hour=11, end_hour=14),
            TimeOfDayBlockConfig(name="afternoon", start_hour=14, end_hour=17),
            TimeOfDayBlockConfig(name="dinner", start_hour=17, end_hour=21),
            TimeOfDayBlockConfig(name="late_night", start_hour=21, end_hour=2),
            TimeOfDayBlockConfig(name="overnight", start_hour=2, end_hour=6),
        ]
    )


class DeliveryHubConfig(BaseModel):
    """Named staging/delivery hub with active hours on a 06:00-anchored service day."""

    name: str
    lat: float
    lon: float
    radius_miles: float = 3.5
    is_primary: bool = False
    active_all_hours: bool = False
    weekday_close_hour: float = 23.0
    weekend_close_hour: float = 25.0


class OfferAdvisorConfig(BaseModel):
    """Staging hub and $/mi thresholds for live Uber Driver offer evaluation."""

    staging_name: str = "Central Park"
    staging_lat: float = 38.3016
    staging_lon: float = -77.5096
    staging_free_radius_miles: float = 1.5
    return_road_factor: float = 1.3
    floor_usd_per_mile: float = 0.75
    target_usd_per_mile: float = 1.15
    min_acceptance_rate_pct: float = 50.0
    min_stay_minutes_left: float = 75.0
    end_of_shift_home_minutes: float = 60.0
    expected_orders_per_hour: float = 2.0
    delivery_hubs: list[DeliveryHubConfig] = Field(
        default_factory=lambda: [
            DeliveryHubConfig(
                name="Central Park",
                lat=38.3016,
                lon=-77.5096,
                radius_miles=3.0,
                is_primary=True,
                active_all_hours=True,
            ),
            DeliveryHubConfig(
                name="Downtown Fburg",
                lat=38.3032,
                lon=-77.4605,
                radius_miles=2.5,
                active_all_hours=True,
            ),
            DeliveryHubConfig(
                name="Warrenton Rd",
                lat=38.3525,
                lon=-77.5070,
                radius_miles=3.0,
                weekday_close_hour=25.0,
                weekend_close_hour=25.0,
            ),
            DeliveryHubConfig(
                name="Southpoint",
                lat=38.2215,
                lon=-77.5050,
                radius_miles=3.0,
                weekday_close_hour=23.0,
                weekend_close_hour=25.0,
            ),
            DeliveryHubConfig(
                name="Stafford",
                lat=38.4749,
                lon=-77.4150,
                radius_miles=4.0,
                weekday_close_hour=23.0,
                weekend_close_hour=24.5,
            ),
        ]
    )


class AppConfig(BaseModel):
    vehicle: VehicleConfig = Field(default_factory=VehicleConfig)
    smoothing: SmoothingConfig = Field(default_factory=SmoothingConfig)
    alerts: AlertsConfig = Field(default_factory=AlertsConfig)
    corridor: CorridorConfig = Field(default_factory=CorridorConfig)
    ranking: RankingConfig = Field(default_factory=RankingConfig)
    cards: CardsConfig = Field(default_factory=CardsConfig)
    pinned_stations: list[PinnedStationConfig] = Field(default_factory=list)
    cache: CacheConfig = Field(default_factory=CacheConfig)
    costco_closing: CostcoClosingOpportunityConfig = Field(
        default_factory=CostcoClosingOpportunityConfig
    )
    earnings: EarningsConfig = Field(default_factory=EarningsConfig)
    order_tagging: OrderTaggingConfig = Field(default_factory=OrderTaggingConfig)
    offer_advisor: OfferAdvisorConfig = Field(default_factory=OfferAdvisorConfig)


class RuntimeSettings(BaseSettings):
    """Environment-backed secrets and deployment paths."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    telemetry_api_key: str = "dev-secret-key"
    google_maps_api_key: str = ""
    ntfy_base_url: str = "https://ntfy.sh"
    ntfy_topic: str = ""
    ntfy_token: str = ""
    server_host: str = "0.0.0.0"
    server_port: int = 8742
    db_path: Path = Path("data/fuel_advisor.db")
    config_path: Path = Path("config.yaml")
    google_sheets_spreadsheet_id: str = ""
    delivery_analytics_spreadsheet_id: str = ""
    google_sheets_credentials_path: str = ""
    google_sheets_worksheet_name: str = "Mazda3"
    google_sheets_form_responses_tab: str = "Form Responses 1"
    google_calendar_credentials_path: str = ""
    google_calendar_ids: str = ""
    calendar_autostart_lookahead_minutes: int = 75
    calendar_autostart_log_path: Path = Path("data/calendar_autostart.log")
    nws_station: str = ""
    earnings_folder: str = ""
    home_lat: float | None = None
    home_lon: float | None = None
    home_radius_miles: float = 0.15
    timeline_folder: str = ""
    torque_csv_folder: str = ""


def load_app_config(path: str | Path = "config.yaml") -> AppConfig:
    """Load AppConfig from YAML, falling back to config.example.yaml or defaults."""
    config_path = Path(path)
    if not config_path.exists():
        example_path = Path("config.example.yaml")
        if str(path) == "config.yaml" and example_path.exists():
            config_path = example_path
        else:
            return AppConfig()
    raw: dict[str, Any] = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    return AppConfig.model_validate(raw)
