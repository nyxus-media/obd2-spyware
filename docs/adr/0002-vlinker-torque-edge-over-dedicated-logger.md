---
status: accepted
---

# Use Vgate vLinker FD as the V1 OBD-II Adapter Over Dedicated Logger Hardware

We decided to use a **Vgate vLinker FD** (Bluetooth 3.0 Classic SPP, Android/Windows, HS-CAN + MS-CAN, ELM327/STN AT command set, ~\$39) paired with the user's Google Pixel uploading over Tailscale for both Uber Eats shifts and personal trips, rather than building a custom ESP32 CAN+GPS logger, buying a standalone Wi-Fi OBD device, or paying extra for the iOS-capable vLinker MC+. The vLinker FD delivers full Mazda CAN support (FORScan-grade HS-CAN/MS-CAN), stays safely under the 50 mA automotive parasitic-draw budget (51 mA active, 3 mA BatterySaver sleep), pairs with instant Pixel A-GPS fixes without cold-start dropout, and lowers adapter cost to ~\$39. *(See [ADR-0005](./0005-phased-native-android-app-over-web-dashboard.md) for the phased Torque Pro to native Android app software plan.)*

## Considered Options

- **Vgate vLinker MC+ (~\$60–\$70)**: Rejected because its primary premium over the vLinker FD is Apple MFi / iOS support, which is unnecessary for a Google Pixel.
- **DIY ESP32 + NEO-6M/M8N GPS + CAN transceiver (with optional solar panel)**: Rejected due to ~230–370 mA active draw requiring custom power-gating and automotive transient protection, 26–29 s GPS cold-start TTFF, windshield solar derating/Pin 16 backfeed risks, and hardware maintenance overhead.
- **MeatPi WiCAN Pro (\$89)**: Deferred as a potential future zero-phone option; offers ~3.8 mA sleep and home Wi-Fi upload, but lacks built-in GPS.
- **Vgate vLinker FD + Google Pixel** *(chosen)*: Lowest friction, ~\$39 hardware cost, HS-CAN/MS-CAN Mazda support, instant A-GPS, and 3 mA sleep draw.
