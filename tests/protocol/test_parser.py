"""Unit tests for Twinstar BLE reply parsers and shape validators."""

from __future__ import annotations

from datetime import datetime, time

import pytest

from custom_components.twinstar_light.protocol import (
    ALL_READ_ONLY_QUERIES,
    QUERY_BOOST1,
    QUERY_BOOST2,
    QUERY_BRIGHTNESS,
    QUERY_COLOR,
    QUERY_LIVE_STATUS,
    QUERY_POWER,
    QUERY_SCHEDULE_DAY,
    QUERY_SCHEDULE_LIST,
    QUERY_SCHEDULE_STATE,
    QUERY_TIMER1,
    QUERY_TIMER2,
    QUERY_TIMER2_COLOR,
    QUERY_USERNAME,
    QUERY_VERSION,
    BoostSchedule,
    ColorChannels,
    FirmwareVersion,
    MalformedReplyError,
    ScheduleDay,
    ScheduleList,
    Timer2Color,
    TimerSchedule,
    decode_reply,
    is_known_query,
    matches_reply_shape,
    parse_boost1_state,
    parse_boost2_state,
    parse_boost_state,
    parse_brightness,
    parse_clock,
    parse_color_values,
    parse_live_status,
    parse_power,
    parse_schedule_day,
    parse_schedule_list,
    parse_schedule_state,
    parse_timer1_state,
    parse_timer2_color,
    parse_timer2_state,
    parse_timer_state,
    parse_username,
    parse_version,
)

# Exact HARDWARE replies recorded on the 900SA V (firmware 3.0.0_c2) in PROTOCOL.md
HARDWARE_FIXTURES: dict[str, bytes] = {
    QUERY_VERSION: b"VER:3.0.0_c2",
    QUERY_USERNAME: b"USER:NONE",
    QUERY_POWER: b"OFF",
    QUERY_BRIGHTNESS: b"100",
    QUERY_COLOR: b"CL:100,100,100,100",
    QUERY_TIMER1: b"T1:NONE",
    QUERY_TIMER2: b"T2:NONE",
    QUERY_BOOST1: b"B1:NONE",
    QUERY_BOOST2: b"B2:NONE",
    QUERY_SCHEDULE_STATE: b"SCH:OFF",
    QUERY_SCHEDULE_DAY: b"SCHDAY:NONE",
    QUERY_SCHEDULE_LIST: b"SCHLIST:NONE",
    QUERY_LIVE_STATUS: (
        b"LIVE:PWR=OFF,BRI=100,PREV=OFF:0,RAMP=IDLE:0:0,LREM=0,BREM=0,"
        b"WAVG=100,MAVG=100,MUSE=2,DAYS=1"
    ),
}


def test_decode_reply_trims_nuls_and_whitespace() -> None:
    assert decode_reply(b"ON\x00\x00\r\n") == "ON"
    assert decode_reply(bytearray(b"  VER:3.0.0_c2\x00")) == "VER:3.0.0_c2"
    assert decode_reply("  OFF  ") == "OFF"
    with pytest.raises(MalformedReplyError):
        decode_reply(b"\xff\xfe")


def test_parse_all_hardware_fixtures() -> None:
    assert parse_version(HARDWARE_FIXTURES[QUERY_VERSION]) == FirmwareVersion(
        raw="VER:3.0.0_c2",
        version="3.0.0",
        major=3,
        minor=0,
        patch=0,
        chip="c2",
        is_bline=False,
    )
    assert parse_username(HARDWARE_FIXTURES[QUERY_USERNAME]) is None
    assert parse_power(HARDWARE_FIXTURES[QUERY_POWER]) is False
    assert parse_brightness(HARDWARE_FIXTURES[QUERY_BRIGHTNESS]) == 100
    assert parse_color_values(HARDWARE_FIXTURES[QUERY_COLOR]) == ColorChannels(
        red=100, green=100, blue=100, white=100
    )
    assert parse_timer1_state(HARDWARE_FIXTURES[QUERY_TIMER1]) == TimerSchedule(enabled=False)
    assert parse_timer2_state(HARDWARE_FIXTURES[QUERY_TIMER2]) == TimerSchedule(enabled=False)
    assert parse_boost1_state(HARDWARE_FIXTURES[QUERY_BOOST1]) == BoostSchedule(enabled=False)
    assert parse_boost2_state(HARDWARE_FIXTURES[QUERY_BOOST2]) == BoostSchedule(enabled=False)
    assert parse_schedule_state(HARDWARE_FIXTURES[QUERY_SCHEDULE_STATE]) is False
    assert parse_schedule_day(HARDWARE_FIXTURES[QUERY_SCHEDULE_DAY]) == ScheduleDay(enabled=False)
    assert parse_schedule_list(HARDWARE_FIXTURES[QUERY_SCHEDULE_LIST]) == ScheduleList(
        enabled=False
    )

    live = parse_live_status(HARDWARE_FIXTURES[QUERY_LIVE_STATUS])
    assert live.power is False
    assert live.brightness == 100
    assert live.lighting_remaining_minutes == 0
    assert live.boost_remaining_minutes == 0
    assert live.fields["PREV"] == "OFF:0"
    assert live.fields["RAMP"] == "IDLE:0:0"
    assert live.fields["WAVG"] == "100"
    assert live.fields["MAVG"] == "100"
    assert live.fields["MUSE"] == "2"
    assert live.fields["DAYS"] == "1"


