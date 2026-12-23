# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "bleak>=3.0.0",
#     "bleak-retry-connector>=4.0.0",
# ]
# ///
"""Standalone BLE diagnostic and control CLI for Twinstar LightControl dimmers.

Run with uv from the repository root:

    uv run tools/twinstar_cli.py scan --timeout 10
    uv run tools/twinstar_cli.py dump <address>
    uv run tools/twinstar_cli.py status <address> [--model pro_v3]
    uv run tools/twinstar_cli.py repl <address> [--model pro_v3]
    uv run tools/twinstar_cli.py report <address> [--name "Twinstar Pro v3"]

Also runnable via `uv run python tools/twinstar_cli.py ...`.
Zero Home Assistant imports are used.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib.util
import logging
import re
import sys
import types
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol, TextIO

from bleak import BleakClient, BleakScanner
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData


def _ensure_protocol_importable() -> None:
    """Allow importing `custom_components.twinstar_light.protocol` without Home Assistant."""
    repo_root = Path(__file__).resolve().parent.parent
    repo_root_str = str(repo_root)
    if repo_root_str not in sys.path:
        sys.path.insert(0, repo_root_str)

    # When running as an isolated PEP 723 script (no homeassistant installed),
    # avoid executing custom_components/twinstar_light/__init__.py.
    if (
        "custom_components.twinstar_light" not in sys.modules
        and importlib.util.find_spec("homeassistant") is None
    ):
        for pkg_name, pkg_path in (
            ("custom_components", repo_root / "custom_components"),
            (
                "custom_components.twinstar_light",
                repo_root / "custom_components" / "twinstar_light",
            ),
        ):
            if pkg_name not in sys.modules and pkg_path.is_dir():
                pkg = types.ModuleType(pkg_name)
                pkg.__path__ = [str(pkg_path)]
                sys.modules[pkg_name] = pkg


_ensure_protocol_importable()

from custom_components.twinstar_light.protocol import (  # noqa: E402
    ALL_READ_ONLY_QUERIES,
    SERVICE_UUID,
    WRITE_CHAR_UUID,
    BleakClientLike,
    BoostSchedule,
    ConnectFn,
    ForbiddenCommandError,
    LightState,
    ModelCapabilities,
    NoReplyError,
    ProductType,
    TimerSchedule,
    TwinstarClient,
    TwinstarError,
    UnexpectedReplyError,
    UnsupportedCommandError,
    detect_product_type_from_name,
    get_capabilities,
    is_ota_characteristic,
    normalize_gatt_uuid,
    validate_safe_command,
)

DiscoverFn = Callable[[float], Awaitable[dict[str, tuple[BLEDevice, AdvertisementData]]]]
InputFn = Callable[[str], str]

_MAC_RE = re.compile(
    r"^([0-9A-Fa-f]{2})([:-])([0-9A-Fa-f]{2})\2([0-9A-Fa-f]{2})"
    r"\2[0-9A-Fa-f]{2}\2[0-9A-Fa-f]{2}\2[0-9A-Fa-f]{2}$"
)
_NAME_TOKENS: tuple[str, ...] = ("twinstar", "lightcontrol")


class _GattDescriptorInfo(Protocol):
    @property
    def uuid(self) -> str: ...

    @property
    def handle(self) -> int: ...


class _GattCharacteristicInfo(Protocol):
    @property
    def uuid(self) -> str: ...

    @property
    def handle(self) -> int: ...

    @property
    def properties(self) -> Iterable[str]: ...

    @property
    def descriptors(self) -> Iterable[_GattDescriptorInfo]: ...


class _GattServiceInfo(Protocol):
    @property
    def uuid(self) -> str: ...

    @property
    def description(self) -> str: ...

    @property
    def characteristics(self) -> Iterable[_GattCharacteristicInfo]: ...


@dataclass(frozen=True, slots=True)
class GattCharacteristicSnapshot:
    """Read-only metadata snapshot of a GATT characteristic."""

    uuid: str
    properties: tuple[str, ...]
    handle: int
    descriptors: tuple[tuple[str, int], ...]


@dataclass(frozen=True, slots=True)
class GattServiceSnapshot:
    """Read-only metadata snapshot of a GATT service."""

    uuid: str
    description: str
    characteristics: tuple[GattCharacteristicSnapshot, ...]


@dataclass(frozen=True, slots=True)
class GattLayoutSnapshot:
    """Read-only metadata snapshot of a device's GATT table and MTU."""

    mtu_size: int | None
    services: tuple[GattServiceSnapshot, ...]


