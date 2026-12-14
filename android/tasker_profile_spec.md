# Android Edge Telemetry Spec (Google Pixel + 2024 Mazda3)

## 1. Recommended Setup: Vgate vLinker FD & Torque Pro Web Upload (`GET /torque`)
The simplest, most reliable pipeline skips Tasker completely and uses **Torque Pro's built-in Data Logging & Upload** over **Tailscale**:

- **Recommended Hardware:** **Vgate vLinker FD** (Bluetooth 3.0 Classic SPP for Android/Windows; HS-CAN + MS-CAN support; 3 mA BatterySaver sleep; handles Gen 4 Mazda3 CAN headers cleanly without paying extra for iOS MFi).
- **Torque Pro Settings -> Data Logging & Upload:**
  - **Upload to webserver:** Enabled
  - **Webserver URL:** `http://<TAILSCALE_WINDOWS_IP>:8742/torque?key=<TELEMETRY_API_KEY>`
  - **Logging interval:** `15`–`30` seconds
  - **Select what to log:** Fuel Level (`0x2F` or custom Mazda `0x2261b1`), Vehicle Speed (`0x0D`), and GPS Latitude/Longitude/Bearing.
- **Response Contract:** The server returns exact plain-text `OK!` (`HTTP 200`). If anything else is returned, Torque Pro treats the upload as failed and retries.

### Torque Pro `k`-Code Mapping (`GET /torque`)
| Query Param | Meaning | Conversion / Notes |
|---|---|---|
| `key` (or `X-API-Key` header) | Secret API key | Must match `TELEMETRY_API_KEY` in `.env` |
| `time` | Epoch milliseconds | Converted to UTC timestamp |
| `k2f` (or `k2261b1`) | Fuel Tank Level (%) | First matching key in `config.yaml` (`torque_fuel_pid_keys`) |
| `kff1005` | GPS Longitude | Mapped to `lon` |
| `kff1006` | GPS Latitude | Mapped to `lat` |
| `kff1007` | GPS Bearing | Degrees (`0–360`) |
| `k0d` | OBD-II Speed (km/h) | Converted to mph (`× 0.621371`); falls back to `kff1001` (GPS m/s) |

*(Incomplete profile/metadata packets missing fuel or GPS still return `OK!` so Torque Pro does not retry.)*

---

## 2. 2024 Mazda3 Fuel PID Notes
- Test standard SAE PID **`0x2F`** (Mode `01`, PID `2F`, formula `(A*100)/255`) first while ignition is on.
- On some Gen 4 Mazda3s (2019–2024), generic `012F` returns blank or updates slowly; if so, add a custom Mazda Mode 22 PID (`0x2261b1` on instrument cluster header `720`) in Torque Pro **Manage Extra PIDs/Sensors**. `GET /torque` automatically checks `k2f` first and falls back to `k2261b1`.

---

## 3. Pixel Battery & Background Execution Checklist
1. **Settings -> Apps -> Torque / Tailscale / ntfy -> App battery usage -> Unrestricted** (prevents Android Doze from killing background polling during Uber Eats deliveries).
2. Enable **"Only log when OBD connected"** in Torque Pro so it stops uploading when parked at home.

---

## 4. Alternative JSON Endpoint (`POST /telemetry`)
If you ever use Tasker, OwnTracks, or a custom Android script instead of Torque Pro's web upload:
- **Endpoint:** `POST http://<TAILSCALE_WINDOWS_IP>:8742/telemetry`
- **Headers:** `Content-Type: application/json`, `X-API-Key: <TELEMETRY_API_KEY>`
- **Payload Schema:**
```json
{
  "timestamp": "2026-12-08T21:30:00-05:00",
  "fuel_pct": 42.5,
  "lat": 39.7817,
  "lon": -89.6501,
  "bearing": 270.0,
  "speed_mph": 32.0,
  "active_destination": null,
  "source": "tasker",
  "raw_pid": "0x2F"
}
```