def test_reply_shapes_are_mutually_disjoint_across_all_14_queries() -> None:
    samples = dict(HARDWARE_FIXTURES)
    samples[QUERY_TIMER2_COLOR] = b"T2C:ON:100:080:060:040"
    assert set(samples.keys()) == set(ALL_READ_ONLY_QUERIES)

    for query, sample in samples.items():
        assert is_known_query(query)
        for other_query in ALL_READ_ONLY_QUERIES:
            expected = query == other_query
            assert matches_reply_shape(other_query, sample) is expected, (
                f"Sample {sample!r} for {query!r} unexpectedly matched {other_query!r}"
            )

    assert not is_known_query("unknownquery")
    assert not matches_reply_shape("unknownquery", b"ON")


def test_parse_version_variants_and_errors() -> None:
    bline = parse_version("VER:3.0.0_BLINE_c2")
    assert bline.is_bline is True
    assert bline.chip == "c2"
    assert (bline.major, bline.minor, bline.patch) == (3, 0, 0)

    bline_only = parse_version("VER:3.1.2_BLINE")
    assert bline_only.is_bline is True
    assert bline_only.chip is None

    v1 = parse_version("VER:1.0")
    assert (v1.major, v1.minor, v1.patch) == (1, 0, 0)
    assert v1.version == "1.0"
    assert v1.chip is None

    for bad in ("", "3.0.0_c2", "VER:", "VER:unknown", "OFF"):
        with pytest.raises(MalformedReplyError):
            parse_version(bad)


def test_parse_username_variants_and_errors() -> None:
    assert parse_username("USER:Aquascape") == "Aquascape"
    assert parse_username("USER:NONE") is None
    assert parse_username("USER:") is None

    for bad in ("", "NONE", "VER:3.0.0_c2"):
        with pytest.raises(MalformedReplyError):
            parse_username(bad)


def test_parse_power_variants_and_errors() -> None:
    assert parse_power("ON") is True
    assert parse_power("on") is True
    assert parse_power("OFF") is False
    assert parse_power("off") is False

    for bad in ("", "1", "TRUE", "T1:NONE"):
        with pytest.raises(MalformedReplyError):
            parse_power(bad)


def test_parse_brightness_bare_and_prefixed_and_errors() -> None:
    assert parse_brightness("0") == 0
    assert parse_brightness("50") == 50
    assert parse_brightness("100") == 100
    assert parse_brightness("brightlevel:75") == 75
    assert parse_brightness("BRIGHTLEVEL:0") == 0

    for bad in ("", "-1", "101", "brightlevel:101", "brightlevel:-5", "brightlevel:abc", "ON"):
        with pytest.raises(MalformedReplyError):
            parse_brightness(bad)


def test_parse_color_values_and_errors() -> None:
    assert parse_color_values("CL:0,25,50,100") == ColorChannels(0, 25, 50, 100)
    for bad in ("", "100,100,100,100", "CL:100,100,100", "CL:101,0,0,0", "CL:a,b,c,d"):
        with pytest.raises(MalformedReplyError):
            parse_color_values(bad)