def format_bytes(data: bytes) -> str:
    """Format raw bytes as hex plus printable ASCII."""
    text = "".join(chr(b) if 32 <= b < 127 else "." for b in data)
    return f"{data.hex(' ')}  |{text}|"


def redact_address(address: str) -> str:
    """Redact a Bluetooth MAC or CoreBluetooth UUID for public model reports.

    Preserves only the 3-byte OUI prefix for standard MAC addresses
    (for example `AA:BB:CC:XX:XX:XX`). Replaces UUIDs and other formats
    with `<REDACTED>`.
    """
    stripped = address.strip()
    match = _MAC_RE.match(stripped)
    if match is not None:
        o1, sep, o2, o3 = match.group(1), match.group(2), match.group(3), match.group(4)
        return f"{o1.upper()}{sep}{o2.upper()}{sep}{o3.upper()}{sep}XX{sep}XX{sep}XX"
    return "<REDACTED>"


def is_likely_twinstar(name: str, service_uuids: Sequence[str] = ()) -> bool:
    """Return True if an advertisement matches known Twinstar controller patterns."""
    lower = name.strip().lower()
    if any(token in lower for token in _NAME_TOKENS):
        return True
    for uuid in service_uuids:
        normalized = normalize_gatt_uuid(uuid)
        if normalized in (SERVICE_UUID, WRITE_CHAR_UUID):
            return True
    return False


def parse_model_arg(model: str) -> ProductType:
    """Parse a CLI `--model` string into a `ProductType`."""
    normalized = model.strip().lower().replace("-", "_").replace(" ", "_")
    if normalized in ("pro_b+", "b+", "b_plus"):
        return ProductType.PRO_B_PLUS
    try:
        return ProductType(normalized)
    except ValueError as err:
        valid = ", ".join(pt.value for pt in ProductType)
        raise ValueError(f"Unknown model {model!r}. Valid models: {valid}") from err


def _resolve_initial_capabilities(
    *,
    model: str | None = None,
    name: str | None = None,
) -> tuple[ModelCapabilities, bool]:
    """Return `(capabilities, auto_refine_model)` from CLI options."""
    if model is not None:
        return get_capabilities(parse_model_arg(model)), False
    if name:
        return get_capabilities(detect_product_type_from_name(name)), True
    return get_capabilities(ProductType.PRO_V3), True


def _snapshot_gatt_layout(client: BleakClientLike) -> GattLayoutSnapshot:
    """Capture read-only GATT service/characteristic metadata without any reads or writes."""
    raw_mtu = getattr(client, "mtu_size", None)
    mtu_size = raw_mtu if isinstance(raw_mtu, int) else None
    services_out: list[GattServiceSnapshot] = []
    for service in client.services:
        svc_desc = str(getattr(service, "description", ""))
        chars_out: list[GattCharacteristicSnapshot] = []
        for char in service.characteristics:
            raw_props = getattr(char, "properties", ())
            props = tuple(str(p) for p in raw_props)
            handle = int(getattr(char, "handle", 0))
            raw_descs = getattr(char, "descriptors", ())
            descs = tuple(
                (str(getattr(d, "uuid", "")), int(getattr(d, "handle", 0)))
                for d in raw_descs
            )
            chars_out.append(
                GattCharacteristicSnapshot(
                    uuid=str(char.uuid),
                    properties=props,
                    handle=handle,
                    descriptors=descs,
                )
            )
        services_out.append(
            GattServiceSnapshot(
                uuid=str(service.uuid),
                description=svc_desc,
                characteristics=tuple(chars_out),
            )
        )
    return GattLayoutSnapshot(mtu_size=mtu_size, services=tuple(services_out))


async def _default_discover(
    scan_seconds: float,
) -> dict[str, tuple[BLEDevice, AdvertisementData]]:
    """Run real Bleak BLE advertisement discovery."""
    return await BleakScanner.discover(timeout=scan_seconds, return_adv=True)


