---
status: accepted
---

# Use Open Enrichment APIs Instead of Google Maps Platform for Archived Telemetry

Although `obd2 spyware` already uses Google Places API for live gas-station lookup, we decided to keep all raw OBD-II and GPS traces strictly local in SQLite and enrich archived trips exclusively with public-domain and open-license sources: USGS 3DEP EPQS (1 m LiDAR elevation), Open-Meteo Historical Weather, NOAA NWS (`<LOCAL_NWS_STATION>`), and on-device Google Maps `Timeline.json` exports for offline place labels. Google Maps Platform Terms of Service §3.2.3 prohibit caching or warehousing Elevation API and Routes/Roads geometries in a local database, whereas USGS 3DEP and NWS are public domain and Open-Meteo is CC BY 4.0.

## Considered Options

- **Google Maps Elevation + Roads APIs**: Rejected due to ToS §3.2.3 local-storage bans and recurring per-SKU costs beyond monthly caps.
- **USGS 3DEP EPQS + Open-Meteo + NWS + offline `Timeline.json`** *(chosen)*: Zero cost, legally cacheable in local SQLite, and 1 m LiDAR resolution across covered US regions.
