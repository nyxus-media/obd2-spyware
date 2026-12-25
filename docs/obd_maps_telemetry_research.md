# OBD-II, Maps, and Telemetry Expansion Research for `mazda-fuel-advisor`

## Executive Summary & Architecture Comparison

Expanding `mazda-fuel-advisor` beyond tank-level fuel alerts (`0x2F` and `0x0D`) into per-trip fuel accounting, route/elevation context, and driver-efficiency analytics requires choosing data sources and hardware that respect three constraints: **legal data-storage rights** (local SQLite persistence), **12V vehicle battery safety** (under 50 mA total parasitic draw), and **statistical validity** (separating physical fuel drivers from noise).

| Dimension | Recommended Primary Path | Avoid / Caveat | Primary Basis |
|---|---|---|---|
| **Fuel Consumption** | Mode 01 `0x10` (MAF, g/s) + `0x44` (Lambda) calibrated against `refuels` pump totals | Do not rely on `0x5E` (often omitted on Mazda Skyactiv-G gasoline PCMs) | SAE J1979; pump-fill calibration |
| **Elevation / Grade** | **USGS 3DEP EPQS** (1 m LiDAR DEM; public domain) or **Open-Meteo Elevation** (CC BY 4.0) | **Google Elevation API** prohibits caching/storing elevation values in SQLite | [USGS EPQS](https://epqs.nationalmap.gov/v1), [Google Maps Terms §3.2.3](https://cloud.google.com/maps-platform/terms) |
| **Road Class & Detour** | **OSM + OSRM / Valhalla** (`trace_attributes` for `highway=*`, `maxspeed`, signals; ODbL) | **Google Routes/Roads API** prohibits long-term route/polyline storage (30-day lat/lng cap) | [OSRM](https://project-osrm.org/), [Valhalla](https://valhalla.github.io/valhalla/), [Google Maps Terms](https://cloud.google.com/maps-platform/terms) |
| **Weather Confounders** | **Open-Meteo Historical Weather** (ERA5 hourly, CC BY 4.0) + **NWS API** (`<LOCAL_NWS_STATION>`) | Do not use instantaneous phone barometer/ambient alone without station cross-check | [Open-Meteo Archive](https://open-meteo.com/en/docs/historical-weather-api), [NWS API](https://www.weather.gov/documentation/services-web-api) |
| **Trip Labels (Offline)** | **OBD session boundaries** + Uber Eats PDF timestamps + optional **Google Maps `Timeline.json`** | Do not double-count `activity` and `timelinePath` distances in `Timeline.json` | On-device `semanticSegments` export |
| **In-Car Hardware** | **Vgate vLinker FD** (3 mA sleep, ~\$39, Android BT 3.0 SPP, HS-CAN/MS-CAN) + **Pixel** (or **MeatPi WiCAN Pro** for zero-touch) | Avoid DIY ESP32+GPS+CAN wired to always-on OBD pin 16 without sleep gating; avoid windshield solar backfeed | [vLinker FD specs](https://www.vgatemall.com/), [WiCAN Pro](https://www.meatpi.com/), [ESP32 datasheet](https://www.espressif.com/sites/default/files/documentation/esp32_datasheet_en.pdf) |

---

## Topic A: 2024 Mazda3 (Gen 4, Skyactiv-G 2.5L FWD) OBD-II PIDs & Torque Pro Web Upload

### A.1 Current Repository Baseline & Concrete Gaps

The existing ingestion pipeline in `mazda-fuel-advisor` is scoped strictly to low-fuel alerting:

- **`src/mazda_fuel_advisor/server.py` (`_parse_torque_params` and `ingest_torque`):** Reads `GET /torque` query parameters, extracting only `fuel_pct` (from `config.vehicle.torque_fuel_pid_keys`, defaulting to `k2f` / `k2261b1`), GPS `lat` (`kff1006`), `lon` (`kff1005`), `bearing` (`kff1007`), `speed_mph` (`k0d` with fallback to GPS `kff1001`), and `time` (epoch ms). All other `k*` parameters sent by Torque Pro are silently ignored. Packets missing fuel or GPS still return `HTTP 200` (`OK!`) so Torque Pro does not retry.
- **`src/mazda_fuel_advisor/models.py` (`TelemetryReading`):** Persists only `timestamp`, `fuel_pct`, `lat`, `lon`, `bearing`, `speed_mph`, `active_destination`, `source`, and `raw_pid`. No engine, air-mass, temperature, fuel-trim, voltage, or GPS-accuracy fields exist.
- **`src/mazda_fuel_advisor/db.py` (`telemetry_log`):** Mirrors `TelemetryReading` plus `staleness_ignored`. It cannot store MAF, RPM, coolant temperature, fuel trims, or session IDs without a schema migration (or a companion telemetry-metrics table).
- **`android/tasker_profile_spec.md`:** Configures Torque Pro at a 15–30 s interval logging only `0x2F` (`0x2261b1`), `0x0D`, and GPS lat/lon/bearing, with **"Only log when OBD connected"** enabled.

### A.2 Recommended Standard SAE J1979 Mode 01 PIDs

Per the SAE J1979 OBD-II standard ([CSS Electronics SAE J1979 overview](https://www.csselectronics.com/pages/obd2-explained-simple-intro)), the following Mode 01 PIDs provide the minimum viable signal set for fuel physics, driving context, and vehicle health:

| Mode 01 PID | Parameter | Bytes | Standard Scaling Formula | Units | Primary Role in `mazda-fuel-advisor` |
|---|---|---|---|---|---|
| `0x10` | Mass Air Flow (MAF) rate | 2 (`A, B`) | $((A \times 256) + B) / 100$ | g/s | Core input for instantaneous fuel-rate integration |
| `0x44` | Commanded Equivalence Ratio ($\lambda$) | 2 (`A, B`) | $((A \times 256) + B) / 32768$ | ratio | Corrects stoichiometric AFR during enrichment/DFCO |
| `0x06` | Short Term Fuel Trim (STFT, Bank 1) | 1 (`A`) | $(A - 128) \times 100 / 128$ | % | Real-time closed-loop mixture correction |
| `0x07` | Long Term Fuel Trim (LTFT, Bank 1) | 1 (`A`) | $(A - 128) \times 100 / 128$ | % | Maintenance baseline (vacuum leaks, injector drift) |
| `0x5E` | Engine Fuel Rate | 2 (`A, B`) | $((A \times 256) + B) / 20$ | L/h | Direct fuel flow **if** supported (often omitted on Skyactiv-G) |
| `0x0C` | Engine RPM | 2 (`A, B`) | $((A \times 256) + B) / 4$ | rpm | Idle detection (`speed == 0, RPM > 0`) and DFCO checks |
| `0x04` | Calculated Engine Load | 1 (`A`) | $A / 2.55$ | % | Hill-climb / acceleration load context |
| `0x05` | Engine Coolant Temperature (ECT) | 1 (`A`) | $A - 40$ | °C | Cold-start penalty (`ECT < 80 °C`) & thermostat health |
| `0x0F` | Intake Air Temperature (IAT) | 1 (`A`) | $A - 40$ | °C | Air density / heat-soak context during delivery waits |
| `0x46` | Ambient Air Temperature | 1 (`A`) | $A - 40$ | °C | Weather confounder cross-check |
| `0x11` | Absolute Throttle Position | 1 (`A`) | $(A \times 100) / 255$ | % | Acceleration vs coasting (`DFCO` verification) |
| `0x1F` | Run Time Since Engine Start | 2 (`A, B`) | $(A \times 256) + B$ | s | Unambiguous trip-session boundary & warmup timer |
| `0x31` | Distance Traveled Since Codes Cleared | 2 (`A, B`) | $(A \times 256) + B$ | km | Cumulative ECU distance (1 km resolution; resets on DTC clear) |
| `0xA6` | Odometer | 4 (`A–D`) | $(A \cdot 2^{24} + B \cdot 2^{16} + C \cdot 2^8 + D) / 10$ | km | True 0.1 km odometer **if** exposed on Mode 01 |
| `0x42` | Control Module Voltage | 2 (`A, B`) | $((A \times 256) + B) / 1000$ | V | Alternator charging & 12V battery health monitoring |

#### Mazda Skyactiv-G Specifics (`0x5E`, `0xA6`, and MAF-Derived Fuel Integration)

- **PID `0x5E` (Engine Fuel Rate):** On many gasoline Mazda Skyactiv-G PCMs, generic Mode 01 `0x5E` is **not implemented** (returns no data or unsupported) because Mazda computes fuel efficiency internally rather than exposing a standardized Mode 01 flow rate ([HEM Data OBD-II Fuel Economy](https://www.hemdata.com/support/obd-ii-fuel-economy/)). **Unconfirmed for 2024 Mazda3 BP:** Must be verified live on the vehicle once the adapter arrives.
- **PID `0xA6` (Odometer):** Although standardized in newer revisions of SAE J1979, OEM support for Mode 01 `0xA6` varies widely; many Mazda vehicles expose total odometer and granular fuel-level liters (`0x2261b1` on cluster header `720`, per `android/tasker_profile_spec.md`) only via proprietary Mode `22xxxx` requests. **Unconfirmed for 2024 Mazda3 BP:** Must be verified live on the vehicle.
- **Exact MAF Fuel-Burn Formula & Pump-Fill Calibration:** When `0x5E` is absent, fuel flow is derived from `0x10` (MAF, g/s) and `0x44` (commanded $\lambda$):
  $$\text{Fuel Rate (L/h)} = \frac{\text{MAF (g/s)} \times 3600}{\text{AFR}_{\text{stoich}} \times \lambda \times \rho_{\text{fuel}}}$$
  For US E10 regular gasoline, $\text{AFR}_{\text{stoich}} \approx 14.1\text{–}14.7$ (typically benchmarked at $14.7$ for pure gasoline or $\sim 14.13$ for E10) and fuel density $\rho_{\text{fuel}} \approx 720\text{–}745\text{ g/L}$ ($0.720\text{–}0.745\text{ kg/L}$). Because E10 ethanol content varies seasonally and MAF sensors have slight unit-to-unit bias, `mazda-fuel-advisor` should apply a **multiplicative calibration factor** $k_{\text{cal}}$ fitted against actual pump-fill gallons in the `refuels` table:
  $$k_{\text{cal}} = \frac{\sum \text{Pump Gallons}}{\sum \text{Raw MAF-Integrated Gallons}}$$
  Using a rolling window of full-tank refuels aligns integrated OBD fuel burn to true pump volume within ~1–2% without relying on dashboard MPG optimism.

### A.3 Canonical Torque Pro HTTP Web Upload (`k`-Codes & Behavior)

Torque Pro encodes Mode 01 PIDs as `k` + lowercase hex PID (e.g., `0x10` $\rightarrow$ `k10`, `0x0C` $\rightarrow$ `k0c`) and internal/GPS pseudo-PIDs as `kff...` ([Torque Pro web upload conventions](https://github.com/econpy/torque)):

| Torque `k`-Code | Maps To | Unit / Notes |
|---|---|---|
| `k10` | Mode 01 `0x10` (MAF) | g/s |
| `k0c` | Mode 01 `0x0C` (RPM) | rpm |
| `k04` | Mode 01 `0x04` (Engine Load) | % |
| `k05` | Mode 01 `0x05` (Coolant Temp) | °C |
| `k06` / `k07` | Mode 01 `0x06` / `0x07` (STFT / LTFT B1) | % |
| `k0f` / `k46` | Mode 01 `0x0F` / `0x46` (IAT / Ambient Temp) | °C |
| `k11` | Mode 01 `0x11` (Throttle Position) | % |
| `k1f` | Mode 01 `0x1F` (Run Time Since Start) | s |
| `k31` | Mode 01 `0x31` (Dist. Since Codes Cleared) | km |
| `k42` | Mode 01 `0x42` (Control Module Voltage) | V |
| `k44` | Mode 01 `0x44` (Commanded Lambda) | ratio |
| `kff1010` | GPS Altitude | meters |
| `kff1239` | GPS Accuracy | meters (horizontal dilution/error radius) |
| `kff125a` | Fuel Flow Rate (Torque internal) | cc/min |
| `kff125c` | Trip Fuel Cost (Torque internal) | currency |
| `kff1201` / `kff1203` | Instantaneous MPG / KPL (Torque internal) | mpg / km/L |

**Queueing & Logging Behavior:**
- **"Only log when OBD connected"** (Settings $\rightarrow$ Data Logging & Upload): Prevents Torque Pro from transmitting GPS-only packets or empty rows when parked or walking away from the car.
- **Offline Queueing Limitation:** Torque Pro retries failed HTTP web uploads only over a short transient window (roughly ~10 minutes for active trip uploads) rather than maintaining an unbounded persistent SQLite retry queue across multi-day offline gaps. If Tailscale or cellular data drops in rural areas, enabling Torque Pro's **local CSV file logging** alongside web upload (and syncing CSVs via Syncthing on home Wi-Fi) provides zero-loss backfill.

---

## Topic B: Maps, Terrain/Elevation, Road-Class, Weather, and Trip-Labeling Sources

### B.1 Google Maps Platform: Pricing (Post–March 2025) & ToS Storage Restrictions

Effective **March 1, 2025**, Google Maps Platform retired the pooled \$200 monthly credit and replaced it with **isolated per-SKU free monthly usage caps** across three tiers: Essentials (10,000 free calls/month per SKU), Pro (5,000 free/month), and Enterprise (1,000 free/month) ([Google Maps Platform Pricing](https://developers.google.com/maps/billing-and-pricing/pricing)).

| API / SKU | Tier | Free Monthly Cap | Overage Rate (First Paid Band) | Local SQLite Storage / Caching Allowed? |
|---|---|---|---|---|
| **Elevation API** | Pro | 5,000 calls | \$5.00 / 1,000 | **NO.** [ToS §3.2.3(a)–(c)](https://cloud.google.com/maps-platform/terms) strictly prohibits storing, caching, or building terrain datasets from elevation values. |
| **Roads API** (Nearest Road / Route Traveled) | Pro | 5,000 events | \$10.00 / 1,000 | **Partial (30 days max).** Only returned `lat`/`lng` coordinates may be cached up to 30 consecutive calendar days ([Service Specific Terms](https://cloud.google.com/maps-platform/terms/maps-service-terms)). |
| **Routes API** (Compute Routes Essentials) | Essentials | 10,000 calls | \$5.00 / 1,000 | **NO (except `place_id` & 30-day `lat`/`lng`).** Polylines, travel times, and route geometries cannot be warehoused long term. |

**Impact on `src/mazda_fuel_advisor/stations.py`:** `stations.py` currently estimates station detour distance using haversine distance multiplied by `detour_road_factor`. While Google Routes API (`Compute Routes Essentials`, 10,000 free/month) can compute live traffic-aware detour distances at alert time without violating ToS (since results are used immediately for the active notification), **Google Elevation API and Roads API are legally incompatible with archiving enriched telemetry in local SQLite**.

### B.2 Open, Storage-Friendly Primary Alternatives (Safe for Local SQLite)

1. **USGS 3DEP Elevation Point Query Service (EPQS):**
   - **Endpoint:** `https://epqs.nationalmap.gov/v1/json?x={lon}&y={lat}&wkid=4326&units=Meters&includeDate=true` ([USGS EPQS Docs](https://epqs.nationalmap.gov/v1)).
   - **License & Storage:** US federal public domain; free, no API key, unrestricted local caching in SQLite.
   - **US LiDAR Coverage:** High-resolution **1-meter hydro-flattened LiDAR DEMs** (NAVD88 vertical datum) are widely available via USGS 3DEP ([USGS National Map](https://www.usgs.gov/the-national-map-data-delivery)). Point queries only (no native batch array), so client-side throttling and local spatial-grid caching (e.g., rounding or snapping to 10 m cells) are recommended.
2. **Open-Meteo Elevation API:**
   - **Endpoint:** `https://api.open-meteo.com/v1/elevation?latitude=...&longitude=...` ([Open-Meteo Elevation Docs](https://open-meteo.com/en/docs/elevation-api)).
   - **Data & License:** 90 m Copernicus DEM; supports batch coordinate arrays; licensed under **CC BY 4.0** (free up to 10,000 calls/day for non-commercial use; attribution required; commercial use requires a paid plan starting at \$29/month). Note: 90 m resolution smooths short highway overpasses and steep local ramps compared to USGS 1 m LiDAR.
3. **OpenStreetMap (OSM) / Overpass API / OSRM / Valhalla:**
   - **License:** Open Database License (**ODbL**), requiring attribution to OpenStreetMap contributors ([OSM Copyright](https://www.openstreetmap.org/copyright)). Local storage of derived trip attributes (road class, speed limit, matched distance) in SQLite is permitted.
   - **Map Matching & Road Attributes:** **Valhalla** (`trace_route` and `trace_attributes` via its Meili map-matcher) or **OSRM** (`match` service) can snap 5–15 s GPS traces to the OSM road graph and return `highway=*` class (motorway, trunk, primary, residential), `maxspeed`, and road distance, replacing `stations.py`'s haversine detour factor if self-hosted locally ([Valhalla Map Matching](https://valhalla.github.io/valhalla/api/map-matching/api-reference/)). **Overpass API** can query intersection and traffic-signal (`highway=traffic_signals`) density along local corridors ([Overpass API](https://wiki.openstreetmap.org/wiki/Overpass_API)).
4. **Open-Meteo Historical Weather API & NOAA NWS API:**
   - **Open-Meteo Historical Weather:** `https://archive-api.open-meteo.com/v1/archive` provides gap-free hourly ERA5 (0.25°) and ERA5-Land (0.1°) reanalysis (`temperature_2m`, `precipitation`, `windspeed_10m`, `winddirection_10m`) under **CC BY 4.0** ([Open-Meteo Historical Docs](https://open-meteo.com/en/docs/historical-weather-api)).
   - **NOAA NWS API (Local Ground Truth):** `https://api.weather.gov/stations/<LOCAL_NWS_STATION>/observations/latest` provides public-domain, real-time ASOS/AWOS observations; requires a descriptive `User-Agent` header ([NWS API Docs](https://www.weather.gov/documentation/services-web-api)).

### B.3 Google Maps Timeline On-Device JSON Export

Following Google's migration of Timeline to on-device storage, Android exports (`Timeline.json`) contain a top-level `semanticSegments` array ([Google Maps Timeline export structure](https://support.google.com/maps/answer/14169818)). Each segment carries ISO 8601 `startTime`/`endTime` and one payload:

- `visit`: `topCandidate.placeId`, `semanticType` (`HOME`, `WORK`, `RESTAURANT`, etc.), and `placeLocation.latLng` formatted as degree strings (`"39.7817000°, -89.6501000°"`).
- `activity`: `distanceMeters`, `topCandidate.type` (`IN_PASSENGER_VEHICLE`, `WALKING`), `startLocation`, `endLocation`.
- `timelinePath`: Array of `{ "point": "lat°, lng°", "time": "..." }` breadcrumbs.

**Caveat:** Do **not** sum `activity.distanceMeters` and `timelinePath` breadcrumb distances together; `timelinePath` often mirrors the same physical transit leg, which will double-count mileage. Used strictly for **semantic stop labels** (`visit` + `activity`) cross-referenced against OBD ignition sessions, `Timeline.json` provides free offline trip labeling with zero paid API calls.

---

## Topic C: Hardware & Power Tradeoffs

### C.1 Component-Level Power & Performance Comparison

| Architecture | Active Current Draw | Sleep / Off-Car Draw | Cold-Start GPS TTFF | Wiring & Reliability |
|---|---|---|---|---|
| **Vgate vLinker FD + Google Pixel** | Adapter: **51 mA** operating; Pixel nav + GNSS: **300–900 mA** (GNSS chip alone 10–40 mA; powered by car USB-C charger while driving) | Adapter: **3 mA** (BatterySaver auto-sleep); Pixel: **0 mA** car battery draw | Instantaneous (Pixel A-GPS warm/hot fix) | Plug-and-play OBD-II (BT 3.0 Classic SPP, HS-CAN + MS-CAN, Android/Windows) |
| **DIY ESP32 + GPS + CAN** ([Instructables](https://www.instructables.com/ESP32-Vehicle-Telematics-OBD2-CAN-and-GPS-Reportin/)) | ESP32 Wi-Fi TX: **160–260 mA** (RX **95–100 mA**, BT **~130 mA**); NEO-6M: **45–47 mA** acq / **41 mA** track; NEO-M8N: **25–34 mA**; CAN transceiver: **10–17 mA** (SN65HVD230) or up to **75 mA** (MCP2551) $\rightarrow$ **~230–370 mA total** | Bare ESP32 deep-sleep: **10 µA** (+ CAN standby **0.37–0.60 mA**); dev boards with USB-UART/LDO draw **several mA** unless stripped; GPS **must** be power-gated via MOSFET | NEO-6M: **27 s**; NEO-M8N: **26–29 s** (loses first ~0.5 mi of cold-start data unless hot-backed) | High DIY effort; needs automotive 12V-to-5V/3.3V buck, TVS transient protection, and wake/sleep logic |
| **MeatPi WiCAN Pro** (Middle Ground) | Active Wi-Fi + CAN (no built-in GPS; pairs with Home Assistant / MQTT / HTTPS) | **~3.8 mA** sleep (auto-sleeps when voltage <13.1 V for 5 min; hard floor cutoff <11.9 V) | N/A (no GPS; logs CAN/OBD locally and uploads on home Wi-Fi) | Zero wiring; auto-logs **every personal trip** without touching the phone |

*Primary Sources:* [Espressif ESP32 Datasheet](https://www.espressif.com/sites/default/files/documentation/esp32_datasheet_en.pdf), [u-blox NEO-6M Datasheet](https://www.u-blox.com/en/docs/UBX-13003221), [u-blox NEO-M8N Datasheet](https://www.u-blox.com/en/docs/UBX-13003366), [TI SN65HVD230 Datasheet](https://www.ti.com/lit/ds/symlink/sn65hvd230.pdf), [Microchip MCP2551 Datasheet](https://ww1.microchip.com/downloads/en/devicedoc/21667f.pdf), [Android Location Power Docs](https://developer.android.com/develop/sensors-and-location/location/battery), [MeatPi WiCAN Pro Docs](https://www.meatpi.com/).

### C.2 Automotive 12V Parasitic Draw, OBD-II Pin 16, and Solar-Panel Safety

- **50 mA Parasitic-Draw Budget:** A healthy modern vehicle's baseline quiescent draw is **20–50 mA**. Adding a **3 mA** (vLinker FD) or **3.8 mA** (WiCAN Pro) sleep load keeps the total well inside the 50 mA threshold. By contrast, an ungated DIY ESP32 + GPS + CAN rig (~250 mA continuous) would drain a standard 12V battery within days.
- **OBD-II Pin 16 Behavior:** Per SAE J1962, **Pin 16 is unswitched constant +12V** directly from the battery (typically fused at 10–20 A). It never turns off with the ignition.
- **Solar Panel Through Automotive Glass (Why Backfeeding Pin 16 Is Risky):**
  - Standard laminated windshields block **~99% of UV** and **50–80%+ of IR** (especially with solar/ceramic tint), while steep windshield rake angles increase reflection and cabin heat imposes a **−0.3% to −0.5%/°C** silicon derating, cutting real-world dashboard solar output by **30–60%** relative to rated wattage.
  - **Safety Risk:** Backfeeding a solar panel directly into OBD-II Pin 16 without a **Schottky blocking diode** (to prevent reverse battery drain at night), **inline fuse** near the port, and **MPPT/voltage regulation** risks overcharging or damaging vehicle electronics on the shared DLC circuit. If solar maintenance is ever needed for long-term parking, use a dedicated fused battery-tender harness at the battery terminals rather than backfeeding OBD-II Pin 16.

### C.3 Solving the "Auto-Log Every Personal Trip Without Touching the Phone" Gap

- **Zero-Touch Phone Automation:** Because Torque Pro lacks a native "launch on specific Bluetooth MAC" trigger, pair **MacroDroid** or **Tasker** on the Pixel with the vLinker FD Bluetooth MAC address: on BT connect $\rightarrow$ launch Torque Pro in background; on BT disconnect $\rightarrow$ stop logging / close Torque Pro.
- **Zero-Phone Hardware Alternative:** **MeatPi WiCAN Pro** automatically wakes on alternator voltage (>13.5 V) or motion, buffers OBD-II trips, and pushes JSON/MQTT payloads over home Wi-Fi when parked, capturing 100% of personal trips even if the phone is left at home (though without GPS coordinates unless paired with phone location).

---

## Topic D: Statistical Validity & Actionable Analytics (Addressing Kevin's Critique)

### D.1 Why Tank-Average MPG Fails vs. What 5–15 s Telemetry Can Identify

Kevin's core critique is right: **fill-up-to-fill-up tank MPG averages collapse heterogeneous driving regimes into one number**, confounding highway cruising, cold-start errands, restaurant-wait idling, stop-and-go traffic, elevation grade, and weather. You cannot tell whether a drop from 31 MPG to 26 MPG came from winter air density, longer Uber Eats drive-thru waits, or a failing thermostat.

With **5–15 s OBD-II + GPS + USGS 3DEP + Open-Meteo** snapshots, `mazda-fuel-advisor` can cleanly decompose fuel burn into physical buckets:

1. **Pump-Calibrated MAF Fuel Integration:** Integrate `0x10` (MAF) $\times k_{\text{cal}}$ over $\Delta t$ between consecutive packets (capping $\Delta t$ at e.g. 60 s to avoid integrating across ignition-off gaps). This yields true gallons burned per trip and per Uber Eats shift rather than extrapolating tank-average MPG.
2. **Physical Fuel-Burn Decomposition:**
   - **Idle / Restaurant-Wait Burn:** Flag segments where `speed_mph == 0` and `RPM > 0` (`k0c > 0`). Integrate MAF fuel burned at idle to quantify exact dollars/gallons lost waiting at pickups or drive-thrus.
   - **Cold-Start Warmup Penalty:** Partition trips by `0x05` coolant temperature (`ECT < 80 °C` vs fully warmed `>= 80 °C`) and `0x1F` (run time since start). Measure excess fuel burned per cold start on short 1–3 mi personal errands vs multi-hour delivery shifts.
   - **Speed-Band & Stop-and-Go Regimes:** Bucket moving intervals by speed bands (0–25 mph urban, 25–45 mph arterial, 45–60 mph highway, 60+ mph interstate) and deceleration/throttle-variance (`0x11`) or OSM traffic-signal density.
   - **Grade / Elevation Work ($\Delta h$):** Using cached USGS 3DEP 1 m elevation along the GPS trace, compute net climb $\Delta h > 0$ and grade $\% = \Delta h / \Delta s$ to separate hilly routes from flat corridors.
   - **Weather Confounders:** Join trip start timestamps to hourly Open-Meteo ERA5 / NWS `<LOCAL_NWS_STATION>` ambient temperature, precipitation, and wind speed to control for cold-air density, wet-road rolling resistance, and A/C compressor load.
3. **Automatic Trip Segmentation & Business-vs-Personal Classification:**
   - Segment trips cleanly using `0x1F` (run time resets to 0 on engine restart) or telemetry timestamp gaps (>5–10 minutes).
   - Classify each trip as **Uber Eats** vs **Personal** by overlapping trip `[start, end]` windows against parsed `earnings_transactions` timestamps in SQLite (with a configurable pre/post-delivery buffer), supplemented optionally by `Timeline.json` `visit` labels.
4. **Vehicle Health & Maintenance Baselines:**
   - **LTFT Drift (`0x07`):** Track rolling median LTFT at warm steady cruise (`ECT >= 80 °C`, load 20–50%); persistent drift beyond $\pm 8\text{–}10\%$ flags vacuum leaks, MAF contamination, or fuel-delivery issues early.
   - **12V Charging Health (`0x42`):** Monitor resting key-on voltage before crank vs alternator charging voltage (typically 13.5–14.8 V).
   - **Thermostat Warmup Curve (`0x05` vs `0x1F`):** Track time-to-80 °C as a function of ambient temperature (`0x46`); slowing warmup indicates a thermostat sticking open.

### D.2 What NOT to Model (Overfitting & Noise Traps)

- **Do NOT regress per-packet (5–15 s) instantaneous MPG on road grade or wind:** At 15 s intervals, GPS altitude noise, fuel-cut (`DFCO`) transients, and asynchronous OBD/GPS timestamps create massive variance. Aggregate to **trip-level or 0.5–1.0 mile segment-level** integrals instead.
- **Do NOT use GPS altitude (`kff1010`) for road grade:** Smartphone GPS vertical error is typically 2–3x worse than horizontal error; always derive $\Delta h$ from USGS 3DEP 1 m DEM after map-matching or horizontal smoothing.
- **Do NOT estimate fuel burn from `0x2F` (fuel tank %) over single trips:** Tank level floats slosh on hills and corners and quantize too coarsely (~0.5–1% steps) for short-trip deltas; use `0x2F` only for low-fuel alerts and use calibrated `0x10` (MAF) for trip fuel burn.
- **Do NOT train multi-variable ML models on <50 trips:** With correlated confounders (winter = cold starts + dense air + wet roads + holiday traffic), start with transparent **physical bucket accounting** (idle gallons + cold-start gallons + moving gallons) and simple stratified averages before fitting regressions.

---

## Hardware Verification Checklist (Once vLinker FD Arrives)

Run a 5-minute key-on / engine-idling scan on the **2024 Mazda3 (Gen 4, Skyactiv-G 2.5L FWD)** and record exact support in Torque Pro:

- [ ] **Mode 01 `0x2F`** (Fuel Level) vs custom **Mode 22 `0x2261b1`** (header `720`): confirm which updates smoothly and accurately.
- [ ] **Mode 01 `0x5E`** (Engine Fuel Rate): verify whether PCM returns a valid L/h value or `NO DATA` (confirming MAF-integration fallback).
- [ ] **Mode 01 `0xA6`** (Odometer): verify whether PCM/gateway responds on Mode 01 or requires a Mode 22 PID.
- [ ] **Mode 01 `0x10` (MAF) & `0x44` (Commanded Lambda):** confirm non-zero MAF at idle (~2–4 g/s warm idle) and $\lambda \approx 1.00$ at steady idle.
- [ ] **Mode 01 `0x04`, `0x05`, `0x06`, `0x07`, `0x0C`, `0x0D`, `0x0F`, `0x11`, `0x1F`, `0x31`, `0x42`, `0x46`:** verify each PID populates in Torque Pro's Adapter Status / Realtime Information view.
- [ ] **vLinker FD BatterySaver Sleep:** lock car with key fob away from vehicle, wait 10–15 minutes, and verify Bluetooth disconnects / LED enters sleep mode.
- [ ] **Torque Pro Web Upload + MacroDroid:** confirm `GET /torque` receives `k10`, `k0c`, `k05`, `k1f`, `k42`, `kff1010`, `kff1239` with `OK!` response and auto-starts on Bluetooth connect.