async def _default_connect(device: BLEDevice | str) -> BleakClientLike:
    """Open a direct BleakClient connection for standalone CLI use."""
    client = BleakClient(device, timeout=20.0)
    await client.connect()
    return client


def _format_timer(timer: TimerSchedule | None) -> str:
    if timer is None:
        return "n/a"
    if not timer.enabled or timer.on_time is None or timer.off_time is None:
        return "OFF"
    base = (
        f"ON ({timer.on_time.strftime('%H:%M')} to {timer.off_time.strftime('%H:%M')}, "
        f"sunrise {timer.sunrise_minutes}m, sunset {timer.sunset_minutes}m"
    )
    if timer.brightness is not None:
        base += f", brightness {timer.brightness}%"
    return f"{base})"


def _format_boost(boost: BoostSchedule | None) -> str:
    if boost is None:
        return "n/a"
    if not boost.enabled or boost.start_time is None:
        return "OFF"
    text = f"ON ({boost.start_time.strftime('%H:%M')}, {boost.duration_minutes}m)"
    if boost.active is not None:
        text += f" [active={'YES' if boost.active else 'NO'}]"
    return text


def format_state(state: LightState, caps: ModelCapabilities) -> str:
    """Format a parsed `LightState` into a clean human-readable multi-line summary."""
    lines: list[str] = [
        f"Model:          {caps.model_name} ({caps.product_type.value})",
        f"Firmware:       {state.firmware.display_version if state.firmware else 'unknown'}",
        f"Username:       {state.username if state.username is not None else 'NONE'}",
        f"Power:          {'ON' if state.power else 'OFF' if state.power is False else 'unknown'}",
        f"Brightness:     {f'{state.brightness}%' if state.brightness is not None else 'unknown'}",
    ]
    if state.channels is not None:
        c = state.channels
        lines.append(
            f"RGBW Channels:  R={c.red}% G={c.green}% B={c.blue}% W={c.white}%"
        )
    elif caps.has_rgbw:
        lines.append("RGBW Channels:  n/a")

    lines.append(f"Timer 1:        {_format_timer(state.timer1)}")
    if caps.has_timer2 or state.timer2 is not None:
        lines.append(f"Timer 2:        {_format_timer(state.timer2)}")
    if caps.has_timer2_color or state.timer2_color is not None:
        if state.timer2_color is None:
            t2c_text = "n/a (no reply)"
        elif not state.timer2_color.enabled or state.timer2_color.channels is None:
            t2c_text = "OFF"
        else:
            tc = state.timer2_color.channels
            t2c_text = f"ON (R={tc.red}% G={tc.green}% B={tc.blue}% W={tc.white}%)"
        lines.append(f"Timer 2 Color:  {t2c_text}")

    if caps.has_boost or state.boost1 is not None:
        lines.append(f"Boost 1:        {_format_boost(state.boost1)}")
    if caps.boost_slots >= 2 or state.boost2 is not None:
        lines.append(f"Boost 2:        {_format_boost(state.boost2)}")
    if state.boost_manual_active is not None:
        lines.append(f"Manual Boost:   {'ACTIVE' if state.boost_manual_active else 'INACTIVE'}")

    if state.schedule_enabled is None:
        sch_text = "n/a"
    else:
        sch_text = "ON" if state.schedule_enabled else "OFF"
        if state.schedule_day is not None and state.schedule_day.enabled:
            sch_text += f" (day {state.schedule_day.day}/{state.schedule_day.total_days})"
        if state.schedule_list is not None and state.schedule_list.enabled:
            sch_text += f" ({state.schedule_list.count} entries)"
    lines.append(f"Schedule:       {sch_text}")

    if state.live_status is not None:
        live = state.live_status
        lrem = live.lighting_remaining_minutes
        brem = live.boost_remaining_minutes
        lines.append(
            f"Live Status:    LREM={lrem if lrem is not None else '?'}m, "
            f"BREM={brem if brem is not None else '?'}m ({live.raw})"
        )
    else:
        lines.append("Live Status:    n/a")

    clock_text = state.clock.strftime("%Y-%m-%d %H:%M:%S") if state.clock is not None else "n/a"
    lines.append(f"Clock:          {clock_text}")
    return "\n".join(lines)


