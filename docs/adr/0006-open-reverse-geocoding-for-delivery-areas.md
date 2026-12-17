---
status: accepted
---

# Use OpenStreetMap Nominatim with Spatial Caching and Multi-Source Cascade for Delivery Areas

We decided to resolve **Delivery Area** labels for **Delivery Orders** using OpenStreetMap Nominatim (ODbL, throttled to 1 req/sec) cached locally in SQLite on a ~200 m spatial grid (`geocode_cache`), paired with a multi-source location cascade across `notification_events`, `companion_samples`, `telemetry_log`, and `timeline_visits`. Because Uber Eats weekly statement PDFs contain no geographic data and [ADR-0001](0001-open-enrichment-apis-over-google-maps.md) prohibits warehousing Google Maps Platform responses in local SQLite, open reverse geocoding lets us automatically discover neighborhoods (`neighbourhood` / `suburb` / `quarter` / `hamlet` / `residential`, falling back to `city`/`town`/`village` + `postcode`) while keeping raw customer street addresses out of `order_tags` and allowing `area_aliases` to merge or rename areas without re-fetching.

## Considered Options

- **OpenStreetMap Nominatim + ~200 m SQLite spatial cache + multi-source cascade** *(chosen)*: Zero API cost, legally cacheable under ODbL, automatic neighborhood-first discovery, and supports `area_aliases` and manual overrides.
- **Google Geocoding API**: Rejected due to Google Maps Platform Terms of Service §3.2.3 local-caching restrictions and per-request cost.
- **Static manual polygons/circles in `config.yaml`**: Rejected because it requires pre-defining every local neighborhood boundary by hand rather than discovering areas from actual trips and consolidating them via `area_aliases`.
