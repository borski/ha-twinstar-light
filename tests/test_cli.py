"""Comprehensive unit tests for tools/twinstar_cli.py using FakeTwinstarDevice.

Zero real Bluetooth scans or connections are ever performed.
"""

from __future__ import annotations

import ast
import io
from datetime import datetime, time
from pathlib import Path

import pytest
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from bleak.exc import BleakError
from tools import twinstar_cli as cli

from custom_components.twinstar_light.protocol import (
    ALL_READ_ONLY_QUERIES,
    WRITE_CHAR_UUID,
    BoostSchedule,
    ColorChannels,
    FirmwareVersion,
    LightState,
    LiveStatus,
    ProductType,
    ScheduleDay,
    ScheduleList,
    Timer2Color,
    TimerSchedule,
    get_capabilities,
)
from tests.fake_twinstar import FakeTwinstarDevice, make_connector

FAST_WAIT = 0.0


def _make_adv(
    name: str | None,
    *,
    rssi: int = -60,
    service_uuids: list[str] | None = None,
    manufacturer_data: dict[int, bytes] | None = None,
) -> AdvertisementData:
    return AdvertisementData(
        local_name=name,
        manufacturer_data=manufacturer_data or {},
        service_data={},
        service_uuids=service_uuids or [],
        tx_power=None,
        rssi=rssi,
        platform_data=(),
    )


def _scripted_input(lines: list[str | BaseException]) -> cli.InputFn:
    items = iter(lines)

    def _next(_prompt: str) -> str:
        try:
            item = next(items)
        except StopIteration as err:
            raise EOFError from err
        if isinstance(item, BaseException):
            raise item
        return item

    return _next