def format_report_markdown(
    *,
    address: str,
    advertised_name: str | None,
    caps: ModelCapabilities,
    layout: GattLayoutSnapshot | None,
    queries: dict[str, str | None],
    clock: datetime | None,
) -> str:
    """Build a paste-ready Markdown block for the GitHub Model Report issue template."""
    redacted = redact_address(address)
    firmware_raw = queries.get("version") or "<no reply>"
    mtu_text = str(layout.mtu_size) if layout and layout.mtu_size is not None else "unknown"
    name_display = f"`{advertised_name}`" if advertised_name else "`<not provided>`"

    lines: list[str] = [
        "### Twinstar LightControl Model Report",
        "",
        f"- **Advertised name**: {name_display}",
        f"- **Address (redacted)**: `{redacted}`",
        f"- **Detected model**: `{caps.product_type.value}` (`{caps.model_name}`)",
        f"- **Firmware**: `{firmware_raw}`",
        f"- **MTU**: `{mtu_text}`",
        "",
        "#### GATT Layout",
        "",
    ]

    if layout is not None and layout.services:
        for svc in layout.services:
            desc_suffix = f" ({svc.description})" if svc.description else ""
            lines.append(f"- Service `{svc.uuid}`{desc_suffix}")
            for char in svc.characteristics:
                props = ",".join(char.properties)
                ota_note = " (OTA, untouched)" if is_ota_characteristic(char.uuid) else ""
                desc_note = ""
                if char.descriptors:
                    desc_uuids = ", ".join(f"`{u}`" for u, _ in char.descriptors)
                    desc_note = f" (descriptors: {desc_uuids})"
                lines.append(
                    f"  - Char `{char.uuid}` `[{props}]` handle `{char.handle}`"
                    f"{desc_note}{ota_note}"
                )
    else:
        lines.append("- `<unavailable>`")

    lines.extend(
        [
            "",
            "#### Read-Only Query Replies",
            "",
            "| Query | Raw Reply |",
            "| --- | --- |",
        ]
    )

    for query in ALL_READ_ONLY_QUERIES:
        raw_reply = queries.get(query)
        cell = f"`{raw_reply}`" if raw_reply is not None else "`<no reply>`"
        lines.append(f"| `{query}` | {cell} |")

    clock_cell = (
        f"`{clock.strftime('%Y-%m-%d %H:%M:%S')}`"
        if clock is not None
        else "`<not readable>`"
    )
    lines.append(f"| `clock (0xfef5)` | {clock_cell} |")
    return "\n".join(lines)


async def cmd_scan(
    *,
    scan_seconds: float = 10.0,
    discover_fn: DiscoverFn | None = None,
    output_stream: TextIO | None = None,
) -> int:
    """Scan BLE advertisements and highlight likely Twinstar controllers."""
    out = output_stream if output_stream is not None else sys.stdout
    discover = discover_fn if discover_fn is not None else _default_discover

    print(
        f"Scanning for {scan_seconds:.1f}s. Close the official Twinstar app on every phone first.\n",
        file=out,
    )
    found = await discover(scan_seconds)
    if not found:
        print("No BLE devices discovered.", file=out)
        return 0

    rows = sorted(found.values(), key=lambda pair: pair[1].rssi, reverse=True)
    likely_count = 0
    for device, adv in rows:
        name = adv.local_name or device.name or ""
        likely = is_likely_twinstar(name, adv.service_uuids)
        flag = "  <== LIKELY TWINSTAR" if likely else ""
        print(f"{adv.rssi:>4} dBm  {device.address}  {name!r}{flag}", file=out)
        if likely:
            likely_count += 1
            product_type = detect_product_type_from_name(name)
            caps = get_capabilities(product_type)
            mfr_hex = {k: v.hex() for k, v in adv.manufacturer_data.items()}
            print(
                f"          model guess: {product_type.value} ({caps.model_name})",
                file=out,
            )
            print(f"          services:    {list(adv.service_uuids)}", file=out)
            print(f"          mfr data:    {mfr_hex}", file=out)

    print(
        f"\nFound {len(rows)} device(s), {likely_count} likely Twinstar controller(s)."
        "\nOn macOS the address is a CoreBluetooth UUID, not a MAC. Use it as shown.",
        file=out,
    )
    return 0


