"""Unit tests for Twinstar BLE command builders and safety validation."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, time

import pytest

from custom_components.twinstar_light.protocol import (
    ALL_READ_ONLY_QUERIES,
    CLOCK_CHAR_UUID,
    WRITE_CHAR_UUID,
    ColorChannels,
    ForbiddenCommandError,
    ProductType,
    UnsupportedCommandError,
    build_boost_manual_command,
    build_boost_schedule_command,
    build_boost_schedule_off_command,
    build_brightness_command,
    build_channel_command,
    build_clock_payload,
    build_levels_commands,
    build_power_command,
    build_timer1_command,
    build_timer1_off_command,
    build_timer2_color_command,
    build_timer2_color_off_command,
    build_timer2_command,
    build_timer2_off_command,
    build_turn_on_sequence,
    clock_target_uuid,
    encode_command,
    get_capabilities,
    validate_safe_command,
)


def test_read_only_query_list() -> None:
    assert len(ALL_READ_ONLY_QUERIES) == 14
    for query in ALL_READ_ONLY_QUERIES:
        validate_safe_command(query)


@pytest.mark.parametrize(
    "forbidden",
    [
        "OTA:START:1024",
        "ota:start:1024",
        "\x00OTA:START:1024",
        "O\x00TA:START:1024",
        "OTA:FINISH",
        "OTA:ABORT",
        "  ota:anything  ",
        "PCutOff",
        "pcutoff",
        "\x00PCutOff",
        "PCutOn",
        "TOffAll",
        "toffall",
        "\x00TOffAll",
        "TOffAll\x00",
        "SCH:RESET",
        "sch:reset",
        "\x00SCH:RESET",
        "SCH:RESET:1",
        "A100_OTA:START",
        "A1_PCutOff",
        "R5_TOffAll",
        "A50_SCH:RESET",
        "A50_SCH:RESET:1",
        "R5_T\x00OffAll",
        "A100OTA:START",
        "XPCutOff",
        "foo:ota:bar",
    ],
)
def test_forbidden_commands_rejected(forbidden: str) -> None:
    caps = get_capabilities(ProductType.PRO_V3)
    with pytest.raises(ForbiddenCommandError):
        validate_safe_command(forbidden)
    with pytest.raises(ForbiddenCommandError):
        encode_command(forbidden, caps)


@pytest.mark.parametrize(
    "allowed",
    [
        "TOn:0900_2100_30_30",
        "A100_R100_G100_B100_W100",
        "BoostTime:1200_30",
        "T2C:ON:100:100:100:100",
    ],
)
def test_safe_chained_commands_allowed(allowed: str) -> None:
    caps = get_capabilities(ProductType.PRO_V3)
    validate_safe_command(allowed)
    assert encode_command(allowed, caps) == allowed.encode("ascii")


def test_empty_and_non_ascii_commands_rejected() -> None:
    caps = get_capabilities(ProductType.PRO_V3)
    with pytest.raises(ValueError, match="must not be empty"):
        validate_safe_command("")
    with pytest.raises(ValueError, match="must not be empty"):
        validate_safe_command("   \x00 ")
    with pytest.raises(ValueError, match="NUL or control"):
        validate_safe_command("\x00version")
    with pytest.raises(ValueError, match="NUL or control"):
        validate_safe_command("ver\x00sion")
    with pytest.raises(ValueError, match="NUL or control"):
        validate_safe_command("ON\nOFF")
    with pytest.raises(ValueError, match="ASCII"):
        encode_command("ON\u2603", caps)


def test_encode_command_respects_terminator() -> None:
    pro_v3 = get_capabilities(ProductType.PRO_V3)
    assert encode_command("ON", pro_v3) == b"ON"
    assert encode_command("  version  ", pro_v3) == b"version"

    v1_nul = replace(get_capabilities(ProductType.PRO_V1), command_terminator=b"\x00")
    assert encode_command("on", v1_nul) == b"on\x00"


@pytest.mark.parametrize(
    ("product_type", "on_cmd", "off_cmd"),
    [
        (ProductType.STANDARD_V1, "on", "off"),
        (ProductType.STANDARD_V2, "on", "off"),
        (ProductType.STANDARD_V3, "ON", "OFF"),
        (ProductType.STANDARD_V4, "ON", "OFF"),
        (ProductType.PRO_V1, "on", "off"),
        (ProductType.PRO_V2, "on", "off"),
        (ProductType.PRO_V3, "ON", "OFF"),
        (ProductType.PRO_V4, "ON", "OFF"),
        (ProductType.PRO_B_PLUS, "ON", "OFF"),
    ],
)
def test_power_commands_per_dialect(
    product_type: ProductType,
    on_cmd: str,
    off_cmd: str,
) -> None:
    caps = get_capabilities(product_type)
    assert build_power_command(True, caps) == on_cmd
    assert build_power_command(False, caps) == off_cmd


def test_turn_on_sequence_and_pro_v3_low_brightness_quirk() -> None:
    pro_v3 = get_capabilities(ProductType.PRO_V3)
    assert build_turn_on_sequence(pro_v3) == ["ON"]
    assert build_turn_on_sequence(pro_v3, brightness=1) == ["A3", "ON", "A1"]
    assert build_turn_on_sequence(pro_v3, brightness=2) == ["A3", "ON", "A2"]
    assert build_turn_on_sequence(pro_v3, brightness=3) == ["ON", "A3"]
    assert build_turn_on_sequence(pro_v3, brightness=100) == ["ON", "A100"]

    with pytest.raises(ValueError, match="brightness"):
        build_turn_on_sequence(pro_v3, brightness=0)

    # Non-quirk models do NOT emit A3 first
    pro_v2 = get_capabilities(ProductType.PRO_V2)
    assert build_turn_on_sequence(pro_v2, brightness=2) == ["on", "A2"]

    pro_v4 = get_capabilities(ProductType.PRO_V4)
    assert build_turn_on_sequence(pro_v4, brightness=1) == ["ON", "A1"]


def test_brightness_and_channel_commands() -> None:
    assert build_brightness_command(0) == "A0"
    assert build_brightness_command(50) == "A50"
    assert build_brightness_command(100) == "A100"
    with pytest.raises(ValueError, match="level"):
        build_brightness_command(-1)
    with pytest.raises(ValueError, match="level"):
        build_brightness_command(101)
    with pytest.raises(TypeError):
        build_brightness_command(True)  # type: ignore[arg-type]

    pro_v3 = get_capabilities(ProductType.PRO_V3)
    assert build_channel_command("r", 80, pro_v3) == "R80"
    assert build_channel_command("G", 45, pro_v3) == "G45"
    assert build_channel_command("b", 10, pro_v3) == "B10"
    assert build_channel_command("W", 100, pro_v3) == "W100"

    with pytest.raises(ValueError, match="Invalid channel"):
        build_channel_command("X", 50, pro_v3)

    std_v3 = get_capabilities(ProductType.STANDARD_V3)
    with pytest.raises(UnsupportedCommandError):
        build_channel_command("R", 50, std_v3)


def test_levels_commands_combined_vs_separate() -> None:
    channels = ColorChannels(red=100, green=80, blue=60, white=40)

    pro_v3 = get_capabilities(ProductType.PRO_V3)
    assert build_levels_commands(pro_v3, brightness=90, channels=channels) == [
        "A90_R100_G80_B60_W40"
    ]
    assert build_levels_commands(pro_v3, channels=channels) == ["R100_G80_B60_W40"]
    assert build_levels_commands(pro_v3, brightness=75) == ["A75"]

    pro_v1 = get_capabilities(ProductType.PRO_V1)
    assert build_levels_commands(pro_v1, brightness=90, channels=channels) == [
        "A90",
        "R100",
        "G80",
        "B60",
        "W40",
    ]
    assert build_levels_commands(pro_v1, channels=channels) == [
        "R100",
        "G80",
        "B60",
        "W40",
    ]

    std_v3 = get_capabilities(ProductType.STANDARD_V3)
    assert build_levels_commands(std_v3, brightness=50) == ["A50"]
    with pytest.raises(UnsupportedCommandError):
        build_levels_commands(std_v3, channels=channels)
    with pytest.raises(ValueError, match="At least one"):
        build_levels_commands(pro_v3)


def test_timer_commands_and_capability_guards() -> None:
    assert build_timer1_command(time(8, 30), time(18, 0), 30, 15) == "TOn:0830_1800_30_15"
    assert build_timer1_command(time(9, 0), time(17, 5)) == "TOn:0900_1705_0_0"
    assert build_timer1_off_command() == "TOff"

    with pytest.raises(ValueError, match="sunrise_minutes"):
        build_timer1_command(time(8, 0), time(18, 0), sunrise_minutes=61)

    pro_v3 = get_capabilities(ProductType.PRO_V3)
    pro_v1 = get_capabilities(ProductType.PRO_V1)
    std_v3 = get_capabilities(ProductType.STANDARD_V3)
    b_plus = get_capabilities(ProductType.PRO_B_PLUS)

    assert (
        build_timer2_command(time(19, 0), time(22, 30), 10, 20, caps=pro_v3)
        == "TOn2:1900_2230_10_20"
    )
    assert build_timer2_off_command(pro_v3) == "TOff2"
    assert build_timer2_command(time(19, 0), time(22, 0), caps=std_v3) == "TOn2:1900_2200_0_0"

    with pytest.raises(UnsupportedCommandError):
        build_timer2_command(time(19, 0), time(22, 0), caps=pro_v1)
    with pytest.raises(UnsupportedCommandError):
        build_timer2_off_command(pro_v1)

    ch = ColorChannels(red=5, green=50, blue=100, white=0)
    assert build_timer2_color_command(ch, pro_v3) == "T2C:ON:005:050:100:000"
    assert build_timer2_color_command(ch, b_plus) == "T2C:ON:005:050:100:000"
    assert build_timer2_color_off_command(pro_v3) == "T2C:OFF"

    with pytest.raises(UnsupportedCommandError):
        build_timer2_color_command(ch, std_v3)
    with pytest.raises(UnsupportedCommandError):
        build_timer2_color_off_command(pro_v1)


def test_boost_commands_per_dialect() -> None:
    pro_v1 = get_capabilities(ProductType.PRO_V1)
    pro_v3 = get_capabilities(ProductType.PRO_V3)
    std_v3 = get_capabilities(ProductType.STANDARD_V3)
    b_plus = get_capabilities(ProductType.PRO_B_PLUS)

    assert build_boost_manual_command(True, pro_v3) == "BoostOn"
    assert build_boost_manual_command(False, pro_v3) == "BoostOff"
    assert build_boost_manual_command(True, pro_v1) == "BoostOn"

    with pytest.raises(UnsupportedCommandError):
        build_boost_manual_command(True, std_v3)
    with pytest.raises(UnsupportedCommandError):
        build_boost_manual_command(True, b_plus)

    # Scheduled boost slots
    assert build_boost_schedule_command(1, time(12, 30), 60, pro_v3) == "BoostTime:1230_60"
    assert build_boost_schedule_command(2, time(15, 0), 45, pro_v3) == "BoostTime2:1500_45"
    assert build_boost_schedule_off_command(1, pro_v3) == "BoostOff1"
    assert build_boost_schedule_off_command(2, pro_v3) == "BoostOff2"

    # v1 has 1 slot and disables via BoostTime:0000_001
    assert build_boost_schedule_command(1, time(12, 0), 30, pro_v1) == "BoostTime:1200_30"
    assert build_boost_schedule_off_command(1, pro_v1) == "BoostTime:0000_001"
    with pytest.raises(UnsupportedCommandError):
        build_boost_schedule_command(2, time(15, 0), 30, pro_v1)
    with pytest.raises(UnsupportedCommandError):
        build_boost_schedule_off_command(2, pro_v1)

    # Standard and Pro B+ reject boost schedules
    with pytest.raises(UnsupportedCommandError):
        build_boost_schedule_command(1, time(12, 0), 30, b_plus)
    with pytest.raises(UnsupportedCommandError):
        build_boost_schedule_off_command(1, std_v3)
    with pytest.raises(ValueError, match="duration_minutes"):
        build_boost_schedule_command(1, time(12, 0), 0, pro_v3)


def test_clock_payload_and_target_uuid() -> None:
    dt = datetime(2026, 12, 22, 15, 30, 45)
    pro_v3 = get_capabilities(ProductType.PRO_V3)
    pro_v1 = get_capabilities(ProductType.PRO_V1)
    pro_v1_nul = replace(pro_v1, command_terminator=b"\x00")

    assert clock_target_uuid(pro_v3) == CLOCK_CHAR_UUID
    assert build_clock_payload(dt, pro_v3) == b"20261222153045"
    assert build_clock_payload(dt) == b"20261222153045"

    assert clock_target_uuid(pro_v1) == WRITE_CHAR_UUID
    assert build_clock_payload(dt, pro_v1) == b"20261222153045"
    assert build_clock_payload(dt, pro_v1_nul) == b"20261222153045\x00"