def test_parse_timer_state_hardware_reply_with_trailing_off_is_enabled() -> None:
    """Byte-for-byte Pro v3 (3.0.0_c2) reply for a timer that then fired on schedule."""
    assert parse_timer1_state("T1:2051_2053_1_1_100_OFF") == TimerSchedule(
        enabled=True,
        on_time=time(20, 51),
        off_time=time(20, 53),
        sunrise_minutes=1,
        sunset_minutes=1,
        brightness=100,
    )
    assert parse_timer1_state("T1:NONE") == TimerSchedule(enabled=False)
    with pytest.raises(MalformedReplyError):
        parse_timer1_state("T1:2051_2053_1_1_100_MAYBE")


def test_parse_timer_states_v1_and_v2_and_errors() -> None:
    # v2+ Timer 1 enabled and disabled
    assert parse_timer1_state("T1:0800_1800_30_15_80_ON") == TimerSchedule(
        enabled=True,
        on_time=time(8, 0),
        off_time=time(18, 0),
        sunrise_minutes=30,
        sunset_minutes=15,
        brightness=80,
    )
    # The trailing field is not an enabled flag: hardware answered `_OFF` for a
    # timer that then fired. Any reply carrying a schedule is an enabled timer.
    assert parse_timer1_state("T1:0800_1800_30_15_80_OFF") == TimerSchedule(
        enabled=True,
        on_time=time(8, 0),
        off_time=time(18, 0),
        sunrise_minutes=30,
        sunset_minutes=15,
        brightness=80,
    )
    assert parse_timer1_state("T1:NONE") == TimerSchedule(enabled=False)

    # v1 Timer 1
    assert parse_timer1_state("TOn:0930_1745_20_10") == TimerSchedule(
        enabled=True,
        on_time=time(9, 30),
        off_time=time(17, 45),
        sunrise_minutes=20,
        sunset_minutes=10,
        brightness=None,
    )
    assert parse_timer1_state("TOff") == TimerSchedule(enabled=False)

    # Timer 2
    assert parse_timer2_state("T2:1900_2200_10_10_40_ON") == TimerSchedule(
        enabled=True,
        on_time=time(19, 0),
        off_time=time(22, 0),
        sunrise_minutes=10,
        sunset_minutes=10,
        brightness=40,
    )
    assert parse_timer2_state("T2:NONE") == TimerSchedule(enabled=False)
    assert parse_timer2_state("TOff2") == TimerSchedule(enabled=False)

    # Cross-slot rejection
    with pytest.raises(MalformedReplyError):
        parse_timer1_state("T2:NONE")
    with pytest.raises(MalformedReplyError):
        parse_timer2_state("T1:NONE")
    with pytest.raises(ValueError, match="Timer slot"):
        parse_timer_state("T1:NONE", slot=3)

    # Malformed / truncated / out-of-range
    for bad in (
        "",
        "T1:",
        "T1:0800_1800",
        "T1:abcd_1800_10_10_80_ON",
        "T1:2500_1800_10_10_80_ON",
        "T1:0860_1800_10_10_80_ON",
        "T1:0800_1800_61_10_80_ON",
        "T1:0800_1800_10_10_101_ON",
        "T1:0800_1800_10_10_80_MAYBE",
        "TOn:0800_1800_10_10_80_ON",
    ):
        with pytest.raises(MalformedReplyError):
            parse_timer1_state(bad)


def test_parse_timer2_color_variants_and_errors() -> None:
    assert parse_timer2_color("T2C:ON:005:050:100:000") == Timer2Color(
        enabled=True,
        channels=ColorChannels(5, 50, 100, 0),
    )
    assert parse_timer2_color("T2C:OFF") == Timer2Color(enabled=False, channels=None)
    assert parse_timer2_color("T2C:OFF:100:080:060:040") == Timer2Color(
        enabled=False,
        channels=ColorChannels(100, 80, 60, 40),
    )
    assert parse_timer2_color("T2C:NONE") == Timer2Color(enabled=False, channels=None)

    for bad in (
        "",
        "T2C:",
        "T2C:ON:100:080",
        "T2C:ON:101:080:060:040",
        "T2C:OFF:100",
        "T2C:MAYBE",
        "T2:NONE",
    ):
        with pytest.raises(MalformedReplyError):
            parse_timer2_color(bad)