async def cmd_dump(
    address: str,
    *,
    connect_fn: ConnectFn | None = None,
    output_stream: TextIO | None = None,
) -> int:
    """Connect, print MTU and full read-only GATT tree, then disconnect cleanly."""
    out = output_stream if output_stream is not None else sys.stdout
    connector = connect_fn if connect_fn is not None else _default_connect

    client = await connector(address)
    try:
        mtu = getattr(client, "mtu_size", None)
        mtu_label = str(mtu) if isinstance(mtu, int) else "unknown"
        print(f"Connected to {address}. MTU: {mtu_label}\n", file=out)

        for service in client.services:
            desc = str(getattr(service, "description", ""))
            header = f"SERVICE {service.uuid}"
            if desc:
                header += f"  {desc}"
            print(header, file=out)

            for char in service.characteristics:
                raw_props = getattr(char, "properties", ())
                props = [str(p) for p in raw_props]
                handle = getattr(char, "handle", "?")
                ota = is_ota_characteristic(char.uuid)
                ota_tag = "  (OTA, never touch)" if ota else ""
                print(
                    f"  CHAR {char.uuid}  [{','.join(props)}]  handle {handle}{ota_tag}",
                    file=out,
                )
                if "read" in props and not ota:
                    try:
                        value = bytes(await client.read_gatt_char(char.uuid))
                        print(f"       value: {format_bytes(value)}", file=out)
                    except Exception as err:
                        print(f"       read failed: {err}", file=out)

                for descriptor in getattr(char, "descriptors", ()):
                    d_uuid = getattr(descriptor, "uuid", "?")
                    d_handle = getattr(descriptor, "handle", "?")
                    print(f"    DESC {d_uuid}  handle {d_handle}", file=out)
            print("", file=out)
    finally:
        with contextlib.suppress(Exception):
            if client.is_connected:
                await client.disconnect()

    return 0


async def cmd_status(
    address: str,
    *,
    model: str | None = None,
    name: str | None = None,
    connect_fn: ConnectFn | None = None,
    output_stream: TextIO | None = None,
    query_wait_seconds: float = 0.15,
    retry_wait_seconds: float = 0.10,
) -> int:
    """Run the read-only query set via TwinstarClient and print parsed state."""
    out = output_stream if output_stream is not None else sys.stdout
    caps, auto_refine = _resolve_initial_capabilities(model=model, name=name)
    connector = connect_fn if connect_fn is not None else _default_connect

    client = TwinstarClient(
        lambda: address,
        capabilities=caps,
        name=name or address,
        connect_fn=connector,
        auto_refine_model=auto_refine,
        query_wait_seconds=query_wait_seconds,
        retry_wait_seconds=retry_wait_seconds,
    )
    state = await client.poll_state(
        include_metadata=True,
        include_schedule_details=True,
    )
    print(format_state(state, client.capabilities), file=out)
    return 0


def _repl_help_text() -> str:
    return (
        "Built-in commands:\n"
        "  :read         read 0xfef4 without writing\n"
        "  :clock        read controller clock from 0xfef5\n"
        "  :clock sync   write current local time to the controller clock\n"
        "  :status       run read-only queries and print parsed state\n"
        "  :help         show this help text\n"
        "  :quit         disconnect and exit\n"
        "Safety: OTA:*, PCut*, TOffAll, and SCH:RESET are refused locally."
    )


