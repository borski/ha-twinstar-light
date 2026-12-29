# Twinstar LightControl for Home Assistant

<!-- ha-marketplace:exclude-start -->
[![Validate](https://img.shields.io/badge/Home%20Assistant-2026.12%2B-41BDF5?logo=homeassistant&logoColor=white)](https://www.home-assistant.io/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
<!-- ha-marketplace:exclude-end -->

An **unofficial** Home Assistant custom integration for Twinstar LightControl Bluetooth aquarium LED dimmers. This project is not affiliated with, sponsored by, or endorsed by Twinstar.

It provides local Bluetooth Low Energy (BLE) control with real state readback across all nine Twinstar LightControl controller families, while coexisting cleanly with the official Twinstar LightControl mobile app.

<!-- ha-marketplace:exclude-start -->
## Installation

### Home Assistant Marketplace (Recommended)

Requires Home Assistant **2026.12.0** or later.

1. Open **Settings > Marketplace** in Home Assistant.
2. Add this repository as a custom integration repository (or find **Twinstar LightControl** in the Marketplace catalog once listed).
3. Select **Install** and restart Home Assistant when prompted.

### Manual Installation

1. Download or clone this repository.
2. Copy `custom_components/twinstar_light` into your Home Assistant `config/custom_components/` directory.
3. Restart Home Assistant.
<!-- ha-marketplace:exclude-end -->

## Setup and Options

Once installed, powered-on dimmers advertising as `Twinstar*`, `TWINSTAR*`, or `LightControl*` are discovered automatically under **Settings > Devices & services**.

You can also add a light manually via **Settings > Devices & services > Add integration > Twinstar LightControl** and selecting from discovered Bluetooth devices.

During setup, Home Assistant briefly connects to confirm the controller exposes the Twinstar BLE service (`0x0180`), queries its firmware version to identify the model family, and disconnects.

### Integration Options

Open **Configure** on any configured light to adjust:

- **Model override**: Override the auto-detected controller family if your hardware behaves like a different generation.
- **Poll interval**: How often Home Assistant polls the light for state and clock drift. Range is 1 to 60 minutes (default 5 minutes).
- **Idle disconnect window**: How long Home Assistant keeps the Bluetooth link open after a user command so slider drags do not reconnect on every step. Range is 2 to 60 seconds (default 8 seconds).

Use **Reconfigure** from the device menu if you replace a controller or need to associate an existing entry with a new Bluetooth address.

## Supported Models

Controller capabilities are driven by a per-model capability table. Hardware verification status is labeled honestly below.

| Model family | Master brightness (`A`) | RGBW channels (`R/G/B/W`) | Boost | Timers | Plant Start ramp | Status |
|---|---|---|---|---|---|---|
| Standard v1 | Yes | No | No | Timer 1 | 25 days (future) | Implemented from the official app, untested, reports welcome |
| Standard v2 | Yes | No | No | Timer 1 and Timer 2 | 60 days (future) | Implemented from the official app, untested, reports welcome |
| Standard v3 | Yes | No | No | Timer 1 and Timer 2 | 60 days (future) | Implemented from the official app, untested, reports welcome |
| Standard v4 | Yes | No | No | Timer 1 and Timer 2 | 60 days (future) | Implemented from the official app, untested, reports welcome |
| Pro v1 | Yes | Yes | 1 slot | Timer 1 | 25 days (future) | Implemented from the official app, untested, reports welcome |
| Pro v2 | Yes | Yes | 2 slots | Timer 1 and Timer 2 (+ color) | 60 days (future) | Implemented from the official app, untested, reports welcome |
| **Pro v3** | Yes | Yes | 2 slots | Timer 1 and Timer 2 (+ color) | 60 days (future) | **Tested on hardware (900SA V, firmware `3.0.0_c2` and `3.1.1_c2`): power, brightness, RGBW channels, and Timer 1 verified. Timer 2 and scheduled Boost untested** |
| Pro v4 | Yes | Yes | 2 slots | Timer 1 and Timer 2 (+ color) | 60 days (future) | Implemented from the official app, untested, reports welcome |
| Pro B+ | Yes | Yes | No | Timer 1 and Timer 2 (+ color) | 60 days (future) | Implemented from the official app, untested, reports welcome |

This integration uses domain `twinstar_light`, so it can be installed alongside older integrations that use domain `twinstar`.

## How Bluetooth Connections Work (The One-Connection Rule)

Twinstar LightControl dimmers accept **only one Bluetooth connection at a time**. While any phone, computer, or proxy is connected, the dimmer stops advertising and becomes invisible to every other client until that connection closes.

To coexist with the official Twinstar mobile app, this integration never holds a permanent connection:

- **Connect on demand**: Home Assistant opens a connection only when sending a command or running a scheduled poll, then disconnects cleanly.
- **Short idle window after commands**: After you toggle power, drag a brightness slider, or adjust RGBW channels, Home Assistant keeps the link open for the configured idle window (default 8 seconds, configurable from 2 to 60 seconds) so rapid adjustments do not reconnect on every step, then disconnects automatically.
- **Immediate disconnect after polls**: Scheduled polls connect, run read-only queries, verify the device clock, and disconnect right away.
- **What "light is busy" means**: If the dimmer is not advertising when Home Assistant tries to connect, the official Twinstar app is likely connected to it. Actions immediately report `"The light is busy. The Twinstar app may be connected."` instead of hanging. Close the mobile app and retry. Background polls skip quietly and retry on the next poll interval without flooding your logs.
- **No false unavailability**: Entities stay available while Home Assistant itself holds the connection. They only become unavailable if Home Assistant is not connected and the Bluetooth stack stops receiving advertisements past its unavailability timeout.
- **ESPHome Bluetooth proxy support**: Connections go through Home Assistant's Bluetooth stack (`bleak-retry-connector`), so local adapters and ESPHome Bluetooth proxies work out of the box. A full poll takes roughly 5.6 seconds directly from a local adapter and may take slightly longer through a proxy.

## Entities

Entities are created strictly according to your controller's capabilities. Entities for features a model lacks are never created.

| Platform | Entity | Models | Notes |
|---|---|---|---|
| `light` | Main light | All | Standard models expose brightness. Pro models expose RGBW (white controls the plant-grow channel). State is always confirmed by readback. |
| `number` | Red, Green, Blue, Plant channel (0 to 100%) | Pro models | Exact percentage control for each channel, synced with the light entity. |
| `switch` | Timer 1, Timer 2 | Per capability table | Turning it on sends the schedule shown by the time and ramp entities. Turning it off clears the timer on the light and keeps the schedule in Home Assistant. Updating Timer 1 automatically checks and restores Timer 2 if the firmware clears it. |
| `time` | Timer 1 on/off, Timer 2 on/off | Per capability table | Start and end times for each timer. While the timer is off, edits are saved in Home Assistant and nothing is sent to the light. While it is on, each edit is written right away. A new device starts at 09:00 to 17:00. |
| `number` | Timer 1 and Timer 2 sunrise/sunset (0 to 60 min) | Per capability table | Ramp durations in minutes. Same rule as the times. A new device starts at 30 minutes each. |
| `switch`, `time`, `number` | Boost 1 and Boost 2 switch, start time, and duration | Pro v1 (1 slot), Pro v2 to v4 (2 slots) | Scheduled Boost enable/disable switch, start time, and duration in minutes. Same draft rule as timers: edits while off are saved in Home Assistant and nothing is sent until the Boost switch turns on. A new device starts at 12:00 for 30 minutes. |
| `sensor` | Firmware version (diagnostic) | All | Reported by the controller's `version` query. |
| `sensor` | Lighting time remaining, Boost time remaining | Models answering `livestatus` | Remaining minutes from `LREM` and `BREM`. |
| `sensor` | Signal strength (diagnostic, disabled by default) | All | RSSI from passive Bluetooth advertisements. |
| `button` | Sync clock (diagnostic) | All | Writes Home Assistant's local time to the controller. Polls also sync the clock automatically if drift exceeds 60 seconds. |

## Services

The integration registers three actions under the `twinstar_light` domain:

- **`twinstar_light.set_timer`**: Set Timer 1 or Timer 2 in one call with on time, off time, sunrise minutes, sunset minutes, and an optional RGBW color mix for Timer 2.
- **`twinstar_light.set_boost_schedule`**: Configure or disable scheduled Boost slot 1 or slot 2 (start time and duration in minutes).
- **`twinstar_light.send_raw_command`**: Administrator-only diagnostic action that sends a single ASCII command and returns the raw reply. Commands starting with `OTA:` or `PCut`, as well as factory reset commands (`TOffAll`, `SCH:RESET`), are blocked for safety.

## Out of Scope for v1

The following app features are intentionally not included in v1:

- Over-the-air firmware updates (`0xfeed` / `OTA:*`)
- Multi-light group control
- Multi-day Plant Start ramp schedules (`SCH:*`)
- Spectrum presets
- Usage statistics screens (`WAVG`, `MAVG`, `MUSE`, `DAYS`)
- Bluetooth device renaming (`USER:`)

## Troubleshooting

- **"The light is busy" or setup cannot connect**: Force-close the official Twinstar LightControl app on every phone or tablet nearby, wait 5 seconds, and retry. Remember that the dimmer stops advertising whenever another client is connected.
- **Light is not discovered**: Verify the light is powered on, within Bluetooth range of Home Assistant or an active ESPHome Bluetooth proxy, and not connected to a phone. Twinstar controllers do not advertise service UUIDs or manufacturer data, so discovery relies on the advertised name matching `Twinstar*`, `TWINSTAR*`, or `LightControl*`.
- **Missing channels or wrong features**: Open the integration's **Configure** options and pick the correct **Model override**. Please also open a Model report issue so auto-detection can be improved.
- **A timer runs brighter or dimmer than expected**: A timer keeps the brightness the light had when the timer was written (verified on Pro v3, firmware `3.1.1_c2`). Changing brightness later does not change it. Set the brightness you want, then turn the timer switch off and on, or edit one of its times or ramps while it is on.
- **Timers run at the wrong time after a power outage**: Some models lose their internal clock when power is cut. Press the **Sync clock** button or wait for the next scheduled poll, which corrects any clock drift over 60 seconds.
- **Collecting logs for bug reports**: Add the following to `configuration.yaml`, restart or reload logger settings, reproduce the issue, and download diagnostics from the device page (MAC addresses are redacted automatically):

```yaml
logger:
  default: info
  logs:
    custom_components.twinstar_light: debug
    custom_components.twinstar_light.protocol: debug
```

## Help Verify Untested Models

If you own one of the eight untested controller families, you can help verify its protocol safely using the standalone CLI included in this repository.

```bash
uv run tools/twinstar_cli.py scan
uv run tools/twinstar_cli.py report <address>
```

The `report` command is strictly read-only. It never sends power, brightness, color, timer, or Boost write commands, and it automatically redacts your Bluetooth MAC address. Paste its Markdown output into a new **Model report** issue on GitHub.

For technical details on the BLE protocol, see [docs/PROTOCOL.md](docs/PROTOCOL.md). For running live hardware checks on a Pro v3 controller, see [docs/hardware-acceptance.md](docs/hardware-acceptance.md).

## Credits and License

- Thanks to [cardentey/ha-twinstar-light-pro](https://github.com/cardentey/ha-twinstar-light-pro) for first mapping the Twinstar 600S BLE protocol.
- Licensed under the [MIT License](LICENSE).
- Twinstar and LightControl are trademarks of their respective owners. This project is an independent, unofficial integration.