class TestStandaloneConstraintsAndHelpers:
    """Verify zero Home Assistant imports and pure helper behavior."""

    def test_zero_home_assistant_imports(self) -> None:
        cli_path = Path(__file__).resolve().parent.parent / "tools" / "twinstar_cli.py"
        tree = ast.parse(cli_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("homeassistant")
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                assert not node.module.startswith("homeassistant")

    @pytest.mark.parametrize(
        ("address", "expected"),
        [
            ("AA:BB:CC:DD:EE:01", "AA:BB:CC:XX:XX:XX"),
            ("aa-bb-cc-11-22-33", "AA-BB-CC-XX-XX-XX"),
            ("12345678-1234-1234-1234-123456789ABC", "<REDACTED>"),
            ("some-opaque-id", "<REDACTED>"),
        ],
    )
    def test_redact_address(self, address: str, expected: str) -> None:
        redacted = cli.redact_address(address)
        assert redacted == expected
        assert address not in redacted

    @pytest.mark.parametrize(
        ("name", "services", "expected"),
        [
            ("Twinstar Pro v3", (), True),
            ("TWINSTAR Standard v2", (), True),
            ("LightControl Pro", (), True),
            ("Twinstar Light Pro", (), True),
            ("Unnamed", ("00000180-0000-1000-8000-00805f9b34fb",), True),
            ("Unnamed", ("0xdead",), True),
            ("Unnamed", ("00001800-0000-1000-8000-00805f9b34fb",), False),
            ("Living Room Speaker", (), False),
        ],
    )
    def test_is_likely_twinstar(
        self, name: str, services: tuple[str, ...], expected: bool
    ) -> None:
        assert cli.is_likely_twinstar(name, services) is expected

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("pro_v3", ProductType.PRO_V3),
            ("PRO-V2", ProductType.PRO_V2),
            ("standard_v1", ProductType.STANDARD_V1),
            ("pro_b_plus", ProductType.PRO_B_PLUS),
            ("b+", ProductType.PRO_B_PLUS),
            ("pro_b+", ProductType.PRO_B_PLUS),
        ],
    )
    def test_parse_model_arg_valid(self, raw: str, expected: ProductType) -> None:
        assert cli.parse_model_arg(raw) is expected

    def test_parse_model_arg_invalid(self) -> None:
        with pytest.raises(ValueError, match="Unknown model"):
            cli.parse_model_arg("unknown_v9")

    def test_format_bytes(self) -> None:
        formatted = cli.format_bytes(b"ON\x00\xff")
        assert formatted == "4f 4e 00 ff  |ON..|"

    def test_format_state_rich_and_minimal(self) -> None:
        rich_state = LightState(
            power=True,
            brightness=75,
            channels=ColorChannels(red=80, green=60, blue=40, white=20),
            timer1=TimerSchedule(
                enabled=True,
                on_time=time(8, 0),
                off_time=time(16, 0),
                sunrise_minutes=15,
                sunset_minutes=20,
                brightness=90,
            ),
            timer2=TimerSchedule(
                enabled=True,
                on_time=time(18, 0),
                off_time=time(21, 0),
                sunrise_minutes=10,
                sunset_minutes=10,
            ),
            timer2_color=Timer2Color(
                enabled=True,
                channels=ColorChannels(red=50, green=40, blue=30, white=20),
            ),
            boost1=BoostSchedule(
                enabled=True,
                start_time=time(12, 0),
                duration_minutes=60,
                active=True,
            ),
            boost2=BoostSchedule(enabled=False),
            boost_manual_active=True,
            schedule_enabled=True,
            schedule_day=ScheduleDay(enabled=True, day=5, total_days=60),
            schedule_list=ScheduleList(enabled=True, count=60, page=1, values=(50, 55)),
            live_status=LiveStatus(
                raw="LIVE:PWR=ON,LREM=120,BREM=30",
                lighting_remaining_minutes=120,
                boost_remaining_minutes=30,
            ),
            firmware=FirmwareVersion(
                raw="VER:3.0.0_c2",
                version="3.0.0",
                major=3,
                minor=0,
                patch=0,
                chip="c2",
            ),
            username="ReefTank",
            clock=datetime(2026, 12, 22, 14, 30, 0),
        )
        rendered = cli.format_state(rich_state, get_capabilities(ProductType.PRO_V3))
        assert "LightControl Pro v3 (pro_v3)" in rendered
        assert "3.0.0_c2" in rendered
        assert "ReefTank" in rendered
        assert "R=80% G=60% B=40% W=20%" in rendered
        assert "08:00 to 16:00" in rendered
        assert "brightness 90%" in rendered
        assert "ON (R=50% G=40% B=30% W=20%)" in rendered
        assert "ON (12:00, 60m) [active=YES]" in rendered
        assert "Manual Boost:   ACTIVE" in rendered
        assert "day 5/60" in rendered
        assert "60 entries" in rendered
        assert "LREM=120m, BREM=30m" in rendered
        assert "2026-12-22 14:30:00" in rendered

        minimal = cli.format_state(
            LightState(
                timer2_color=Timer2Color(enabled=False),
                boost1=BoostSchedule(
                    enabled=True,
                    start_time=time(13, 0),
                    duration_minutes=30,
                    active=None,
                ),
            ),
            get_capabilities(ProductType.PRO_V3),
        )
        assert "RGBW Channels:  n/a" in minimal
        assert "Timer 2 Color:  OFF" in minimal
        assert "Boost 1:        ON (13:00, 30m)" in minimal
        assert "Schedule:       n/a" in minimal
        assert "Live Status:    n/a" in minimal
        assert "Clock:          n/a" in minimal

    def test_format_report_markdown_without_layout(self) -> None:
        md = cli.format_report_markdown(
            address="12345678-1234-1234-1234-123456789ABC",
            advertised_name=None,
            caps=get_capabilities(ProductType.PRO_V3),
            layout=None,
            queries={"version": None},
            clock=None,
        )
        assert "`<REDACTED>`" in md
        assert "`<not provided>`" in md
        assert "`<unavailable>`" in md
        assert "`<not readable>`" in md
        assert "12345678-1234-1234-1234-123456789ABC" not in md


