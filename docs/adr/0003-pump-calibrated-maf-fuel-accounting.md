---
status: accepted
---

# Use Pump-Calibrated MAF Fuel Integration for Trip and Shift Accounting

We decided to compute per-trip and per-shift fuel consumption by integrating OBD-II Mass Air Flow (`0x10`) and commanded equivalence ratio (`0x44`), scaled by a rolling calibration factor fitted across the last 3–5 full-tank refuels (`is_full_tank = true`, carrying partial refuels forward), and to use that figure in place of flat tank-average MPG in Uber Eats P&L whenever a shift has complete OBD coverage (falling back to tank-average MPG with an explicit `fuel_source` tag otherwise). Raw tank-level sensor deltas (`0x2F`) are too coarse and slosh-prone for single trips, and Mode 01 direct fuel rate (`0x5E`) is frequently omitted on gasoline Mazda Skyactiv-G PCMs.

## Considered Options

- **Tank-level deltas (`0x2F`)**: Rejected for per-trip accounting due to float quantization (~0.5–1% steps) and grade/cornering slosh.
- **Flat tank-average MPG across all shifts**: Retained only as fallback when OBD coverage is incomplete; otherwise misattributes highway vs. stop-and-go delivery burn.
- **Pump-calibrated MAF + Lambda integration** *(chosen)*: Isolates true physical burn per trip and cancels seasonal E10 stoichiometry and sensor bias within ~1–2%.
