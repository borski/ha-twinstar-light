# Twinstar LightControl BLE Protocol Reference

This document records the Bluetooth Low Energy (BLE) GATT protocol used by Twinstar LightControl aquarium LED controllers. It contains observed protocol facts only and is written cleanly for interoperability.

## Sources and Confidence Labels

Every protocol claim in this document carries a source label indicating its verification level:

- **HARDWARE**: Directly observed against a 900SA V unit running firmware `3.0.0_c2` (advertised as `Twinstar Pro v3`).
- **APP**: Derived from protocol behavior of the official Twinstar LightControl Android application (version 2.1.6). Not yet confirmed against live hardware unless also marked **HARDWARE**.
- **600S**: Documented by [cardentey/ha-twinstar-light-pro](https://github.com/cardentey/ha-twinstar-light-pro), tested on a Twinstar 600S controller (v1 dialect).

## Safety Warnings

> **WARNING: Do not write to characteristic `0xfeed`.**
> Characteristic `0000feed-0000-1000-8000-00805f9b34fb` is the over-the-air (OTA) firmware update data channel (APP). Writing arbitrary payloads to it can corrupt controller firmware.

> **WARNING: Do not send `OTA:*`, `PCut*`, or factory reset commands.**
> Never send commands starting with `OTA:` (firmware flashing), commands starting with `PCut` (`PCutOff` and related forms whose behavior is not fully documented), or factory reset sequences (`TOffAll`, `SCH:RESET`). Clients and raw-command tools should reject these prefixes before transmitting.

## Advertising, Discovery, and Connection Model

- **Advertised name**: The official app scans for names containing `LightControl`, `Twinstar`, or `TWINSTAR` (APP). Observed examples include `Twinstar Pro v3` (HARDWARE) and `Twinstar Light Pro*` (600S).
- **Advertisement payload**: Advertisements contain no service UUIDs and no manufacturer data (HARDWARE).
- **MAC addresses**: Observed OUI prefixes vary across hardware generations, including `94:51:DC` on a 900SA V unit (HARDWARE) and `50:78:7D` on a 600S unit (600S). Discovery must therefore match advertised names and confirm GATT service `0x0180` after connecting.
- **Security and MTU**: No Bluetooth pairing or link encryption is used. Negotiated MTU is 512 bytes (HARDWARE).
- **Firmware chip tags**: Firmware strings end with `_c2` or `_c3` (APP, HARDWARE saw `3.0.0_c2`), which likely denote ESP32-C2 or ESP32-C3 modules (unconfirmed inference).
- **Single-connection limit (HARDWARE)**: The controller accepts only one BLE connection at a time. In hardware testing, holding a connection for 91 seconds caused advertisements to stop completely on a nearby Bluetooth proxy, and advertisements resumed within seconds of disconnecting. Clients that want to coexist with the official app must connect on demand, complete their exchange, and disconnect.

## GATT Layout

Primary service UUID: `00000180-0000-1000-8000-00805f9b34fb` (HARDWARE, APP).

| Characteristic | Full UUID | Properties | Role | Source |
|---|---|---|---|---|
| `0xdead` | `0000dead-0000-1000-8000-00805f9b34fb` | write | Plain ASCII command input | HARDWARE, APP |
| `0xfef4` | `0000fef4-0000-1000-8000-00805f9b34fb` | read | Plain ASCII reply to the most recent query | HARDWARE, APP |
| `0xfef5` | `0000fef5-0000-1000-8000-00805f9b34fb` | read, write, notify | Local wall clock formatted as `yyyyMMddHHmmss` | HARDWARE, APP |
| `0xfeed` | `0000feed-0000-1000-8000-00805f9b34fb` | write | OTA firmware transfer channel. Do not write. | APP |

### Transaction Model

Queries are performed as a write to `0xdead` (write with response), a short turnaround delay of roughly 100 to 200 ms (150 ms works reliably on hardware), and a read of `0xfef4` (HARDWARE, APP).

Two behavioral quirks of `0xfef4` were confirmed on hardware:

1. **The reply slot re-answers the last answered query (HARDWARE)**: `0xfef4` is not a one-shot buffer. Every read returns a fresh answer to the most recent query that produced a reply, including after reconnecting. Example: with `livestatus` as the last query, writing `ON` and then reading `0xfef4` returned `LIVE:PWR=ON,...` without asking again. With `colorvalues` as the last query, writing `R0_G0_B100_W0` and reading returned `CL:0,0,100,0`.
2. **Silent drop on unsupported queries (HARDWARE)**: When a query produces no reply (for example, `timer2color` on firmware `3.0.0_c2` with no Timer 2 configured), `0xfef4` stays unchanged and returns the previous query's text.

Reliable clients must validate that the text read from `0xfef4` matches the expected shape of the query sent and retry briefly on mismatch. This client also primes `0xfef4` with a different-shape query (such as `version`) when the slot already holds a reply of the target query's shape. On firmware `3.0.0_c2` that primer is redundant, because a same-shape reply is always fresh. It is kept because other firmware is untested.

## Product Families and Model Detection (APP)

The official app classifies controllers into nine product families:

| Family | Protocol version | Channels | Boost | Timers | Plant Start max days |
|---|---|---|---|---|---|
| Standard v1 | 1 | Master `A` only | None | Timer 1 | 25 |
| Standard v2 | 2 | Master `A` only | None | Timer 1, Timer 2 | 60 |
| Standard v3 | 3 | Master `A` only | None | Timer 1, Timer 2 | 60 |
| Standard v4 | 4 | Master `A` only | None | Timer 1, Timer 2 | 60 |
| Pro v1 | 1 | `A`, `R`, `G`, `B`, `W` | 1 slot | Timer 1 | 25 |
| Pro v2 | 2 | `A`, `R`, `G`, `B`, `W` | 2 slots | Timer 1, Timer 2 (+ color) | 60 |
| Pro v3 | 3 | `A`, `R`, `G`, `B`, `W` | 2 slots | Timer 1, Timer 2 (+ color) | 60 |
| Pro v4 | 4 | `A`, `R`, `G`, `B`, `W` | 2 slots | Timer 1, Timer 2 (+ color) | 60 |
| Pro B+ | 3 | `A`, `R`, `G`, `B`, `W` | None | Timer 1, Timer 2 (+ color) | 60 |

### Detection Rules (APP)

1. **From advertised name**:
   - A name matching `b+` as a standalone token (case-insensitive regex `(^|[^a-z0-9])b\s*\+`) identifies **Pro B+**.
   - Containing `pro` selects the Pro series, otherwise Standard.
   - A `v<N>` token gives version `N`.
   - If no `v<N>` token is present, version defaults to `1`, except when the name starts with `twinstar`, does not contain `light`, and contains `standard` or `pro`, in which case version is `3`.
2. **Refinement from `version` reply**:
   - A firmware string containing `BLINE` identifies **Pro B+**.
   - Major version `1` selects the v1 dialect.

## Commands (APP unless noted)

All commands are plain ASCII strings written to `0xdead`. The official app sends bare strings with no terminator (APP). On the 600S (v1), `cardentey/ha-twinstar-light-pro` appends a trailing null byte `\x00` (600S).

### Power

- **v3, v4, and Pro B+**: `ON` and `OFF` (uppercase).
- **v1 and v2**: `on` and `off` (lowercase). On 600S, sent as `on\x00` / `off\x00` (600S).
- **Pro v3 low-brightness quirk**: When turning on at brightness 2 or lower, the app sends `A3`, then `ON`, then `A2` (APP).

### Brightness and Color Channels

- Master brightness: `A<0-100>` (use power off rather than `A0` to turn the light off).
- Individual channels (Pro models): `R<0-100>`, `G<0-100>`, `B<0-100>`, `W<0-100>` (`W` is the white plant-grow channel).
- Combined single-write form (v2+): underscore-separated fields such as `A100_R100_G100_B100_W100`.

### Timers

- **Timer 1 enable/update**: `TOn:HHMM_HHMM_<sunrise_min>_<sunset_min>` (24-hour start/end, sunrise and sunset ramp durations 0 to 60 minutes). Disable with `TOff`.
- **Timer 2 enable/update (v2+ and B+)**: `TOn2:HHMM_HHMM_<sunrise_min>_<sunset_min>`. Disable with `TOff2`.
- **Timer 2 color mix (Pro v2+ and B+)**: `T2C:ON:rrr:ggg:bbb:www` (channels zero-padded to 3 digits, 000 to 100) or `T2C:OFF`.
- **Timer 1 wipes Timer 2**: The official app warns that changing Timer 1 deletes Timer 2 settings (APP). Clients updating Timer 1 should snapshot Timer 2 and its color mix beforehand and restore them if cleared.
- **Long combined timer form**: A longer format `<a>_<b>TOn:..._A.._R.._G.._B.._W.._<boost_0_or_1>_<boost_start>_<boost_min>` exists in the app, but the two leading numbers are not decoded and this form is unused.

### Boost (Pro v1 to v4, not Pro B+)

- **Manual toggle (not implemented)**: `BoostOn` / `BoostOff` exist in the app's command builder, but nothing in app 2.1.6 calls them. On Pro v3 hardware `BoostOn` produced one visible blink and no change in `livestatus` (`BREM` stayed `0`) or `booststate` over 15 seconds (HARDWARE). This integration does not send either command.
- **Scheduled Boost**: `BoostTime:HHMM_<minutes>` (slot 1) and `BoostTime2:HHMM_<minutes>` (slot 2, v2+).
- **Disable scheduled Boost**: `BoostOff1` and `BoostOff2` on v2+. On v1, disabling sends `BoostTime:0000_001`.

### Clock

- **v2+ and Pro B+**: Read or write local wall time formatted as `yyyyMMddHHmmss` on characteristic `0xfef5` (HARDWARE read verified, APP write).
- **v1 (600S)**: Writes `yyyyMMddHHmmss` to `0xdead` (600S).
- Some controllers reset their clock after a power loss (APP), so periodic clock checks keep timers accurate.

### Plant Start Ramp Schedules and Other Commands (Reference Only)

- **Plant Start ramp**: `SCH:SET:<count>_<v1>_<v2>_...` (up to 60 days on v2+), `SCH:UPDATE:<day>_<values>`, `SCH:ON`, `SCH:OFF`. On v1: `SCH:ON:a,b`, `SCH:p<n>:a,b,c`, `SCH:end:...` (up to 25 days). Out of scope for v1 of this integration.
- **Device name**: `USER:<name>` (up to 15 characters). Out of scope for v1.
- **Unsafe / blocked commands**:
  - `OTA:START:<size>`, `OTA:FINISH`, `OTA:ABORT`, `otastatus`, and writes to `0xfeed` (OTA firmware update).
  - `PCutOff` and other `PCut*` prefixes (undocumented power-cut flag).
  - Factory reset sequence on v2+: `TOffAll`, `BoostOff1`, `BoostOff2`, `PCutOff`, `SCH:RESET`, `A100_R100_G100_B100_W100`, followed by power command.

## Queries and Reply Shapes

| Query | Expected Reply Format | Source |
|---|---|---|
| `powerstatus` | `ON` or `OFF` | HARDWARE, APP |
| `brightlevel` | Bare integer `0` to `100` (HARDWARE). Parsers should also accept `brightlevel:<n>` for other firmware. | HARDWARE, APP |
| `colorvalues` | `CL:r,g,b,w` | HARDWARE, APP |
| `version` | `VER:<x.y.z>_<chip>` (for example `VER:3.0.0_c2`) or `BLINE` variant | HARDWARE, APP |
| `username` | `USER:<name>` or `USER:NONE` | HARDWARE, APP |
| `timerstate` | v2+: `T1:HHMM_HHMM_<sunrise>_<sunset>_<brightness>_<ON or OFF>` or `T1:NONE`. The trailing field is not an enabled flag (see Timer results below). v1: `TOn:HHMM_HHMM_<sunrise>_<sunset>` or `TOff`. | HARDWARE, APP |
| `timer2state` | `T2:HHMM_HHMM_<sunrise>_<sunset>_<brightness>_<ON or OFF>` or `T2:NONE` | HARDWARE (`T2:NONE`), APP |
| `timer2color` | `T2C:ON:rrr:ggg:bbb:www` or `T2C:OFF:...` (may return no reply if Timer 2 is unset) | APP, HARDWARE (no reply when unset) |
| `booststate` | v2+: `B1:HHMM_<minutes>_YES` or `B1:NONE`. v1: `BoostOn:HHMM_<minutes>` or `BoostOff`. | HARDWARE (`B1:NONE`), APP |
| `boost2state` | `B2:HHMM_<minutes>_YES` or `B2:NONE` | HARDWARE (`B2:NONE`), APP |
| `schedulestate` | `SCH:ON` or `SCH:OFF` | HARDWARE (`SCH:OFF`), APP |
| `scheduleday` | `SCHDAY:<day>/<total>` or `SCHDAY:NONE` | HARDWARE (`SCHDAY:NONE`), APP |
| `schedulelist` | `SCHLIST:<count>:<n>:<v1,v2,...>` or `SCHLIST:NONE` | HARDWARE (`SCHLIST:NONE`), APP |
| `livestatus` | `LIVE:<KEY>=<VAL>,...` comma-separated key/value pairs | HARDWARE |

## Hardware Results (900SA V, Firmware `3.0.0_c2`)

All 14 read-only queries were executed once over direct BLE against a 900SA V unit (`Twinstar Pro v3`, firmware `3.0.0_c2`, OUI `94:51:DC`) while powered off at default settings with no timers configured. Using a 150 ms write-to-read wait, each query averaged about 270 ms and all 14 queries completed in 5.6 seconds including connection setup (HARDWARE).

| Query | Raw Reply on Firmware `3.0.0_c2` |
|---|---|
| `version` | `VER:3.0.0_c2` |
| `username` | `USER:NONE` |
| `powerstatus` | `OFF` |
| `brightlevel` | `100` |
| `colorvalues` | `CL:100,100,100,100` |
| `timerstate` | `T1:NONE` |
| `timer2state` | `T2:NONE` |
| `timer2color` | *(no reply, `0xfef4` retained the previous query's value)* |
| `booststate` | `B1:NONE` |
| `boost2state` | `B2:NONE` |
| `schedulestate` | `SCH:OFF` |
| `scheduleday` | `SCHDAY:NONE` |
| `schedulelist` | `SCHLIST:NONE` |
| `livestatus` | `LIVE:PWR=OFF,BRI=100,PREV=OFF:0,RAMP=IDLE:0:0,LREM=0,BREM=0,WAVG=100,MAVG=100,MUSE=2,DAYS=1` |

Reading `0xfef5` returned the exact local wall-clock time to the second (HARDWARE).

### Write Command Results (2026-12-22)

Set commands were sent to the same unit over direct BLE with a person watching the light. Readbacks below are raw replies.

**Power**

- `ON` and `OFF` (uppercase) work. `ON` is reported immediately: `powerstatus` answered `ON` 150 ms after the write.
- `OFF` fades the light out, and the controller keeps reporting `ON` until the fade finishes. Measured time from the `OFF` write until `powerstatus` answered `OFF`: under 0.6 s from 2% brightness, between 0.6 and 1.3 s from 30%, between 2.0 and 2.7 s from 100%. Clients must poll after `OFF` instead of trusting one early read.
- Brightness and channel levels survive an off/on cycle.

**Brightness and channels**

- `A30` and `A3` while on take effect immediately with matching `brightlevel` readback. The light stays lit and flicker-free at 3% and 2%.
- Combined channel writes without `A` (`R100_G0_B0_W0`, `R0_G100_B0_W0`, `R0_G0_B100_W0`, `R0_G0_B0_W100`) are accepted in one write, and `colorvalues` matches each. Master brightness stayed at 30 throughout, so channels are independent of `A`.
- `R`, `G`, and `B` each light only their own diodes. `W` lights every remaining diode, which on the 900SA V is two visually different emitter types.
- Turning on from off at 2% with the app's sequence (`A3`, `ON`, `A2`) produced a lit light reporting `ON` and `2`. Whether a plain `ON` then `A2` misbehaves was not tested.
- Not tested: a combined write that includes `A` (`A.._R.._G.._B.._W..`).

**Timer 1**

- `TOn:2051_2053_1_1` was answered by `timerstate` as `T1:2051_2053_1_1_100_OFF`. The timer fired at 20:51:00 by the controller clock. A second timer, `TOn:2100_2103_0_0`, read back as `T1:2100_2103_0_0_100_OFF`, and the light was seen lit during its window and reported `OFF` at 21:03.
- The trailing `ON`/`OFF` field is therefore not an enabled flag. Its meaning is unknown. The official app's timer screen ignores it and treats any `T1:` reply with a schedule as an enabled timer. This integration does the same.
- Sunrise starts at the on time. Sunset ends at the off time, so it starts at off time minus the sunset duration. With a 2 minute window and 1 minute ramps the light spent no time at full output.
- During a ramp `livestatus` reports the real output: `BRI` climbed 3, 8, 12 ... 100 over 60 s and back down, and `RAMP` read `SUNRISE:<seconds left>:<current brightness>` then `SUNSET:<seconds left>:<current brightness>`. `brightlevel` stayed at the target (`100`) the whole time. `LREM` counted down 2, 1, 0 minutes.
- After the window the timer stays stored. `TOff` clears it and `timerstate` returns `T1:NONE`.
- Not tested: Timer 2, `timer2color` with Timer 2 set, whether writing Timer 1 clears Timer 2, and the sampled value of the trailing field inside an active window.

**Boost**

- `BoostOn` and `BoostOff`: see the Boost command section. One blink, no status change.
- Scheduled Boost (`BoostTime:`) was not tested on hardware.

**Not tested on hardware**: clock write to `0xfef5`, notifications on `0xfef5`, `USER:` rename, Plant Start commands.

### `livestatus` Field Notes

The `livestatus` keys below are matched by name to the app's snapshot fields. Entries marked HARDWARE were observed changing on the 900SA V. The rest are inferences, and clients should tolerate unknown keys:

- `PWR`: Power state (`ON` / `OFF`) (HARDWARE)
- `BRI`: Actual output brightness right now (`0` to `100`). Equals the master brightness when idle and tracks the ramp during sunrise and sunset (HARDWARE)
- `LREM`: Lighting minutes remaining in the active timer window (HARDWARE)
- `BREM`: Boost minutes remaining
- `WAVG`, `MAVG`: Weekly and monthly average brightness
- `MUSE`: Monthly average usage minutes
- `DAYS`: Completed tracking days
- `RAMP`: `IDLE:0:0` when no ramp is running, otherwise `SUNRISE:<seconds left>:<current brightness>` or `SUNSET:<seconds left>:<current brightness>` (HARDWARE)
- `PREV`: Not decoded. It read `OFF:0` through every test

## Hardware Results (900SA V, Firmware `3.1.1_c2`, 2026-12-22)

Run through Home Assistant and an ESPHome Bluetooth proxy, reading `livestatus`, `timerstate`, `brightlevel`, `powerstatus`, and `colorvalues` back after every step. Nobody was watching the light, so these are the controller's own reports. Flicker and noise were not checked.

- Queries: same GATT layout and replies as `3.0.0_c2`. `timer2color` now answers `T2C:OFF:100:000:000:100` while Timer 2 is off.
- Power and brightness: on at 30% read back `ON` and `brightlevel` 30. Off read back `OFF`.
- **A timer runs at the brightness the light had when the timer was written.** With `brightlevel` 30, `TOn:2341_2344_1_1` read back as `T1:2341_2344_1_1_30_OFF`. The sunrise climbed linearly from 2 to 30 over 60 seconds, held at 30, and the sunset fell from 30 to 0 over 60 seconds, ending at the off time.
- Changing brightness afterwards (`A10`) does not change a stored timer. The fifth field stayed 30.
- Rewriting the timer stores the current level. After `A10`, a new `TOn:` read back with fifth field 10.
- The trailing field in `timerstate` reads `ON` while the timer window is running and `OFF` before and after it. It is still not an enabled flag.
- After a timer's sunset finishes, `brightlevel` and `livestatus` `BRI` read 0 while the light is off. The level is not lost. A plain `ON` came back at 30, and a `TOn:` written in that state stored 10, the last level set, not 0.
- `LREM` counts whole minutes left in the window (3, 2, 1, 0).
- `TOff` cleared the timer (`T1:NONE`).
- `WAVG`, `MAVG`, and `MUSE` moved from 0 to 18, 18, and 6 after about 11 minutes of light at 2 to 30%. Meaning still unknown.

## Open Questions Pending Hardware Verification

Power, brightness, channel, and Timer 1 writes are verified on Pro v3 (see Write Command Results). Still open (see [hardware-acceptance.md](hardware-acceptance.md)):

1. Whether a combined write that includes `A` (`A.._R.._G.._B.._W..`) works.
2. Whether the Pro v3 low-brightness turn-on sequence (`A3`, `ON`, `A2`) is needed, or only harmless, on firmware `3.0.0_c2`.
3. Whether `timer2color` starts answering once Timer 2 is configured on firmware `3.0.0_c2`. On `3.1.1_c2` it answers even with Timer 2 off.
4. Whether writing Timer 1 clears Timer 2 on firmware `3.0.0_c2`.
5. The trailing `ON`/`OFF` field in `timerstate` reads `ON` while the window is running on `3.1.1_c2`. Unconfirmed for `timer2state` and for other firmware.
6. Whether scheduled Boost works and how `BREM` and the `booststate` flag behave during a Boost window.
7. What `PREV` in `livestatus` means.
8. Whether `0xfef5` accepts a clock write as the app does, and whether it sends any useful notifications.
9. Dialect details for v1 controllers (null terminator requirement, clock write target `0xdead`) and every model family other than Pro v3.
