---
status: accepted
---

# Build a Phased Native Android App Instead of a Web Dashboard

We decided to build a native Kotlin + Jetpack Compose Android app on the user's Google Pixel (backed by FastAPI JSON APIs over Tailscale) instead of a browser web dashboard, delivered in two phases. A native app unlocks Pixel hardware sensors (barometer, Activity Recognition, on-device accelerometer summaries), event-driven `NotificationListenerService` capture for Uber Driver notifications, a one-tap Shift Mode and Trip Category selector, an in-app `Timeline.json` upload picker, and a Room/SQLite offline buffer with compressed batch sync (auto-flushing on any Tailscale connection with a Wi-Fi-only settings toggle). Phasing OBD-II integration removes Day 1 Bluetooth risk while verifying 2024 Mazda3 PID support live on the Vgate vLinker FD before writing our own ELM327/STN driver.

## Phases

- **Phase 1 (Companion App + Torque Pro):** Torque Pro owns the sole Bluetooth Classic SPP connection to the vLinker FD (15 s live `/torque` pings + 1–5 s local CSV backfill + Torque's built-in offline alarms), while our native Android app captures Pixel sensors, Shift Mode, Trip Categories, Uber Notification Events, mobile dashboard views, and `Timeline.json` uploads, joining streams on the Pixel's shared UTC clock.
- **Phase 2 (Unified Native App):** Add direct Bluetooth Classic SPP ELM327/STN polling for the vLinker FD (using REA on Torque Pro if any Mazda init/PID quirks need inspection) plus on-device offline critical-fuel (`<= 10%`) and overheat (`>= 105 °C`) fallback alerts, retiring Torque Pro and MacroDroid while keeping `GET /torque` as a server fallback.

### Addendum (2026-12-11)

Google Play blocked Torque Pro on the user's Pixel 10 Pro (Android 16) due to Torque's legacy `targetSdk`. We accelerated Phase 2 into a side-by-side Android app copy in `android-v2/` (initially `com.mazdafuel.advisor.v2`, later renamed to `com.obd2spyware.app`, `"obd2 spyware"`) with direct `vLinker FD` Bluetooth Classic SPP polling, built-in Mazda3 PID probing, and offline safety alerts, leaving `android/` (`com.mazdafuel.advisor`) untouched as a working fallback and using **Car Scanner ELM OBD2** as an optional free second-opinion scanner.

## Considered Options

- **FastAPI local web dashboard (HTML/Leaflet/Chart.js)**: Rejected because browsers cannot access Android barometer, Activity Recognition, background accelerometers, or `NotificationListenerService`.
- **Full native Bluetooth OBD on Day 1 (Option A)**: Deferred to Phase 2 to avoid debugging Bluetooth reconnects and unverified 2024 Mazda3 PIDs simultaneously before hardware arrives.
- **Permanent Torque Pro companion (Option C)**: Rejected due to permanent multi-app background friction and timestamp interpolation between separate OBD and sensor streams.