class TestScanCommand:
    """Tests for `twinstar_cli.py scan` using mocked discovery."""

    async def test_scan_flags_likely_twinstar_devices_sorted_by_rssi(self) -> None:
        seen_timeouts: list[float] = []
        fake_pro = FakeTwinstarDevice("pro_v3", address="AA:BB:CC:DD:EE:01")
        fake_bplus = FakeTwinstarDevice("pro_b_plus", address="11:22:33:44:55:66")

        async def _discover(
            scan_seconds: float,
        ) -> dict[str, tuple[BLEDevice, AdvertisementData]]:
            seen_timeouts.append(scan_seconds)
            return {
                "other": (
                    BLEDevice(address="AA:BB:CC:DD:EE:FF", name="Other Sensor", details={}),
                    _make_adv("Other Sensor", rssi=-50),
                ),
                "pro": (
                    fake_pro.make_ble_device(),
                    fake_pro.make_advertisement_data(rssi=-58),
                ),
                "bplus": (
                    fake_bplus.make_ble_device(),
                    _make_adv(
                        "Twinstar Pro B+",
                        rssi=-72,
                        service_uuids=["00000180-0000-1000-8000-00805f9b34fb"],
                        manufacturer_data={0x004C: b"\x01\x02"},
                    ),
                ),
            }

        out = io.StringIO()
        code = await cli.run_cli(
            ["scan", "--timeout", "5"],
            discover_fn=_discover,
            output_stream=out,
        )
        text = out.getvalue()
        assert code == 0
        assert seen_timeouts == [5.0]
        assert "LIKELY TWINSTAR" in text
        assert "pro_v3 (LightControl Pro v3)" in text
        assert "pro_b_plus (LightControl Pro B+)" in text
        assert "0102" in text
        assert "Found 3 device(s), 2 likely Twinstar controller(s)." in text
        # Sorted by RSSI descending: -50 before -58 before -72
        assert text.index("Other Sensor") < text.index("Twinstar Pro v3") < text.index("Twinstar Pro B+")

    async def test_scan_empty(self) -> None:
        async def _empty(
            _scan_seconds: float,
        ) -> dict[str, tuple[BLEDevice, AdvertisementData]]:
            return {}

        out = io.StringIO()
        code = await cli.run_cli(["scan"], discover_fn=_empty, output_stream=out)
        assert code == 0
        assert "No BLE devices discovered." in out.getvalue()


class TestDumpCommand:
    """Tests for `twinstar_cli.py dump`."""

    async def test_dump_prints_gatt_tree_never_writes_and_disconnects(self) -> None:
        fake = FakeTwinstarDevice("pro_v3", initial_reply=b"T2:NONE")
        out = io.StringIO()

        code = await cli.run_cli(
            ["dump", fake.address],
            connect_fn=make_connector(fake),
            output_stream=out,
        )
        text = out.getvalue()
        assert code == 0
        assert "MTU: 512" in text
        assert "SERVICE 00000180-0000-1000-8000-00805f9b34fb" in text
        assert "0000dead-0000-1000-8000-00805f9b34fb" in text
        assert "0000fef4-0000-1000-8000-00805f9b34fb" in text
        assert "|T2:NONE|" in text
        assert "0000fef5-0000-1000-8000-00805f9b34fb" in text
        assert "|20261222120000|" in text
        assert "DESC 00002902-0000-1000-8000-00805f9b34fb" in text
        assert "0000feed-0000-1000-8000-00805f9b34fb" in text
        assert "OTA, never touch" in text
        assert fake.command_log == []
        assert not fake.is_connected

    async def test_dump_handles_read_failure_and_still_disconnects(self) -> None:
        fake = FakeTwinstarDevice("pro_v3")
        fake.read_error = BleakError("GATT read timeout")
        out = io.StringIO()

        code = await cli.run_cli(
            ["dump", fake.address],
            connect_fn=make_connector(fake),
            output_stream=out,
        )
        assert code == 0
        assert "read failed: GATT read timeout" in out.getvalue()
        assert fake.command_log == []
        assert not fake.is_connected


