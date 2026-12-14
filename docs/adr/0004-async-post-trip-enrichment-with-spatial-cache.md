---
status: accepted
---

# Enrich Elevation and Weather Asynchronously Post-Trip with Local SQLite Caching

We decided to keep live telemetry ingestion strictly local and sub-50 ms, running USGS 3DEP EPQS elevation lookups and Open-Meteo / NOAA NWS (`<LOCAL_NWS_STATION>`) weather lookups asynchronously after a trip completes rather than inline during live telemetry uploads. Elevation lookups are cached locally in SQLite on a ~10 m spatial grid and weather lookups are cached by hour, because elevation and weather serve historical analysis rather than real-time alerts and USGS EPQS accepts only single-point HTTP requests without native batching.