def test_parse_boost_states_v1_and_v2_and_errors() -> None:
    assert parse_boost1_state("B1:1200_60_YES") == BoostSchedule(
        enabled=True, start_time=time(12, 0), duration_minutes=60, active=True
    )
    assert parse_boost1_state("B1:1200_60_NO") == BoostSchedule(
        enabled=True, start_time=time(12, 0), duration_minutes=60, active=False
    )
    assert parse_boost1_state("B1:1200_60") == BoostSchedule(
        enabled=True, start_time=time(12, 0), duration_minutes=60, active=None
    )
    assert parse_boost1_state("B1:NONE") == BoostSchedule(enabled=False)
    assert parse_boost1_state("BoostOn:1330_45") == BoostSchedule(
        enabled=True, start_time=time(13, 30), duration_minutes=45, active=None
    )
    assert parse_boost1_state("BoostOff") == BoostSchedule(enabled=False)

    assert parse_boost2_state("B2:1600_30_YES") == BoostSchedule(
        enabled=True, start_time=time(16, 0), duration_minutes=30, active=True
    )
    assert parse_boost2_state("B2:NONE") == BoostSchedule(enabled=False)

    with pytest.raises(MalformedReplyError):
        parse_boost1_state("B2:NONE")
    with pytest.raises(MalformedReplyError):
        parse_boost2_state("B1:NONE")
    with pytest.raises(ValueError, match="Boost slot"):
        parse_boost_state("B1:NONE", slot=3)

    for bad in (
        "",
        "B1:",
        "B1:1200",
        "B1:9900_30_YES",
        "B1:1200_30_MAYBE",
        "B1:1200_9999_YES",
        "BoostOn:1200_30_YES",
    ):
        with pytest.raises(MalformedReplyError):
            parse_boost1_state(bad)


def test_parse_schedule_queries_and_errors() -> None:
    assert parse_schedule_state("SCH:ON") is True
    assert parse_schedule_state("SCH:OFF") is False
    assert parse_schedule_state("SCH:NONE") is False
    for bad in ("", "SCH:", "SCH:MAYBE", "SCHDAY:NONE"):
        with pytest.raises(MalformedReplyError):
            parse_schedule_state(bad)

    assert parse_schedule_day("SCHDAY:5/60") == ScheduleDay(enabled=True, day=5, total_days=60)
    assert parse_schedule_day("SCHDAY:NONE") == ScheduleDay(enabled=False)
    for bad in ("", "SCHDAY:", "SCHDAY:5", "SCHDAY:5/0", "SCHDAY:a/b"):
        with pytest.raises(MalformedReplyError):
            parse_schedule_day(bad)

    assert parse_schedule_list("SCHLIST:3:1:50,75,100") == ScheduleList(
        enabled=True, count=3, page=1, values=(50, 75, 100)
    )
    assert parse_schedule_list("SCHLIST:0:0:") == ScheduleList(
        enabled=True, count=0, page=0, values=()
    )
    assert parse_schedule_list("SCHLIST:NONE") == ScheduleList(enabled=False)
    for bad in ("", "SCHLIST:", "SCHLIST:3:1", "SCHLIST:3:1:50,101", "SCHLIST:x:1:50"):
        with pytest.raises(MalformedReplyError):
            parse_schedule_list(bad)


def test_parse_live_status_tolerates_unknown_keys_and_rejects_malformed() -> None:
    live = parse_live_status("LIVE:PWR=ON,BRI=80,LREM=120,BREM=15,FUTURE_KEY=abc:123")
    assert live.power is True
    assert live.brightness == 80
    assert live.lighting_remaining_minutes == 120
    assert live.boost_remaining_minutes == 15
    assert live.fields["FUTURE_KEY"] == "abc:123"

    unknown_only = parse_live_status("LIVE:CUSTOM=42")
    assert unknown_only.power is None
    assert unknown_only.brightness is None
    assert unknown_only.lighting_remaining_minutes is None
    assert unknown_only.boost_remaining_minutes is None
    assert unknown_only.fields == {"CUSTOM": "42"}

    for bad in (
        "",
        "LIVE:",
        "PWR=ON",
        "LIVE:BROKEN",
        "LIVE:=100",
        "LIVE:PWR=MAYBE",
        "LIVE:BRI=105",
        "LIVE:LREM=-1",
    ):
        with pytest.raises(MalformedReplyError):
            parse_live_status(bad)


def test_parse_clock_valid_and_errors() -> None:
    assert parse_clock(b"20261222153045") == datetime(2026, 12, 22, 15, 30, 45)
    assert parse_clock("20260101000000") == datetime(2026, 1, 1, 0, 0, 0)

    for bad in ("", "20261222", "202612221530459", "20261332153045", "abcdefghijklmn"):
        with pytest.raises(MalformedReplyError):
            parse_clock(bad)