class TestStatusCommand:
    """Tests for `twinstar_cli.py status`."""

    async def test_status_pro_v3_factory_state(self) -> None:
        fake = FakeTwinstarDevice("pro_v3")
        out = io.StringIO()

        code = await cli.run_cli(
            ["-v", "status", fake.address],
            connect_fn=make_connector(fake),
            output_stream=out,
            query_wait_seconds=FAST_WAIT,
            retry_wait_seconds=FAST_WAIT,
        )
        text = out.getvalue()
        assert code == 0
        assert "LightControl Pro v3 (pro_v3)" in text
        assert "Firmware:       3.0.0_c2" in text
        assert "Username:       NONE" in text
        assert "Power:          OFF" in text
        assert "Brightness:     100%" in text
        assert "RGBW Channels:  R=100% G=100% B=100% W=100%" in text
        assert "Timer 1:        OFF" in text
        assert "Timer 2:        OFF" in text
        assert "Timer 2 Color:  n/a (no reply)" in text
        assert "Boost 1:        OFF" in text
        assert "Boost 2:        OFF" in text
        assert "Schedule:       OFF" in text
        assert "LREM=0m, BREM=0m" in text
        assert "Clock:          2026-12-22 12:00:00" in text
        assert not fake.is_connected
        assert all(cmd in ALL_READ_ONLY_QUERIES for cmd in fake.written_commands)

    async def test_status_standard_v1_with_model_override(self) -> None:
        fake = FakeTwinstarDevice("standard_v1")
        out = io.StringIO()

        code = await cli.run_cli(
            ["status", fake.address, "--model", "standard_v1"],
            connect_fn=make_connector(fake),
            output_stream=out,
            query_wait_seconds=FAST_WAIT,
            retry_wait_seconds=FAST_WAIT,
        )
        text = out.getvalue()
        assert code == 0
        assert "LightControl Standard v1 (standard_v1)" in text
        assert "Firmware:       1.0.0_c2" in text
        assert "RGBW Channels" not in text
        assert "Clock:          n/a" in text
        assert not fake.is_connected

    async def test_status_pro_b_plus_with_name_detection(self) -> None:
        fake = FakeTwinstarDevice("pro_b_plus")
        out = io.StringIO()

        code = await cli.run_cli(
            ["status", fake.address, "--name", "Twinstar Pro B+"],
            connect_fn=make_connector(fake),
            output_stream=out,
            query_wait_seconds=FAST_WAIT,
            retry_wait_seconds=FAST_WAIT,
        )
        text = out.getvalue()
        assert code == 0
        assert "LightControl Pro B+ (pro_b_plus)" in text
        assert "3.0.0_BLINE_c2" in text
        assert not fake.is_connected

    async def test_status_busy_device_and_invalid_model_return_error(self) -> None:
        fake = FakeTwinstarDevice("pro_v3", occupied_by_other_client=True)
        err = io.StringIO()
        code = await cli.run_cli(
            ["status", fake.address],
            connect_fn=make_connector(fake),
            error_stream=err,
            query_wait_seconds=FAST_WAIT,
            retry_wait_seconds=FAST_WAIT,
        )
        assert code == 1
        assert "Error:" in err.getvalue()

        err2 = io.StringIO()
        code2 = await cli.run_cli(
            ["status", fake.address, "--model", "invalid_model"],
            connect_fn=make_connector(fake),
            error_stream=err2,
        )
        assert code2 == 1
        assert "Unknown model" in err2.getvalue()


