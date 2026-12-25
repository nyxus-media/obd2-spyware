# Mazda Fuel Advisor

Personal vehicle telemetry, fuel-stop advisory, vehicle-health monitoring, and Uber Eats shift profitability tracking for a single driver and vehicle.

## Language

### Fuel & Calibration

**Refuel**:
A fuel purchase recorded at a gas station, capturing volume, price per gallon, station, payment card, and odometer reading.
_Avoid_: Fill-up log, gas receipt, fuel transaction

**Full-Tank Refuel**:
A Refuel where the tank is filled to automatic pump shutoff, closing a Calibration Window.
_Avoid_: Complete fill, full fill-up

**Partial Refuel**:
A Refuel that adds fuel without filling to shutoff, whose gallons carry forward into the next Full-Tank Refuel before recalibrating.
_Avoid_: Top-off, splash-and-go

**Calibration Factor**:
A rolling multiplier that aligns estimated engine fuel burn to actual pump-dispensed gallons across recent Full-Tank Refuels.
_Avoid_: Bias multiplier, correction ratio

**Calibration Window**:
The driving span between two consecutive Full-Tank Refuels with continuous telemetry coverage, used to compute the Calibration Factor.
_Avoid_: Tank interval, refuel cycle

### Trips & Capture Sessions

**Ignition Cycle**:
One continuous engine-on-to-engine-off run, used to count cold starts, warm restarts, and starter voltage dips.
_Avoid_: Engine run, key cycle

**Personal Trip**:
A logical A-to-B drive outside Shift Mode, stitching consecutive Ignition Cycles whose engine-off pause is at most 3 minutes and splitting on longer stops.
_Avoid_: Errand, personal leg

**Trip Category**:
A driver-selected or auto-inferred classification for a drive: Uber Eats Shift, Personal Errand, Road Trip, or Commute.
_Avoid_: Trip tag, drive label

**Shift Mode**:
A live driving state toggled by the driver to keep all Ignition Cycles, restaurant waits, and parking pauses grouped inside one active Shift regardless of stop duration.
_Avoid_: Delivery toggle, work mode

**Notification Event**:
A locally captured timestamped signal from a delivery-app notification (offer, pickup, or dropoff), logged to compare live activity against retroactive weekly statement reconciliation.
_Avoid_: Notification scrape, live order log

### Delivery & Location Context

**Shift**:
A contiguous block of Uber Eats delivery work grouping deliveries, waiting intervals, and driving legs for profitability and tax accounting.
_Avoid_: Work session, delivery run

**Active Delivery**:
Distance and time spent fulfilling an Uber Eats order from dispatch acceptance through customer dropoff.
_Avoid_: Live delivery, order miles

**In-Shift Deadhead**:
Distance and time driven during an active Shift while repositioning or waiting between orders without an active delivery.
_Avoid_: Empty miles, idle driving

**Shift Bookend**:
Driving immediately before the first order or after the last order of a Shift, such as commuting from or back to Home.
_Avoid_: Commute leg, buffer miles

**Timeline Visit**:
A stationary place stay imported from an on-device Google Maps Timeline export, used strictly for human-readable place labels rather than distance or fuel accounting.
_Avoid_: Map stop, Google location

**Delivery Order**:
A single fulfilled Uber Eats dispatch parsed from a weekly statement, combining its base fare, customer tip, and timestamps.
_Avoid_: Statement order, trip row, earning event

**Delivery Area**:
A canonical geographic label (resolved neighborhood-first from open reverse geocoding, falling back to place and ZIP, or an Area Alias) used to attribute pickup staging and customer dropoff tip patterns.
_Avoid_: Zone, hotspot, neighborhood tag

**Area Alias**:
A driver-defined canonical label that renames or merges one or more raw reverse-geocoded area keys into a single Delivery Area.
_Avoid_: Zone override, place nickname

**Time-of-Day Block**:
A configured local-time window anchored to a Delivery Order's dispatch timestamp (Breakfast, Lunch, Afternoon, Dinner, Late Night, or Overnight).
_Avoid_: Daypart, shift slot, time bucket

**Season**:
A meteorological three-month calendar season (Winter, Spring, Summer, or Fall) derived from a Delivery Order's local dispatch date.
_Avoid_: Quarter, period

**Delivery Hub**:
A named cluster of restaurants where the driver can stage and receive steady dispatches during its active operating hours, either as the primary home hub or an active secondary hub.
_Avoid_: Hotspot, staging zone, secondary market

**Return Deadhead**:
Unpaid repositioning distance required after a customer dropoff to return to an active Delivery Hub or, near the end of a Shift, toward Home.
_Avoid_: Bounce-back miles, empty return

**Offer Capture**:
An observed incoming delivery dispatch offer presented to the driver before acceptance or rejection, recording offered payout, distance, estimated duration, and dropoff location hint.
_Avoid_: Screen scrape, raw ping

**Offer Verdict**:
An advisory classification (`TAKE`, `BORDERLINE`, or `SKIP`) comparing an offer's effective payout per mile (including Return Deadhead) against the driver's floor and target thresholds.
_Avoid_: Ping score, accept signal
