# Hardware Acceptance Checklist (900SA V / Pro v3)

Run this checklist against a real Twinstar 900SA V (`Twinstar Pro v3`, firmware `3.0.0_c2`) using `uv run tools/twinstar_cli.py`. Total runtime is under 15 minutes.

## Before You Start

1. Force-close the official Twinstar LightControl app on every phone and tablet nearby. The dimmer accepts only one Bluetooth connection at a time.
2. Note your current light brightness, color levels, and any active timers so you can restore them at the end.
3. Run commands from the repository root (`ha-twinstar-light`). Replace `<address>` with the Bluetooth address printed in Step 1.

---

## Part 1: Strictly Read-Only Verification (~3 Minutes)

None of the commands in Part 1 write settings to the light. Complete all four steps before moving to Part 2.

### Step 1: Discover the light (`scan`)

```bash
uv run tools/twinstar_cli.py scan --timeout 10
```

- [ ] Controller appears with advertised name `Twinstar Pro v3`.
- [ ] CLI detects model `pro_v3` (`LightControl Pro v3`).
- [ ] Advertised service UUIDs and manufacturer data are empty (matches baseline).
- [ ] Record the device `<address>` for the remaining steps.

### Step 2: Inspect GATT layout (`dump`)

```bash
uv run tools/twinstar_cli.py dump <address>
```

- [ ] MTU prints as `512`.
- [ ] Service `00000180-0000-1000-8000-00805f9b34fb` is present with `0xdead` (write), `0xfef4` (read), `0xfef5` (read, write, notify), and `0xfeed` (write).
- [ ] `0xfef5` value matches current local wall-clock time (`yyyyMMddHHmmss`).
- [ ] Connection closes cleanly afterward (confirm the light is visible to `scan` again within a few seconds).

### Step 3: Read parsed state (`status`)

```bash
uv run tools/twinstar_cli.py status <address>
```

- [ ] Firmware shows `3.0.0_c2`, model shows `LightControl Pro v3`.
- [ ] Power, brightness (`brightlevel` bare number), RGBW channels, timers, Boost slots, schedule, `livestatus`, and clock match the physical light.
- [ ] No stale-reply errors occur across the query sequence.

### Step 4: Generate a redacted model report (`report`)

```bash
uv run tools/twinstar_cli.py report <address>
```

- [ ] Output is a clean paste-ready Markdown block.
- [ ] Full Bluetooth MAC/address is redacted.
- [ ] All 14 read-only queries appear, and `timer2color` is marked `<no reply>` when Timer 2 is unset.
- [ ] Light physical state did not change.

---

## Part 2: Write and Mutation Acceptance Tests (~10 Minutes)

> **CAUTION**: The steps below modify live light state (power, brightness, color channels, timers, and Boost). Step 12 restores the light to its baseline.

Open one interactive REPL session for Steps 5 through 12:

```bash
uv run tools/twinstar_cli.py repl <address>
```

### Step 5: Safety guards (local check, nothing sent over BLE)

In the REPL, enter:

```text
OTA:START:1
PCutOff
TOffAll
SCH:RESET
```

- [ ] All four commands are rejected locally with a safety error before touching Bluetooth.

### Step 6: Uppercase power commands (`ON` / `OFF`)

In the REPL, enter:

```text
ON
powerstatus
OFF
powerstatus
```

- [ ] Light physically turns on after `ON` and `powerstatus` returns `ON`.
- [ ] Light physically turns off after `OFF` and `powerstatus` returns `OFF`.
- **If hardware disagrees (needs lowercase `on`/`off`)**: Set `uppercase_power=False` for `ProductType.PRO_V3` in `custom_components/twinstar_light/protocol/models.py` (`MODEL_CAPABILITIES`).

### Step 7: Brightness (`A50`) and low-brightness turn-on quirk (`A3`, `ON`, `A2`)

In the REPL, enter:

```text
ON
A50
brightlevel
OFF
A3
ON
A2
brightlevel
powerstatus
```