class TestReplCommand:
    """Tests for `twinstar_cli.py repl` and its safety guards."""

    async def test_repl_refuses_forbidden_commands_without_touching_ble(self) -> None:
        fake = FakeTwinstarDevice("pro_v3")
        out = io.StringIO()
        script = _scripted_input(
            [
                "OTA:START:1024",
                "ota:abort",
                "PCutOff",
                "pcut1",
                "TOffAll",
                "toffall",
                "SCH:RESET",
                "sch:reset:1",
                "A100_OTA:START",
                "A1_PCutOff",
                "R5_TOffAll",
                "A100OTA:START",
                "XPCutOff",
                ":quit",
            ]
        )

        code = await cli.run_cli(
            ["repl", fake.address],
            connect_fn=make_connector(fake),
            input_fn=script,
            output_stream=out,
            query_wait_seconds=FAST_WAIT,
            retry_wait_seconds=FAST_WAIT,
        )
        text = out.getvalue()
        assert code == 0
        assert text.count("REFUSED:") == 13
        assert fake.connection_count == 0
        assert fake.command_log == []
        assert not fake.is_connected

    async def test_repl_builtins_queries_writes_and_disconnect(self) -> None:
        fake = FakeTwinstarDevice("pro_v3", initial_reply=b"T2:NONE")
        out = io.StringIO()
        target_time = datetime(2026, 12, 23, 9, 15, 30)
        script = _scripted_input(
            [
                "",
                ":help",
                ":read",
                ":clock",
                ":clock sync",
                ":clock",
                "ON",
                "powerstatus",
                "A50",
                "brightlevel",
                "timer2color",
                "bad\u2603cmd",
                ":status",
                ":exit",
            ]
        )

        code = await cli.run_cli(
            ["repl", fake.address, "--model", "pro_v3"],
            connect_fn=make_connector(fake),
            input_fn=script,
            output_stream=out,
            query_wait_seconds=FAST_WAIT,
            retry_wait_seconds=FAST_WAIT,
            now_fn=lambda: target_time,
        )
        text = out.getvalue()
        assert code == 0
        assert "READ: T2:NONE" in text
        assert "CLOCK: 2026-12-22 12:00:00" in text
        assert "CLOCK SYNCED: 2026-12-23 09:15:30" in text
        assert "CLOCK: 2026-12-23 09:15:30" in text
        assert "REPLY: ON" in text
        assert "REPLY: 50" in text
        assert "REPLY: <no reply>" in text
        assert "INVALID:" in text
        assert "Power:          ON" in text
        assert "Brightness:     50%" in text
        assert "Disconnected." in text
        assert fake.power is True
        assert fake.brightness == 50
        assert fake.clock == target_time
        assert not fake.is_connected

    async def test_repl_eof_and_keyboard_interrupt_disconnect_cleanly(self) -> None:
        fake = FakeTwinstarDevice("pro_v3")
        out_eof = io.StringIO()
        code_eof = await cli.run_cli(
            ["repl", fake.address],
            connect_fn=make_connector(fake),
            input_fn=_scripted_input(["powerstatus"]),
            output_stream=out_eof,
            query_wait_seconds=FAST_WAIT,
            retry_wait_seconds=FAST_WAIT,
        )
        assert code_eof == 0
        assert "REPLY: OFF" in out_eof.getvalue()
        assert "Disconnected." in out_eof.getvalue()
        assert not fake.is_connected

        out_int = io.StringIO()
        code_int = await cli.run_cli(
            ["repl", fake.address],
            connect_fn=make_connector(fake),
            input_fn=_scripted_input(["powerstatus", KeyboardInterrupt()]),
            output_stream=out_int,
            query_wait_seconds=FAST_WAIT,
            retry_wait_seconds=FAST_WAIT,
        )
        assert code_int == 0
        assert "Disconnected." in out_int.getvalue()
        assert not fake.is_connected

    async def test_repl_handles_v1_clock_and_errors_without_crashing(self) -> None:
        fake_v1 = FakeTwinstarDevice("standard_v1")
        out_v1 = io.StringIO()
        target_time = datetime(2026, 12, 23, 10, 0, 0)
        code_v1 = await cli.run_cli(
            ["repl", fake_v1.address, "--model", "standard_v1"],
            connect_fn=make_connector(fake_v1),
            input_fn=_scripted_input([":clock", ":clock sync", ":quit"]),
            output_stream=out_v1,
            query_wait_seconds=FAST_WAIT,
            retry_wait_seconds=FAST_WAIT,
            now_fn=lambda: target_time,
        )
        text_v1 = out_v1.getvalue()
        assert code_v1 == 0
        assert "ERROR:" in text_v1
        assert "CLOCK SYNCED (no readback on this model)." in text_v1
        assert fake_v1.clock == target_time
        assert not fake_v1.is_connected

        # Busy errors and unexpected replies stay inside the REPL loop cleanly.
        fake_err = FakeTwinstarDevice("pro_v3")
        fake_err.reply_overrides["powerstatus"] = b"GARBAGE"
        out_err = io.StringIO()
        code_err = await cli.run_cli(
            ["repl", fake_err.address],
            connect_fn=make_connector(fake_err),
            input_fn=_scripted_input(["powerstatus", ":quit"]),
            output_stream=out_err,
            query_wait_seconds=FAST_WAIT,
            retry_wait_seconds=FAST_WAIT,
        )
        assert code_err == 0
        assert "UNEXPECTED REPLY:" in out_err.getvalue()
        assert not fake_err.is_connected

        fake_busy = FakeTwinstarDevice("pro_v3", occupied_by_other_client=True)
        out_busy = io.StringIO()
        code_busy = await cli.run_cli(
            ["repl", fake_busy.address],
            connect_fn=make_connector(fake_busy),
            input_fn=_scripted_input(
                [":read", ":clock sync", ":status", "powerstatus", ":quit"]
            ),
            output_stream=out_busy,
            query_wait_seconds=FAST_WAIT,
            retry_wait_seconds=FAST_WAIT,
        )
        assert code_busy == 0
        assert out_busy.getvalue().count("ERROR:") == 4
        assert not fake_busy.is_connected