async def cmd_repl(
    address: str,
    *,
    model: str | None = None,
    name: str | None = None,
    connect_fn: ConnectFn | None = None,
    input_fn: InputFn | None = None,
    output_stream: TextIO | None = None,
    query_wait_seconds: float = 0.15,
    retry_wait_seconds: float = 0.10,
    now_fn: Callable[[], datetime] | None = None,
) -> int:
    """Run an interactive guarded command shell over TwinstarClient."""
    out = output_stream if output_stream is not None else sys.stdout
    caps, auto_refine = _resolve_initial_capabilities(model=model, name=name)
    connector = connect_fn if connect_fn is not None else _default_connect

    client = TwinstarClient(
        lambda: address,
        capabilities=caps,
        name=name or address,
        connect_fn=connector,
        auto_refine_model=auto_refine,
        idle_disconnect_seconds=300.0,
        query_wait_seconds=query_wait_seconds,
        retry_wait_seconds=retry_wait_seconds,
    )

    print(
        f"Twinstar REPL for {address} (initial model: {caps.model_name}).",
        file=out,
    )
    print(_repl_help_text(), file=out)

    try:
        while True:
            try:
                if input_fn is not None:
                    raw_line = input_fn("twinstar> ")
                else:
                    raw_line = await asyncio.to_thread(input, "twinstar> ")
            except (EOFError, KeyboardInterrupt):
                break

            line = raw_line.strip()
            if not line:
                continue
            if line in (":quit", ":exit"):
                break
            if line == ":help":
                print(_repl_help_text(), file=out)
                continue
            if line == ":read":
                try:
                    reply = await client.read_reply_characteristic()
                    print(f"READ: {reply}", file=out)
                except TwinstarError as err:
                    print(f"ERROR: {err}", file=out)
                continue
            if line == ":clock":
                try:
                    clock_val = await client.read_clock()
                    print(f"CLOCK: {clock_val.strftime('%Y-%m-%d %H:%M:%S')}", file=out)
                except (UnsupportedCommandError, TwinstarError) as err:
                    print(f"ERROR: {err}", file=out)
                continue
            if line == ":clock sync":
                try:
                    target = now_fn() if now_fn is not None else None
                    synced = await client.sync_clock(now=target)
                    if synced is not None:
                        print(
                            f"CLOCK SYNCED: {synced.strftime('%Y-%m-%d %H:%M:%S')}",
                            file=out,
                        )
                    else:
                        print("CLOCK SYNCED (no readback on this model).", file=out)
                except TwinstarError as err:
                    print(f"ERROR: {err}", file=out)
                continue
            if line == ":status":
                try:
                    state = await client.poll_state(
                        include_metadata=True,
                        include_schedule_details=True,
                    )
                    print(format_state(state, client.capabilities), file=out)
                except TwinstarError as err:
                    print(f"ERROR: {err}", file=out)
                continue

            # Guard locally before touching Bluetooth.
            try:
                validate_safe_command(line)
            except ForbiddenCommandError as err:
                print(f"REFUSED: {err}", file=out)
                continue
            except ValueError as err:
                print(f"INVALID: {err}", file=out)
                continue

            try:
                reply = await client.send_raw_command(line)
                print(f"REPLY: {reply}", file=out)
            except NoReplyError:
                print("REPLY: <no reply>", file=out)
            except UnexpectedReplyError as err:
                print(f"UNEXPECTED REPLY: {err}", file=out)
            except TwinstarError as err:
                print(f"ERROR: {err}", file=out)
    finally:
        await client.disconnect()
        print("Disconnected.", file=out)

    return 0