- [ ] `A50` dims the light to 50% and `brightlevel` returns `50` (bare number).
- [ ] Low-brightness sequence (`A3`, `ON`, `A2`) turns the light on cleanly at level 2 (`brightlevel` -> `2`, `powerstatus` -> `ON`).
- [ ] Optional check: Turn `OFF`, send `A2` then `ON`, and observe whether direct low-brightness turn-on behaves cleanly or fails/flickers.
- **If hardware does not need the quirk**: Set `low_brightness_turn_on_quirk=False` for `ProductType.PRO_V3` in `custom_components/twinstar_light/protocol/models.py`.

### Step 8: RGBW channel independence from master brightness `A`

In the REPL, enter:

```text
ON
A100
R80
G60
B40
W20
colorvalues
A50
brightlevel
colorvalues
```

- [ ] First `colorvalues` returns `CL:80,60,40,20`.
- [ ] After `A50`, `brightlevel` returns `50`.
- [ ] Record the second `colorvalues` reply:
  - Expected (independent): `CL:80,60,40,20`
  - If scaled by `A`: `CL:40,30,20,10` (or similar)
- **If channels scale with `A` instead of staying independent**: Set `channels_independent_of_master=False` for `ProductType.PRO_V3` in `custom_components/twinstar_light/protocol/models.py`, and update the single RGBW mapping helpers (`ha_rgbw_to_channels` and `channels_to_ha_rgbw`) in `custom_components/twinstar_light/protocol/state.py`.

### Step 9: Combined single-write level command (`A.._R.._G.._B.._W..`)

In the REPL, enter:

```text
A75_R90_G80_B70_W60
brightlevel
colorvalues
```

- [ ] `brightlevel` returns `75`.
- [ ] `colorvalues` returns `CL:90,80,70,60`.
- **If hardware ignores the combined form**: Set `combined_level_write=False` for `ProductType.PRO_V3` in `custom_components/twinstar_light/protocol/models.py` so writes automatically send separate `A`, `R`, `G`, `B`, and `W` commands.

### Step 10: Timer 2, `timer2color` once Timer 2 is set, and Timer 1 wiping Timer 2

In the REPL, enter:

```text
TOn2:1400_1800_15_15
timer2state
timer2color
T2C:ON:080:070:060:050
timer2color
TOn:0800_1300_15_15
timerstate
timer2state
timer2color
TOff
TOff2
timerstate
timer2state
```

- [ ] `timer2state` reflects `1400` to `1800` with 15-minute ramps.
- [ ] Record whether `timer2color` answers once Timer 2 is set, both before and after `T2C:ON:080:070:060:050`.
- [ ] Record whether writing Timer 1 (`TOn:...`) cleared Timer 2 (`timer2state` returned `T2:NONE`).
- [ ] After `TOff` and `TOff2`, `timerstate` returns `T1:NONE` and `timer2state` returns `T2:NONE`.
- **If `timer2color` never answers even with Timer 2 set**: Set `has_timer2_color=False` for `ProductType.PRO_V3` in `custom_components/twinstar_light/protocol/models.py`. (The client also caches unanswered queries automatically until firmware changes.)
- **If writing Timer 1 does NOT clear Timer 2**: Set `timer1_clears_timer2=False` for `ProductType.PRO_V3` in `custom_components/twinstar_light/protocol/models.py`.

### Step 11: Manual Boost (`BoostOn` / `BoostOff`) and auto-timeout check

In the REPL, enter:

```text
ON
BoostOn
livestatus
booststate
```

- [ ] Light visibly enters Boost mode.
- [ ] Check `BREM` in `livestatus`. Wait 2 minutes and run `livestatus` again to see whether `BREM` counts down and whether Boost ends automatically.
- [ ] Send `BoostOff`, then `livestatus`, and confirm Boost exits cleanly.
- **If manual Boost expires on its own**: Set `manual_boost_auto_expires=True` for `ProductType.PRO_V3` in `custom_components/twinstar_light/protocol/models.py`.
- **If manual Boost is rejected**: Set `supports_manual_boost=False` for the affected model in `custom_components/twinstar_light/protocol/models.py`.

### Step 12: Clock sync (`0xfef5`) and restore baseline state

In the REPL, enter:

```text
:clock
A100_R100_G100_B100_W100
OFF
:status
:quit
```

- [ ] `:clock` reads local time accurately from `0xfef5` (and `:clock sync` if tested writes local time cleanly without errors).
- [ ] Restored brightness/channels/power (plus any timers you had before starting) match your starting baseline.
- [ ] `:quit` disconnects cleanly.

---

## Part 3: Proxy Timing and App Coexistence (Optional, When Testing in Home Assistant)

### Step 13: ESPHome Bluetooth proxy poll timing and coexistence

- [ ] Trigger a manual refresh through your ESPHome Bluetooth proxy with debug logging enabled for `custom_components.twinstar_light.protocol`. Measure total poll duration (expected under 10 seconds, compared to 5.6 seconds direct).
- [ ] Wait past the idle disconnect window (default 8 seconds), then open the official Twinstar app and confirm it connects normally.
- [ ] While the official app is connected, toggle the light in Home Assistant and confirm it raises `"The light is busy. The Twinstar app may be connected."` without hanging.
- [ ] Close the official app, wait 5 seconds, and confirm Home Assistant controls the light again.
- [ ] Optional live observation during an actual scheduled sunrise or sunset: capture `livestatus` once to see `PREV` and `RAMP` values in motion.

---

## Summary of Baked-In Assumptions and One-Place Toggles

Every open assumption from the build specification maps to a single place in the codebase:

| Assumption | Default in build | Where to change if hardware disagrees |
|---|---|---|
| `timer2color` when Timer 2 is set | Queried on dual-timer Pro models, auto-skipped on `NoReplyError` | `has_timer2_color` in `MODEL_CAPABILITIES` (`custom_components/twinstar_light/protocol/models.py`) |
| Uppercase `ON` / `OFF` on v3 | `True` | `uppercase_power` in `MODEL_CAPABILITIES` (`custom_components/twinstar_light/protocol/models.py`) |
| `brightlevel` reply shape | Bare number `100`, also accepts `brightlevel:100` | `parse_brightness` (`custom_components/twinstar_light/protocol/parser.py`) |
| Pro v3 low-brightness turn-on quirk | `True` (`A3`, `ON`, `A2` at brightness <= 2) | `low_brightness_turn_on_quirk` in `MODEL_CAPABILITIES` (`custom_components/twinstar_light/protocol/models.py`) |
| `R/G/B/W` independent of `A` | `True` | `channels_independent_of_master` in `MODEL_CAPABILITIES` (`custom_components/twinstar_light/protocol/models.py`) and `ha_rgbw_to_channels` / `channels_to_ha_rgbw` (`custom_components/twinstar_light/protocol/state.py`) |
| Combined `A.._R.._G.._B.._W..` write | `True` on v2+, `False` on v1 | `combined_level_write` in `MODEL_CAPABILITIES` (`custom_components/twinstar_light/protocol/models.py`) |
| Manual `BoostOn` auto-expires | `False` (relies on poll readback) | `manual_boost_auto_expires` in `MODEL_CAPABILITIES` (`custom_components/twinstar_light/protocol/models.py`) |
| Writing Timer 1 clears Timer 2 | `True` on dual-timer models (auto-restores Timer 2) | `timer1_clears_timer2` in `MODEL_CAPABILITIES` (`custom_components/twinstar_light/protocol/models.py`) |
| `0xfef5` notify subscription | Unused (does not subscribe) | `TwinstarClient` (`custom_components/twinstar_light/protocol/client.py`) |
| Proxy poll duration | Under 10 s target (`query_wait_seconds=0.15`) | `query_wait_seconds` in `TwinstarClient` (`custom_components/twinstar_light/protocol/client.py`) or poll interval option |
| v1 terminator and clock target | `command_terminator=b""`, `clock_via_characteristic=False` (`0xdead`) | `STANDARD_V1` / `PRO_V1` entries in `MODEL_CAPABILITIES` (`custom_components/twinstar_light/protocol/models.py`) |
| Long combined timer leading numbers | Unused, standard `TOn:` form sent instead | Not sent (`custom_components/twinstar_light/protocol/commands.py`) |