class TestReportCommand:
    """Tests for `twinstar_cli.py report` (strictly read-only + MAC redaction)."""

    async def test_report_pro_v3_strictly_read_only_and_redacted(self) -> None:
        raw_mac = "AA:BB:CC:DD:EE:01"
        fake = FakeTwinstarDevice("pro_v3", address=raw_mac)
        out = io.StringIO()

        code = await cli.run_cli(
            ["report", raw_mac, "--name", "Twinstar Pro v3"],
            connect_fn=make_connector(fake),
            output_stream=out,
            query_wait_seconds=FAST_WAIT,
            retry_wait_seconds=FAST_WAIT,
        )
        text = out.getvalue()
        assert code == 0

        # Redaction check: full MAC must never appear.
        assert raw_mac not in text
        assert "AA:BB:CC:XX:XX:XX" in text

        # Markdown structure and exact hardware replies.
        assert "### Twinstar LightControl Model Report" in text
        assert "**Advertised name**: `Twinstar Pro v3`" in text
        assert "**Detected model**: `pro_v3` (`LightControl Pro v3`)" in text
        assert "**Firmware**: `VER:3.0.0_c2`" in text
        assert "**MTU**: `512`" in text
        assert "Service `00000180-0000-1000-8000-00805f9b34fb`" in text
        assert "0000feed-0000-1000-8000-00805f9b34fb" in text
        assert "(OTA, untouched)" in text
        assert "| `version` | `VER:3.0.0_c2` |" in text
        assert "| `username` | `USER:NONE` |" in text
        assert "| `powerstatus` | `OFF` |" in text
        assert "| `brightlevel` | `100` |" in text
        assert "| `colorvalues` | `CL:100,100,100,100` |" in text
        assert "| `timerstate` | `T1:NONE` |" in text
        assert "| `timer2state` | `T2:NONE` |" in text
        assert "| `timer2color` | `<no reply>` |" in text
        assert "| `booststate` | `B1:NONE` |" in text
        assert "| `boost2state` | `B2:NONE` |" in text
        assert "| `schedulestate` | `SCH:OFF` |" in text
        assert "| `scheduleday` | `SCHDAY:NONE` |" in text
        assert "| `schedulelist` | `SCHLIST:NONE` |" in text
        assert "| `livestatus` | `LIVE:PWR=OFF,BRI=100," in text
        assert "| `clock (0xfef5)` | `2026-12-22 12:00:00` |" in text

        # STRICTLY READ-ONLY check: every GATT write must be a known read-only query on 0xdead.
        assert fake.connection_count == 1
        assert not fake.is_connected
        assert len(fake.command_log) > 0
        for rec in fake.command_log:
            assert rec.char_uuid == WRITE_CHAR_UUID
            assert rec.decoded in ALL_READ_ONLY_QUERIES

    async def test_report_macos_uuid_and_standard_v1(self) -> None:
        uuid_addr = "12345678-1234-1234-1234-123456789ABC"
        fake = FakeTwinstarDevice("standard_v1", address=uuid_addr)
        out = io.StringIO()

        code = await cli.run_cli(
            ["report", uuid_addr, "--name", "Twinstar Light"],
            connect_fn=make_connector(fake),
            output_stream=out,
            query_wait_seconds=FAST_WAIT,
            retry_wait_seconds=FAST_WAIT,
        )
        text = out.getvalue()
        assert code == 0
        assert uuid_addr not in text
        assert "`<REDACTED>`" in text
        assert "**Detected model**: `standard_v1` (`LightControl Standard v1`)" in text
        assert "| `colorvalues` | `<no reply>` |" in text
        assert "| `livestatus` | `<no reply>` |" in text
        assert "| `clock (0xfef5)` | `<not readable>` |" in text
        assert not fake.is_connected
        for rec in fake.command_log:
            assert rec.char_uuid == WRITE_CHAR_UUID
            assert rec.decoded in ALL_READ_ONLY_QUERIES

    async def test_report_wrong_device_returns_error_and_disconnects(self) -> None:
        fake = FakeTwinstarDevice("pro_v3", wrong_device=True)
        err = io.StringIO()

        code = await cli.run_cli(
            ["report", fake.address],
            connect_fn=make_connector(fake),
            error_stream=err,
            query_wait_seconds=FAST_WAIT,
            retry_wait_seconds=FAST_WAIT,
        )
        assert code == 1
        assert "missing Twinstar GATT service" in err.getvalue()
        assert not fake.is_connected