async def cmd_report(
    address: str,
    *,
    name: str | None = None,
    connect_fn: ConnectFn | None = None,
    output_stream: TextIO | None = None,
    query_wait_seconds: float = 0.15,
    retry_wait_seconds: float = 0.10,
) -> int:
    """Run strictly read-only GATT inspection + queries and print a redacted Markdown report."""
    out = output_stream if output_stream is not None else sys.stdout
    caps, auto_refine = _resolve_initial_capabilities(name=name)
    base_connector = connect_fn if connect_fn is not None else _default_connect
    captured_layout: list[GattLayoutSnapshot] = []

    async def _capturing_connect(device: BLEDevice | str) -> BleakClientLike:
        ble_client = await base_connector(device)
        captured_layout.append(_snapshot_gatt_layout(ble_client))
        return ble_client

    client = TwinstarClient(
        lambda: address,
        capabilities=caps,
        name=name or address,
        connect_fn=_capturing_connect,
        auto_refine_model=auto_refine,
        query_wait_seconds=query_wait_seconds,
        retry_wait_seconds=retry_wait_seconds,
    )
    queries, clock = await client.dump_report_queries()
    layout = captured_layout[-1] if captured_layout else None
    markdown = format_report_markdown(
        address=address,
        advertised_name=name,
        caps=client.capabilities,
        layout=layout,
        queries=queries,
        clock=clock,
    )
    print(markdown, file=out)
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="twinstar_cli.py",
        description="Twinstar LightControl BLE diagnostic and control CLI.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable debug logging for BLE protocol traffic.",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    scan_p = subparsers.add_parser(
        "scan",
        help="Scan BLE advertisements and flag likely Twinstar controllers.",
    )
    scan_p.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="Scan duration in seconds (default: 10).",
    )

    dump_p = subparsers.add_parser(
        "dump",
        help="Connect, inspect MTU and read-only GATT tree, and disconnect.",
    )
    dump_p.add_argument("address", help="Bluetooth MAC address or macOS CoreBluetooth UUID.")

    status_p = subparsers.add_parser(
        "status",
        help="Run read-only queries and print parsed controller state.",
    )
    status_p.add_argument("address", help="Bluetooth MAC address or macOS CoreBluetooth UUID.")
    status_p.add_argument(
        "--model",
        default=None,
        help="Override detected model (for example: pro_v3, standard_v1, pro_b_plus).",
    )
    status_p.add_argument(
        "--name",
        default=None,
        help="Optional advertised Bluetooth name for initial model detection.",
    )

    repl_p = subparsers.add_parser(
        "repl",
        help="Open an interactive guarded command shell over TwinstarClient.",
    )
    repl_p.add_argument("address", help="Bluetooth MAC address or macOS CoreBluetooth UUID.")
    repl_p.add_argument(
        "--model",
        default=None,
        help="Override detected model (for example: pro_v3, standard_v1, pro_b_plus).",
    )
    repl_p.add_argument(
        "--name",
        default=None,
        help="Optional advertised Bluetooth name for initial model detection.",
    )

    report_p = subparsers.add_parser(
        "report",
        help="Strictly read-only query dump formatted for a GitHub Model Report issue.",
    )
    report_p.add_argument("address", help="Bluetooth MAC address or macOS CoreBluetooth UUID.")
    report_p.add_argument(
        "--name",
        default=None,
        help="Optional advertised Bluetooth name to include in the report.",
    )

    return parser


async def run_cli(
    argv: Sequence[str] | None = None,
    *,
    discover_fn: DiscoverFn | None = None,
    connect_fn: ConnectFn | None = None,
    input_fn: InputFn | None = None,
    output_stream: TextIO | None = None,
    error_stream: TextIO | None = None,
    query_wait_seconds: float = 0.15,
    retry_wait_seconds: float = 0.10,
    now_fn: Callable[[], datetime] | None = None,
) -> int:
    """Parse CLI arguments and run the requested subcommand."""
    err_out = error_stream if error_stream is not None else sys.stderr
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.verbose:
        logging.basicConfig(
            level=logging.DEBUG,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )

    try:
        if args.command == "scan":
            return await cmd_scan(
                scan_seconds=args.timeout,
                discover_fn=discover_fn,
                output_stream=output_stream,
            )
        if args.command == "dump":
            return await cmd_dump(
                args.address,
                connect_fn=connect_fn,
                output_stream=output_stream,
            )
        if args.command == "status":
            return await cmd_status(
                args.address,
                model=args.model,
                name=args.name,
                connect_fn=connect_fn,
                output_stream=output_stream,
                query_wait_seconds=query_wait_seconds,
                retry_wait_seconds=retry_wait_seconds,
            )
        if args.command == "repl":
            return await cmd_repl(
                args.address,
                model=args.model,
                name=args.name,
                connect_fn=connect_fn,
                input_fn=input_fn,
                output_stream=output_stream,
                query_wait_seconds=query_wait_seconds,
                retry_wait_seconds=retry_wait_seconds,
                now_fn=now_fn,
            )
        if args.command == "report":
            return await cmd_report(
                args.address,
                name=args.name,
                connect_fn=connect_fn,
                output_stream=output_stream,
                query_wait_seconds=query_wait_seconds,
                retry_wait_seconds=retry_wait_seconds,
            )
    except (TwinstarError, ValueError) as err:
        print(f"Error: {err}", file=err_out)
        return 1

    return 2


def main(argv: Sequence[str] | None = None) -> int:
    """Synchronous CLI entrypoint."""
    return asyncio.run(run_cli(argv))


if __name__ == "__main__":
    raise SystemExit(main())
