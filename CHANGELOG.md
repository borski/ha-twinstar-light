# Changelog

All notable changes to this project are documented in this file.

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
