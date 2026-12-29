# Changelog

All notable changes to this project are documented in this file.

## [0.1.2] (2026-12-28)

### Security
- Restricted `twinstar_light.send_raw_command` to Home Assistant administrators. Non-admin users now receive an `Unauthorized` error, and unknown user contexts receive `UnknownUser`.

### Added
- Scheduled Boost enable/disable switches (`Boost 1` and `Boost 2` per model capabilities) with persisted draft schedules, matching the Timer 1 and Timer 2 draft behavior introduced in 0.1.1. Editing a Boost start time or duration while Boost is off now updates the saved draft in Home Assistant instead of immediately arming a daily Boost on the light.

### Fixed
- Entities and services no longer backfill fabricated defaults when the controller has not reported the current setting (`None`). Single RGBW channel edits, partial Timer 2 color updates in `twinstar_light.set_timer`, timer edits and arming, and Boost edits and arming now query the controller directly first and raise a `HomeAssistantError` if the light still does not reply, preventing accidental overwrites of settings configured in the Twinstar app.
- Turning the light on without a brightness now reads the brightness back. After a timer's sunset the light reports brightness 0 while off, so the light entity showed 0% until the next poll even though the light had come back at its remembered level.

### Tested
- Write test on firmware `3.1.1_c2` (900SA V) through Home Assistant: power, brightness, Timer 1 with ramps, arming a drafted schedule from the timer switch, and disarming. A timer runs at the brightness the light had when the timer was written. See `docs/PROTOCOL.md`.

## [0.1.1] (2026-12-22)

### Fixed
- Timer on time, off time, and ramp entities no longer read Unknown while a timer is off. A disabled timer stores nothing on the light, so the schedule is now kept in Home Assistant, shown while the timer is off, and sent when the timer switch turns on. A new device starts with 09:00 to 17:00 and 30 minute ramps.
- Editing a time or ramp while a timer is off no longer arms the timer. Only the timer switch does.
- The schedule survives turning the timer off, reloading the integration, and restarting Home Assistant. A schedule set in the Twinstar app is picked up on the next poll.
- The firmware sensor and the device page show `3.1.1_c2` instead of the raw `VER:3.1.1_c2` reply.

### Tested
- Read-only report on firmware `3.1.1_c2` (900SA V). Same layout and replies as `3.0.0_c2`, and `timer2color` now answers when Timer 2 is off.

## [0.1.0] (2026-12-22)

First release.

### Fixed after hardware testing (900SA V, firmware `3.0.0_c2`)
- Turning the light off no longer leaves it showing on. The controller reports `ON` until its fade-out finishes (up to about 2.7 seconds from full brightness), so the client now polls `powerstatus` for up to 5 seconds after `OFF`.
- Timer switches no longer show an armed timer as off. The trailing `ON`/`OFF` field in `timerstate` replies is not an enabled flag.
- Removed the manual Boost switch. The official app never sends `BoostOn`, and on hardware it does nothing useful. Scheduled Boost entities remain.

### Added
- Unofficial Home Assistant 2026.12 custom integration (`twinstar_light`) for Twinstar LightControl Bluetooth aquarium light dimmers.
- Pure-Python BLE protocol library (`custom_components/twinstar_light/protocol`) with zero Home Assistant imports and capability definitions for all nine controller families (Standard v1 to v4, Pro v1 to v4, and Pro B+).
- On-demand Bluetooth connection management with a configurable idle disconnect window (default 8 seconds, range 2 to 60 seconds) so the official Twinstar app continues to work alongside Home Assistant.
- Config flow with Bluetooth discovery, manual device selection, GATT service verification, model auto-detection, options flow (model override, poll interval, idle disconnect window), and reconfigure support.
- Entities built from controller capabilities: main light (brightness or RGBW), per-channel Red, Green, Blue, and Plant white number controls, Timer 1 and Timer 2 switches, times, and sunrise/sunset ramp numbers, Boost 1 and Boost 2 schedule times and durations, firmware version sensor, lighting and Boost remaining time sensors, disabled-by-default signal strength sensor, and clock sync button.
- Automatic clock drift correction (more than 60 seconds) during polls and automatic Timer 2 backup/restore when writing Timer 1 on dual-timer models.
- Services: `twinstar_light.set_timer`, `twinstar_light.set_boost_schedule`, and `twinstar_light.send_raw_command` with safety checks blocking `OTA:`, `PCut`, and factory reset commands.
- Standalone CLI tool (`tools/twinstar_cli.py`) with `scan`, `dump`, `status`, `repl`, and strictly read-only MAC-redacted `report` subcommands.
- Original neutral aquarium light brand icons (`icon.png` and `icon@2x.png`) for the Home Assistant Marketplace.
- Protocol reference (`docs/PROTOCOL.md`), Home Assistant 2026.12 conventions record (`docs/ha-conventions.md`), and hardware acceptance checklist (`docs/hardware-acceptance.md`).
