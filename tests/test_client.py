"""Comprehensive tests for TwinstarClient against FakeTwinstarDevice."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, time

import pytest
from bleak.exc import BleakError

from custom_components.twinstar_light.protocol import (
    OTA_CHAR_UUID,
    ColorChannels,
    DeviceBusyError,
    ForbiddenCommandError,
    NoReplyError,
    NotTwinstarDeviceError,
    ProductType,
    TwinstarClient,
    TwinstarConnectionError,
    UnexpectedReplyError,
    UnsupportedCommandError,
    get_capabilities,
)
from tests.fake_twinstar import (
    CLOCK_CHAR_UUID,
    FakeTwinstarDevice,
    make_connector,
)


def _make_client(
    fake: FakeTwinstarDevice,
    product_type: ProductType = ProductType.PRO_V3,
    *,
    auto_refine_model: bool = True,
    idle_disconnect_seconds: float = 0.08,
    query_wait_seconds: float = 0.0,
    retry_wait_seconds: float = 0.0,
    max_retries: int = 3,
    use_cached_device: bool = False,
    power_settle_seconds: float = 1.0,
    power_settle_poll_seconds: float = 0.01,
) -> TwinstarClient:
    provider = fake.make_ble_device if use_cached_device else fake.device_provider
    return TwinstarClient(
        provider,
        get_capabilities(product_type),
        name=fake.name,
        connect_fn=make_connector(fake),
        auto_refine_model=auto_refine_model,
        idle_disconnect_seconds=idle_disconnect_seconds,
        query_wait_seconds=query_wait_seconds,
        retry_wait_seconds=retry_wait_seconds,
        max_retries=max_retries,
        power_settle_seconds=power_settle_seconds,
        power_settle_poll_seconds=power_settle_poll_seconds,
    )


@pytest.mark.asyncio
async def test_pro_v3_factory_poll_and_unsupported_timer2color_caching() -> None:
    """Pro v3 factory poll reproduces every HARDWARE reply and caches unanswered timer2color."""
    clock = datetime(2026, 12, 22, 12, 0, 0)
    fake = FakeTwinstarDevice("pro_v3", clock=clock)
    client = _make_client(fake, ProductType.PRO_V3)

    state = await client.poll_state(include_metadata=True, include_schedule_details=True)

    # Poll must disconnect immediately in finally.
    assert client.is_connected is False
    assert fake.is_connected is False
    assert fake.connection_count == 1
    assert fake.disconnection_count == 1

    # Verify every factory Pro v3 hardware value.
    assert state.firmware is not None
    assert state.firmware.raw == "VER:3.0.0_c2"
    assert state.firmware.version == "3.0.0"
    assert state.firmware.chip == "c2"
    assert state.username is None
    assert state.power is False
    assert state.brightness == 100
    assert state.channels == ColorChannels(100, 100, 100, 100)
    assert state.timer1 is not None
    assert state.timer1.enabled is False
    assert state.timer2 is not None
    assert state.timer2.enabled is False
    assert state.timer2_color is None
    assert state.boost1 is not None
    assert state.boost1.enabled is False
    assert state.boost2 is not None
    assert state.boost2.enabled is False
    assert state.boost_active is False
    assert state.schedule_enabled is False
    assert state.schedule_day is not None
    assert state.schedule_day.enabled is False
    assert state.schedule_list is not None
    assert state.schedule_list.enabled is False
    assert state.live_status is not None
    assert (
        state.live_status.raw
        == "LIVE:PWR=OFF,BRI=100,PREV=OFF:0,RAMP=IDLE:0:0,LREM=0,BREM=0,WAVG=100,MAVG=100,MUSE=2,DAYS=1"
    )
    assert state.live_status.lighting_remaining_minutes == 0
    assert state.live_status.boost_remaining_minutes == 0
    assert state.clock == clock

    # timer2color got NoReplyError and was recorded as unsupported.
    assert "timer2color" in client.unsupported_queries
    assert "timer2color" in fake.written_commands

    # Second poll skips timer2color completely.
    fake.reset_logs()
    await client.poll_state()
    assert "timer2color" not in fake.written_commands
    assert fake.is_connected is False

    # Changing firmware version clears unsupported_queries and re-probes timer2color.
    fake.firmware_version = "VER:3.1.0_c2"
    fake.unanswered_queries.discard("timer2color")
    fake.reset_logs()
    state_after_fw = await client.poll_state(include_metadata=True)
    assert "timer2color" in fake.written_commands
    assert "timer2color" not in client.unsupported_queries
    assert state_after_fw.timer2_color is not None
    assert state_after_fw.timer2_color.enabled is False
    assert client.firmware is not None
    assert client.firmware.raw == "VER:3.1.0_c2"

    # Explicit reset_unsupported_queries works.
    fake.unanswered_queries.add("timer2color")
    await client.poll_state()
    assert "timer2color" in client.unsupported_queries
    client.reset_unsupported_queries()
    assert client.unsupported_queries == frozenset()


@pytest.mark.asyncio
async def test_dump_report_queries_strictly_read_only_and_byte_exact() -> None:
    clock = datetime(2026, 12, 22, 14, 30, 0)
    fake = FakeTwinstarDevice("pro_v3", clock=clock)
    client = _make_client(fake, ProductType.PRO_V3)

    results, read_clock = await client.dump_report_queries()

    assert client.is_connected is False
    assert fake.is_connected is False
    assert read_clock == clock
    assert results == {
        "version": "VER:3.0.0_c2",
        "username": "USER:NONE",
        "powerstatus": "OFF",
        "brightlevel": "100",
        "colorvalues": "CL:100,100,100,100",
        "timerstate": "T1:NONE",
        "timer2state": "T2:NONE",
        "timer2color": None,
        "booststate": "B1:NONE",
        "boost2state": "B2:NONE",
        "schedulestate": "SCH:OFF",
        "scheduleday": "SCHDAY:NONE",
        "schedulelist": "SCHLIST:NONE",
        "livestatus": "LIVE:PWR=OFF,BRI=100,PREV=OFF:0,RAMP=IDLE:0:0,LREM=0,BREM=0,WAVG=100,MAVG=100,MUSE=2,DAYS=1",
    }


@pytest.mark.asyncio
async def test_poll_all_unanswered_raises_no_reply_error() -> None:
    all_queries = {
        "powerstatus",
        "brightlevel",
        "colorvalues",
        "timerstate",
        "timer2state",
        "timer2color",
        "booststate",
        "boost2state",
        "schedulestate",
        "livestatus",
    }
    fake = FakeTwinstarDevice("pro_v3", unanswered_queries=all_queries)
    client = _make_client(fake, ProductType.PRO_V3)

    with pytest.raises(NoReplyError, match="did not answer any poll queries"):
        await client.poll_state()
    assert fake.is_connected is False


@pytest.mark.asyncio
@pytest.mark.parametrize("stale_reads", [1, 2, 3])
async def test_stale_reply_retries_succeed_up_to_max_retries(stale_reads: int) -> None:
    fake = FakeTwinstarDevice(
        "pro_v3",
        initial_reply=b"T2:NONE",
        stale_reads_before_update=stale_reads,
    )
    client = _make_client(fake, ProductType.PRO_V3, max_retries=3)

    reply = await client.send_raw_command("powerstatus")
    assert reply == "OFF"
    await client.disconnect()


@pytest.mark.asyncio
async def test_stale_reply_exceeding_max_retries_raises_no_reply_and_disconnects() -> None:
    fake = FakeTwinstarDevice(
        "pro_v3",
        initial_reply=b"T2:NONE",
        stale_reads_before_update=4,
    )
    client = _make_client(fake, ProductType.PRO_V3, max_retries=3)

    with pytest.raises(NoReplyError):
        await client.send_raw_command("powerstatus")

    assert client.is_connected is False
    assert fake.is_connected is False


@pytest.mark.asyncio
async def test_unexpected_reply_shape_after_retries_raises_unexpected_reply_error() -> None:
    fake = FakeTwinstarDevice("pro_v3", initial_reply=b"T2:NONE")
    fake.reply_overrides["brightlevel"] = b"NOT_A_NUMBER"
    client = _make_client(fake, ProductType.PRO_V3, max_retries=3)

    with pytest.raises(UnexpectedReplyError, match="brightlevel"):
        await client.send_raw_command("brightlevel")

    assert client.is_connected is False
    assert fake.is_connected is False


@pytest.mark.asyncio
async def test_primer_query_prevents_false_positive_stale_reply() -> None:
    """When 0xfef4 already matches the query's shape, client sends a primer query first."""
    # Case 1: 0xfef4 already holds "OFF" when querying powerstatus -> primes with "version".
    fake = FakeTwinstarDevice("pro_v3", initial_reply=b"OFF")
    client = _make_client(fake, ProductType.PRO_V3)
    reply = await client.send_raw_command("powerstatus")
    assert reply == "OFF"
    assert fake.written_commands == ["version", "powerstatus"]
    await client.disconnect()

    # Case 2: 0xfef4 already holds "VER:3.0.0_c2" when querying version -> primes with "powerstatus".
    fake2 = FakeTwinstarDevice("pro_v3", initial_reply=b"VER:3.0.0_c2")
    client2 = _make_client(fake2, ProductType.PRO_V3)
    ver = await client2.get_version()
    assert ver.raw == "VER:3.0.0_c2"
    assert fake2.written_commands == ["powerstatus", "version"]
    await client2.disconnect()

    # Case 3: Unanswered query when 0xfef4 initially had same shape MUST raise NoReplyError,
    # NOT accept the stale buffer as a false-positive answer!
    fake3 = FakeTwinstarDevice(
        "pro_v3",
        initial_reply=b"T2C:ON:100:100:100:100",
        unanswered_queries={"timer2color"},
    )
    client3 = _make_client(fake3, ProductType.PRO_V3)
    with pytest.raises(NoReplyError):
        await client3.send_raw_command("timer2color")
    assert fake3.written_commands == ["version", "timer2color"]
    assert fake3.is_connected is False


@pytest.mark.asyncio
async def test_busy_device_and_connection_errors_do_not_spin() -> None:
    # 1. Not advertising (device_provider returns None).
    fake = FakeTwinstarDevice("pro_v3", occupied_by_other_client=True)
    client = _make_client(fake, ProductType.PRO_V3)
    with pytest.raises(DeviceBusyError, match="not advertising"):
        await client.poll_state()
    assert fake.connection_count == 0
    assert client.is_connected is False

    # 2. Cached BLEDevice provided while occupied_by_other_client=True -> connect fails with BleakError.
    client_cached = _make_client(fake, ProductType.PRO_V3, use_cached_device=True)
    with pytest.raises(DeviceBusyError, match="Could not connect"):
        await client_cached.poll_state()
    assert fake.connection_count == 0
    assert client_cached.is_connected is False

    # 3. Connect timeout maps to DeviceBusyError.
    fake.occupied_by_other_client = False
    fake.connect_error = TimeoutError("BLE connect timeout")
    with pytest.raises(DeviceBusyError, match="BLE connect timeout"):
        await client.verify_device()
    assert fake.connection_count == 0

    # 4. Mid-session write and read BLE errors map to TwinstarConnectionError and disconnect.
    fake.connect_error = None
    fake.write_error = BleakError("GATT write failed")
    with pytest.raises(TwinstarConnectionError, match="BLE write"):
        await client.set_brightness(50)
    assert fake.is_connected is False
    assert client.is_connected is False

    fake.write_error = None
    fake.read_error = BleakError("GATT read failed")
    with pytest.raises(TwinstarConnectionError, match="BLE read"):
        await client.read_reply_characteristic()
    assert fake.is_connected is False
    assert client.is_connected is False


@pytest.mark.asyncio
@pytest.mark.parametrize("wrong_mode", [True, "missing_dead", "missing_fef4"])
async def test_wrong_gatt_layout_raises_not_twinstar_and_disconnects(
    wrong_mode: bool | str,
) -> None:
    fake = FakeTwinstarDevice("pro_v3", wrong_device=wrong_mode)  # type: ignore[arg-type]
    client = _make_client(fake, ProductType.PRO_V3)

    with pytest.raises(NotTwinstarDeviceError):
        await client.verify_device()

    assert fake.connection_count == 1
    assert fake.disconnection_count == 1
    assert fake.is_connected is False
    assert client.is_connected is False


@pytest.mark.asyncio
async def test_verify_device_and_model_refinement() -> None:
    # Auto-refines PRO_V3 -> PRO_B_PLUS when firmware contains BLINE.
    fake_bplus = FakeTwinstarDevice("pro_b_plus")
    client = _make_client(fake_bplus, ProductType.PRO_V3, auto_refine_model=True)
    fw = await client.verify_device()
    assert fw.raw == "VER:3.0.0_BLINE_c2"
    assert fw.is_bline is True
    assert client.capabilities.product_type == ProductType.PRO_B_PLUS
    assert fake_bplus.is_connected is False

    # Respects auto_refine_model=False (e.g. user model override in HA options).
    fake_v1 = FakeTwinstarDevice("pro_v1")
    client_fixed = _make_client(fake_v1, ProductType.PRO_V3, auto_refine_model=False)
    await client_fixed.verify_device()
    assert client_fixed.capabilities.product_type == ProductType.PRO_V3

    # Capabilities property setter works.
    client_fixed.capabilities = get_capabilities(ProductType.PRO_V1)
    assert client_fixed.capabilities.product_type == ProductType.PRO_V1


@pytest.mark.asyncio
async def test_idle_disconnect_and_timer_reset_on_slider_drag() -> None:
    fake = FakeTwinstarDevice("pro_v3")
    client = _make_client(fake, ProductType.PRO_V3, idle_disconnect_seconds=0.06)

    assert client.idle_disconnect_seconds == 0.06
    with pytest.raises(ValueError, match="positive"):
        client.idle_disconnect_seconds = 0.0
    client.idle_disconnect_seconds = 0.07

    # First command connects and stays connected during idle window.
    assert await client.set_brightness(40) == 40
    assert client.is_connected is True
    assert fake.is_connected is True
    assert fake.connection_count == 1

    # Second command mid-window resets the idle timer without reconnecting.
    await asyncio.sleep(0.04)
    assert await client.set_brightness(65) == 65
    assert fake.connection_count == 1
    assert client.is_connected is True

    # Still connected 0.04s after second command (0.08s after first > 0.07s).
    await asyncio.sleep(0.04)
    assert client.is_connected is True
    assert fake.is_connected is True

    # Disconnects automatically once full idle window elapses after second command.
    await asyncio.sleep(0.06)
    assert client.is_connected is False
    assert fake.is_connected is False
    assert fake.disconnection_count == 1


@pytest.mark.asyncio
async def test_lock_ordering_under_concurrent_commands() -> None:
    fake = FakeTwinstarDevice("pro_v3")
    client = _make_client(
        fake,
        ProductType.PRO_V3,
        idle_disconnect_seconds=0.2,
        query_wait_seconds=0.005,
    )

    results = await asyncio.gather(
        client.set_power(True),
        client.set_brightness(25),
        client.set_brightness(55),
        client.set_brightness(85),
    )

    assert results[0].power is True
    assert [results[1], results[2], results[3]] == [25, 55, 85]
    # Reused one single BLE connection across all serialized concurrent calls.
    assert fake.connection_count == 1
    assert fake.brightness == 85
    await client.disconnect()
    assert fake.is_connected is False


@pytest.mark.asyncio
async def test_set_power_on_without_brightness_reads_brightness_back() -> None:
    """A plain ON reports the level the light came back at, not a stale polled value."""
    fake = FakeTwinstarDevice("pro_v3")
    fake.brightness = 30
    client = _make_client(fake, ProductType.PRO_V3)

    state = await client.set_power(True)
    assert state.power is True
    assert state.brightness == 30
    assert fake.written_commands.count("brightlevel") == 1

    off_state = await client.set_power(False)
    assert off_state.brightness is None
    await client.disconnect()


@pytest.mark.asyncio
async def test_set_power_off_waits_out_fade_before_reporting() -> None:
    """Hardware keeps reporting ON while it fades out after OFF (up to ~2.7 s from 100%)."""
    fake = FakeTwinstarDevice("pro_v3", power_off_lag_reads=4)
    client = _make_client(fake, ProductType.PRO_V3)

    assert (await client.set_power(True)).power is True

    fake.reset_logs()
    off_state = await client.set_power(False)
    assert off_state.power is False
    assert fake.written_commands[0] == "OFF"
    assert fake.written_commands.count("OFF") == 1
    assert fake.written_commands.count("powerstatus") == 5

    # ON reports immediately, so turning back on takes a single readback.
    fake.reset_logs()
    assert (await client.set_power(True)).power is True
    assert fake.written_commands.count("powerstatus") == 1
    await client.disconnect()


@pytest.mark.asyncio
async def test_set_power_off_returns_reported_state_when_settle_window_expires() -> None:
    """If the light never reports OFF inside the settle window, return what it reports."""
    fake = FakeTwinstarDevice("pro_v3", power_off_lag_reads=1000)
    client = _make_client(
        fake,
        ProductType.PRO_V3,
        power_settle_seconds=0.05,
        power_settle_poll_seconds=0.01,
    )
    await client.set_power(True)

    fake.reset_logs()
    off_state = await client.set_power(False)
    assert off_state.power is True
    assert fake.written_commands.count("OFF") == 1
    assert client.is_connected is True

    # A zero settle window degrades to a single readback.
    fake_single = FakeTwinstarDevice("pro_v3", power_off_lag_reads=1000)
    client_single = _make_client(fake_single, ProductType.PRO_V3, power_settle_seconds=0.0)
    await client_single.set_power(True)
    fake_single.reset_logs()
    assert (await client_single.set_power(False)).power is True
    assert fake_single.written_commands.count("powerstatus") == 1
    await client.disconnect()
    await client_single.disconnect()


@pytest.mark.asyncio
async def test_set_power_and_pro_v3_low_brightness_quirk() -> None:
    fake = FakeTwinstarDevice("pro_v3")
    client = _make_client(fake, ProductType.PRO_V3)

    # Low brightness <= 2 on Pro v3 MUST send A3, ON, A<level> and read back power + brightness.
    state2 = await client.set_power(True, brightness=2)
    assert state2.power is True
    assert state2.brightness == 2
    assert fake.written_commands[:3] == ["A3", "ON", "A2"]

    fake.reset_logs()
    state1 = await client.set_power(True, brightness=1)
    assert state1.power is True
    assert state1.brightness == 1
    assert fake.written_commands[:3] == ["A3", "ON", "A1"]

    # Normal brightness (> 2) sends power + brightness without A3 detour.
    fake.reset_logs()
    state50 = await client.set_power(True, brightness=50)
    assert state50.power is True
    assert state50.brightness == 50
    assert "A3" not in fake.written_commands
    assert "ON" in fake.written_commands
    assert "A50" in fake.written_commands

    # Turn off sends uppercase OFF on v3 and reads back power=False.
    fake.reset_logs()
    state_off = await client.set_power(False)
    assert state_off.power is False
    assert state_off.brightness is None
    assert fake.written_commands[0] == "OFF"
    await client.disconnect()


@pytest.mark.asyncio
async def test_set_brightness_returns_readback_not_optimistic_value() -> None:
    """Client must report actual readback state from the light, never optimistic sent value."""
    fake = FakeTwinstarDevice("pro_v3")
    fake.reply_overrides["brightlevel"] = b"42"
    client = _make_client(fake, ProductType.PRO_V3)

    actual = await client.set_brightness(77)
    assert actual == 42
    assert "A77" in fake.written_commands
    assert "brightlevel" in fake.written_commands
    await client.disconnect()


@pytest.mark.asyncio
async def test_set_channels_combined_on_v3_and_separate_on_v1() -> None:
    target_channels = ColorChannels(80, 60, 40, 90)

    # Pro v3: combined single write A75_R80_G60_B40_W90.
    fake_v3 = FakeTwinstarDevice("pro_v3")
    client_v3 = _make_client(fake_v3, ProductType.PRO_V3)
    res_v3 = await client_v3.set_channels(target_channels, brightness=75)
    assert res_v3.channels == target_channels
    assert res_v3.brightness == 75
    assert "A75_R80_G60_B40_W90" in fake_v3.written_commands
    await client_v3.disconnect()

    # Pro v1: separate writes A75, R80, G60, B40, W90.
    fake_v1 = FakeTwinstarDevice("pro_v1")
    client_v1 = _make_client(fake_v1, ProductType.PRO_V1)
    res_v1 = await client_v1.set_channels(target_channels, brightness=75)
    assert res_v1.channels == target_channels
    assert res_v1.brightness == 75
    assert fake_v1.written_commands[:5] == ["A75", "R80", "G60", "B40", "W90"]
    assert not any("_" in cmd for cmd in fake_v1.written_commands[:5])
    await client_v1.disconnect()


@pytest.mark.asyncio
async def test_timer1_automatically_restores_wiped_timer2_and_timer2_color() -> None:
    """Writing Timer 1 wipes Timer 2 on hardware; client must detect and restore Timer 2 + color."""
    fake = FakeTwinstarDevice("pro_v3", answer_timer2color_when_set=True)
    client = _make_client(fake, ProductType.PRO_V3)

    # First configure Timer 2 and Timer 2 color.
    t2 = await client.set_timer2(time(10, 0), time(18, 0), sunrise_minutes=15, sunset_minutes=20)
    assert t2.enabled is True
    assert t2.on_time == time(10, 0)
    assert t2.off_time == time(18, 0)

    t2c_channels = ColorChannels(80, 70, 60, 90)
    t2c = await client.set_timer2_color(t2c_channels)
    assert t2c is not None
    assert t2c.enabled is True
    assert t2c.channels == t2c_channels

    # Now write Timer 1; fake wipes Timer 2 & color, client must restore both and read back!
    fake.reset_logs()
    state = await client.set_timer1(time(8, 0), time(16, 0), sunrise_minutes=10, sunset_minutes=10)
    assert state.timer1 is not None
    assert state.timer1.enabled is True
    assert state.timer1.on_time == time(8, 0)
    assert state.timer1.off_time == time(16, 0)
    assert state.timer2 is not None
    assert state.timer2.enabled is True
    assert state.timer2.on_time == time(10, 0)
    assert state.timer2.off_time == time(18, 0)
    assert state.timer2_color is not None
    assert state.timer2_color.enabled is True
    assert state.timer2_color.channels == t2c_channels
    assert "TOn:0800_1600_10_10" in fake.written_commands
    assert "TOn2:1000_1800_15_20" in fake.written_commands
    assert "T2C:ON:080:070:060:090" in fake.written_commands

    # Disable Timer 1, Timer 2 color, and Timer 2 cleanly.
    t1_off = await client.disable_timer1()
    assert t1_off.enabled is False
    t2c_off = await client.set_timer2_color(None)
    assert t2c_off is not None
    assert t2c_off.enabled is False
    t2_off = await client.disable_timer2()
    assert t2_off.enabled is False
    await client.disconnect()


@pytest.mark.asyncio
async def test_timer1_restores_timer2_even_when_timer2color_unanswered() -> None:
    fake = FakeTwinstarDevice("pro_v3")  # default: timer2color is unanswered
    client = _make_client(fake, ProductType.PRO_V3)

    await client.set_timer2(time(11, 0), time(19, 0), sunrise_minutes=5, sunset_minutes=5)
    t2c_reply = await client.set_timer2_color(ColorChannels(50, 50, 50, 50))
    assert t2c_reply is None
    assert "timer2color" in client.unsupported_queries

    state = await client.set_timer1(time(7, 30), time(15, 30), sunrise_minutes=10, sunset_minutes=10)
    assert state.timer1 is not None
    assert state.timer1.enabled is True
    assert state.timer2 is not None
    assert state.timer2.enabled is True
    assert state.timer2.on_time == time(11, 0)
    assert state.timer2_color is None
    await client.disconnect()


@pytest.mark.asyncio
async def test_boost_scheduled_v3_and_v1() -> None:
    # Pro v3: 2 scheduled slots.
    fake_v3 = FakeTwinstarDevice("pro_v3")
    client_v3 = _make_client(fake_v3, ProductType.PRO_V3)

    slot1 = await client_v3.set_boost_schedule(1, time(13, 0), 45)
    assert slot1.enabled is True
    assert slot1.start_time == time(13, 0)
    assert slot1.duration_minutes == 45
    slot2 = await client_v3.set_boost_schedule(2, time(17, 30), 30)
    assert slot2.enabled is True
    assert slot2.start_time == time(17, 30)
    assert slot2.duration_minutes == 30

    slot1_off = await client_v3.disable_boost_schedule(1)
    assert slot1_off.enabled is False
    slot2_off = await client_v3.disable_boost_schedule(2)
    assert slot2_off.enabled is False
    assert "BoostOff1" in fake_v3.written_commands
    assert "BoostOff2" in fake_v3.written_commands
    await client_v3.disconnect()

    # Pro v1: slot 1 uses BoostTime:0000_001 to disable, slot 2 unsupported, livestatus unanswered.
    fake_v1 = FakeTwinstarDevice("pro_v1")
    client_v1 = _make_client(fake_v1, ProductType.PRO_V1)

    v1_slot1 = await client_v1.set_boost_schedule(1, time(12, 0), 30)
    assert v1_slot1.enabled is True
    assert v1_slot1.duration_minutes == 30
    v1_off = await client_v1.disable_boost_schedule(1)
    assert v1_off.enabled is False
    assert "BoostTime:0000_001" in fake_v1.written_commands
    await client_v1.disconnect()


@pytest.mark.asyncio
async def test_clock_drift_sync_and_explicit_clock_operations() -> None:
    initial_clock = datetime(2026, 12, 22, 12, 0, 0)
    fake = FakeTwinstarDevice("pro_v3", clock=initial_clock)
    client = _make_client(fake, ProductType.PRO_V3)

    # Drift <= 60s (45s): poll_state must NOT write to 0xfef5.
    state_ok = await client.poll_state(
        sync_clock_if_needed=True,
        now=datetime(2026, 12, 22, 12, 0, 45),
    )
    assert state_ok.clock == initial_clock
    assert not any(rec.char_uuid == CLOCK_CHAR_UUID for rec in fake.command_log)

    # Drift > 60s (90s): poll_state MUST write updated time to 0xfef5 and read it back.
    target = datetime(2026, 12, 22, 12, 1, 30)
    state_synced = await client.poll_state(sync_clock_if_needed=True, now=target)
    assert state_synced.clock == target
    assert any(rec.char_uuid == CLOCK_CHAR_UUID for rec in fake.command_log)

    # Explicit read_clock and sync_clock.
    assert await client.read_clock() == target
    explicit_time = datetime(2026, 12, 22, 18, 45, 10)
    assert await client.sync_clock(explicit_time) == explicit_time
    assert fake.clock == explicit_time
    await client.disconnect()

    # Pro v1: read_clock raises UnsupportedCommandError; sync_clock writes 0xdead and returns None.
    fake_v1 = FakeTwinstarDevice("pro_v1", clock=initial_clock)
    client_v1 = _make_client(fake_v1, ProductType.PRO_V1)
    with pytest.raises(UnsupportedCommandError):
        await client_v1.read_clock()
    assert await client_v1.sync_clock(explicit_time) is None
    assert fake_v1.clock == explicit_time
    assert "20261222184510" in fake_v1.written_commands
    await client_v1.disconnect()

    # Missing 0xfef5 characteristic on v3: poll_state handles gracefully with clock=None.
    fake_no_clock = FakeTwinstarDevice("pro_v3", wrong_device="missing_fef5")
    client_no_clock = _make_client(fake_no_clock, ProductType.PRO_V3)
    state_no_clock = await client_no_clock.poll_state(sync_clock_if_needed=True, now=explicit_time)
    assert state_no_clock.clock is None


@pytest.mark.asyncio
async def test_read_reply_characteristic_and_raw_command_safety_guards() -> None:
    fake = FakeTwinstarDevice("pro_v3", initial_reply=b"T2:NONE")
    client = _make_client(fake, ProductType.PRO_V3)

    # Forbidden commands MUST be rejected BEFORE connecting or touching the fake device!
    for forbidden in (
        "OTA:START:1024",
        "ota:abort",
        "PCutOff",
        "pcut",
        "TOffAll",
        "toffall",
        "SCH:RESET",
        "sch:reset",
    ):
        with pytest.raises(ForbiddenCommandError):
            await client.send_raw_command(forbidden)

    assert fake.connection_count == 0
    assert fake.command_log == []

    # Direct write guard on 0xfeed raises ForbiddenCommandError before touching fake.
    with pytest.raises(ForbiddenCommandError, match="0xfeed"):
        await client._write_gatt_char(fake, OTA_CHAR_UUID, b"nope")
    assert fake.command_log == []

    # read_reply_characteristic reads 0xfef4 without writing any command.
    assert await client.read_reply_characteristic() == "T2:NONE"
    assert fake.written_commands == []

    # send_raw_command supports both known queries and non-query commands.
    assert await client.send_raw_command("USER:Reef900") == "T2:NONE"
    assert await client.send_raw_command("username") == "USER:Reef900"
    await client.disconnect()


@pytest.mark.asyncio
async def test_poll_standard_v1_and_pro_v1_and_malformed_clock() -> None:
    # Standard v1 skips RGBW, Timer 2, Boost, and 0xfef5 clock cleanly.
    fake_std = FakeTwinstarDevice("standard_v1")
    client_std = _make_client(fake_std, ProductType.STANDARD_V1)
    state_std = await client_std.poll_state(include_metadata=True)
    assert state_std.power is False
    assert state_std.brightness == 100
    assert state_std.channels is None
    assert state_std.timer2 is None
    assert state_std.boost1 is None
    assert state_std.clock is None
    assert "colorvalues" not in fake_std.written_commands
    assert "booststate" not in fake_std.written_commands

    # Pro v1 polls boost1 (active fallback when livestatus is unsupported) and skips boost2.
    fake_p1 = FakeTwinstarDevice("pro_v1")
    fake_p1.boost1.enabled = True
    fake_p1.boost1.start_hhmm = "1200"
    fake_p1.boost1.duration_minutes = 30
    client_p1 = _make_client(fake_p1, ProductType.PRO_V1)
    state_p1 = await client_p1.poll_state()
    assert state_p1.boost1 is not None
    assert state_p1.boost1.enabled is True
    assert state_p1.boost2 is None
    assert "boost2state" not in fake_p1.written_commands

    # Malformed clock reply on 0xfef5 during poll_state returns clock=None without crashing.
    fake_bad_clk = FakeTwinstarDevice("pro_v3")
    fake_bad_clk.clock_reply_override = b"BAD_CLOCK"
    client_bad_clk = _make_client(fake_bad_clk, ProductType.PRO_V3)
    state_bad_clk = await client_bad_clk.poll_state(sync_clock_if_needed=True)
    assert state_bad_clk.clock is None


@pytest.mark.asyncio
async def test_primer_retries_and_timer1_edge_cases() -> None:
    # Primer query handles stale reads during priming.
    fake = FakeTwinstarDevice("pro_v3", initial_reply=b"OFF", stale_reads_before_update=1)
    client = _make_client(fake, ProductType.PRO_V3)
    assert await client.send_raw_command("powerstatus") == "OFF"
    assert fake.written_commands == ["version", "powerstatus"]
    await client.disconnect()

    # Timer 1 on model where Timer 2 was NOT wiped does not rewrite Timer 2.
    fake_no_wipe = FakeTwinstarDevice("pro_v3", timer1_clears_timer2=False)
    fake_no_wipe.timer2.enabled = True
    client_nw = _make_client(fake_no_wipe, ProductType.PRO_V3)
    state_nw = await client_nw.set_timer1(time(8, 0), time(16, 0), 10, 10)
    assert state_nw.timer1 is not None
    assert state_nw.timer1.enabled is True
    assert state_nw.timer2 is not None
    assert state_nw.timer2.enabled is True
    assert "TOn2:0800_1600_10_10" not in fake_no_wipe.written_commands
    assert "timer2color" in client_nw.unsupported_queries
    await client_nw.disconnect()


@pytest.mark.asyncio
async def test_default_connect_paths_mocked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise _default_connect for both BLEDevice and raw address without real BLE."""
    import custom_components.twinstar_light.protocol.client as client_mod

    fake_ble = FakeTwinstarDevice("pro_v3")
    captured: dict[str, object] = {}

    async def _fake_establish(
        client_class: object,
        device: object,
        name: str,
        *,
        ble_device_callback: object = None,
    ) -> FakeTwinstarDevice:
        captured["device"] = device
        captured["name"] = name
        if callable(ble_device_callback):
            # Invoke callback both while advertising and while occupied.
            captured["cb_adv"] = ble_device_callback()
            fake_ble.occupied_by_other_client = True
            captured["cb_fallback"] = ble_device_callback()
            fake_ble.occupied_by_other_client = False
        await fake_ble.connect()
        return fake_ble

    monkeypatch.setattr(client_mod, "establish_connection", _fake_establish)

    client_dev = TwinstarClient(
        fake_ble.device_provider,
        get_capabilities(ProductType.PRO_V3),
        name=fake_ble.name,
        query_wait_seconds=0.0,
        retry_wait_seconds=0.0,
    )
    ver = await client_dev.verify_device()
    assert ver.raw == "VER:3.0.0_c2"
    assert captured["name"] == "Twinstar Pro v3"
    assert captured["cb_adv"] is not None
    assert captured["cb_fallback"] is captured["device"]

    # Raw string address path instantiates BleakClient(address) and connects.
    fake_addr = FakeTwinstarDevice("pro_v3")

    def _fake_bleak_ctor(address: str) -> FakeTwinstarDevice:
        assert address == fake_addr.address
        return fake_addr

    monkeypatch.setattr(client_mod, "BleakClient", _fake_bleak_ctor)
    client_str = TwinstarClient(
        lambda: fake_addr.address,
        get_capabilities(ProductType.PRO_V3),
        name=fake_addr.name,
        query_wait_seconds=0.0,
        retry_wait_seconds=0.0,
    )
    ver2 = await client_str.verify_device()
    assert ver2.raw == "VER:3.0.0_c2"


@pytest.mark.asyncio
async def test_targeted_read_helpers_and_capability_guards() -> None:
    """Targeted read helpers bypass unsupported cache, clear it on reply, and enforce caps."""
    fake = FakeTwinstarDevice(
        "pro_v3",
        unanswered_queries={"colorvalues", "timerstate", "timer2state", "timer2color", "booststate", "boost2state"},
    )
    fake.red, fake.green, fake.blue, fake.white = 20, 30, 40, 50
    client = _make_client(fake, ProductType.PRO_V3)

    # Initial poll caches all six queries as unsupported
    await client.poll_state()
    assert {"colorvalues", "timerstate", "timer2state", "timer2color", "booststate", "boost2state"} <= client.unsupported_queries

    # While still silent, each read helper raises NoReplyError
    with pytest.raises(NoReplyError):
        await client.get_channels()
    with pytest.raises(NoReplyError):
        await client.get_timer(1)
    with pytest.raises(NoReplyError):
        await client.get_timer(2)
    with pytest.raises(NoReplyError):
        await client.get_timer2_color()
    with pytest.raises(NoReplyError):
        await client.get_boost_schedule(1)
    with pytest.raises(NoReplyError):
        await client.get_boost_schedule(2)

    # Once the controller responds, each helper succeeds and removes the query from unsupported_queries
    fake.unanswered_queries.clear()
    assert await client.get_channels() == ColorChannels(20, 30, 40, 50)
    assert (await client.get_timer(1)).enabled is False
    assert (await client.get_timer(2)).enabled is False
    assert (await client.get_timer2_color()).enabled is False
    assert (await client.get_boost_schedule(1)).enabled is False
    assert (await client.get_boost_schedule(2)).enabled is False
    assert not ({"colorvalues", "timerstate", "timer2state", "timer2color", "booststate", "boost2state"} & client.unsupported_queries)
    await client.disconnect()

    # Capability guards reject unsupported features before touching BLE
    fake_v1 = FakeTwinstarDevice("standard_v1")
    client_v1 = _make_client(fake_v1, ProductType.STANDARD_V1)
    with pytest.raises(UnsupportedCommandError):
        await client_v1.get_channels()
    with pytest.raises(UnsupportedCommandError):
        await client_v1.get_timer(2)
    with pytest.raises(UnsupportedCommandError):
        await client_v1.get_timer2_color()
    with pytest.raises(UnsupportedCommandError):
        await client_v1.get_boost_schedule(1)
    assert fake_v1.connection_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation",
    [
        "get_version",
        "read_clock",
        "set_power",
        "set_channels",
        "set_timer1",
        "disable_timer1",
        "set_timer2",
        "disable_timer2",
        "set_timer2_color",
        "set_boost_schedule",
        "disable_boost_schedule",
        "sync_clock",
    ],
)
async def test_all_control_methods_disconnect_on_error(operation: str) -> None:
    """Every control/query method must disconnect cleanly when a BLE error occurs."""
    fake = FakeTwinstarDevice("pro_v3")
    fake.read_error = BleakError("simulated mid-operation failure")
    client = _make_client(fake, ProductType.PRO_V3)

    ops: dict[str, Callable[[], Awaitable[object]]] = {
        "get_version": lambda: client.get_version(),
        "read_clock": lambda: client.read_clock(),
        "set_power": lambda: client.set_power(True),
        "set_channels": lambda: client.set_channels(ColorChannels(50, 50, 50, 50)),
        "set_timer1": lambda: client.set_timer1(time(8, 0), time(16, 0)),
        "disable_timer1": lambda: client.disable_timer1(),
        "set_timer2": lambda: client.set_timer2(time(10, 0), time(18, 0)),
        "disable_timer2": lambda: client.disable_timer2(),
        "set_timer2_color": lambda: client.set_timer2_color(ColorChannels(50, 50, 50, 50)),
        "set_boost_schedule": lambda: client.set_boost_schedule(1, time(12, 0), 30),
        "disable_boost_schedule": lambda: client.disable_boost_schedule(1),
        "sync_clock": lambda: client.sync_clock(datetime(2026, 12, 22, 12, 0, 0)),
    }

    with pytest.raises(TwinstarConnectionError):
        await ops[operation]()

    assert client.is_connected is False
    assert fake.is_connected is False
    assert fake.disconnection_count == 1


@pytest.mark.asyncio
async def test_regression_p1_1_primer_fallback_and_total_failure() -> None:
    """P1 #1: Primer tries fallback shape and raises NoReplyError if stale shape never clears."""
    # Case A: Primary primer (version) unanswered; fallback primer (powerstatus) clears 0xfef4.
    fake_fb = FakeTwinstarDevice(
        "pro_v3",
        initial_reply=b"100",
        unanswered_queries={"version", "timer2color"},
    )
    client_fb = _make_client(fake_fb, ProductType.PRO_V3)
    assert await client_fb.send_raw_command("brightlevel") == "100"
    assert fake_fb.written_commands == ["version", "powerstatus", "brightlevel"]
    await client_fb.disconnect()

    # Case B: Both primers fail -> must raise NoReplyError rather than returning stale buffer!
    fake_dead = FakeTwinstarDevice(
        "pro_v3",
        initial_reply=b"OFF",
        unanswered_queries={"version", "brightlevel", "powerstatus"},
    )
    client_dead = _make_client(fake_dead, ProductType.PRO_V3)
    with pytest.raises(NoReplyError, match="Primer queries failed"):
        await client_dead.send_raw_command("powerstatus")
    assert fake_dead.written_commands == ["version", "brightlevel"]
    assert fake_dead.is_connected is False


@pytest.mark.asyncio
async def test_regression_p1_2_all_silent_poll_does_not_poison_unsupported_queries() -> None:
    """P1 #2: A transient all-silent poll must not poison _unsupported_queries for later polls."""
    all_queries = {
        "powerstatus",
        "brightlevel",
        "colorvalues",
        "timerstate",
        "timer2state",
        "timer2color",
        "booststate",
        "boost2state",
        "schedulestate",
        "livestatus",
    }
    fake = FakeTwinstarDevice("pro_v3", unanswered_queries=all_queries)
    client = _make_client(fake, ProductType.PRO_V3)

    with pytest.raises(NoReplyError, match="did not answer any poll queries"):
        await client.poll_state()

    # Must NOT have cached any queries as unsupported after an all-silent transient failure.
    assert client.unsupported_queries == frozenset()

    # Once device recovers (only timer2color genuinely unanswered), next poll succeeds normally.
    fake.unanswered_queries = {"timer2color"}
    recovered = await client.poll_state()
    assert recovered.power is False
    assert recovered.brightness == 100
    assert client.unsupported_queries == frozenset({"timer2color"})


@pytest.mark.asyncio
async def test_regression_p1_3_write_invalidates_cached_reply_buffer() -> None:
    """P1 #3: Non-query write to 0xdead clears _last_read_bytes before subsequent readback."""
    # Set command writes b"OK" to 0xfef4; timer2color is unanswered on Pro v3.
    # Because _last_read_bytes was invalidated, _query_locked reads fresh pre_bytes (b"OK"),
    # sees b"OK" unchanged after retries, and gets NoReplyError (not UnexpectedReplyError).
    fake = FakeTwinstarDevice(
        "pro_v3",
        set_command_ack_reply=b"OK",
        unanswered_queries={"timer2color"},
    )
    client = _make_client(fake, ProductType.PRO_V3)

    # Populate _last_read_bytes with a prior query first.
    await client.get_version()
    result = await client.set_timer2_color(ColorChannels(50, 60, 70, 80))
    assert result is None
    assert "timer2color" in client.unsupported_queries
    await client.disconnect()


@pytest.mark.asyncio
async def test_regression_p1_4_nul_bypass_and_unstripped_raw_query() -> None:
    """P1 #4: Leading/embedded NUL forbidden commands rejected; whitespace-padded queries trimmed."""
    fake = FakeTwinstarDevice("pro_v3", initial_reply=b"VER:3.0.0_c2")
    client = _make_client(fake, ProductType.PRO_V3)

    for forbidden in (
        "\x00OTA:START:1024",
        "O\x00TA:START:1024",
        "\x00PCutOff",
        "\x00TOffAll",
        "\x00SCH:RESET",
    ):
        with pytest.raises(ForbiddenCommandError):
            await client.send_raw_command(forbidden)
    assert fake.connection_count == 0

    # Whitespace-padded known query primes with powerstatus (not version!) and sends stripped bytes.
    ver = await client.send_raw_command("  version  ")
    assert ver == "VER:3.0.0_c2"
    assert fake.written_commands == ["powerstatus", "version"]
    await client.disconnect()


@pytest.mark.asyncio
async def test_regression_p2_5_6_7_8_boost2_disable_timer1_disconnect_and_init() -> None:
    """P2 #5/#6/#7/#8: boost2 active fallback, disable_timer1 guard, safe disconnect, init check."""
    # P2 #8: TwinstarClient.__init__ rejects non-positive idle_disconnect_seconds.
    fake_init = FakeTwinstarDevice("pro_v3")
    with pytest.raises(ValueError, match="positive"):
        TwinstarClient(
            fake_init.device_provider,
            get_capabilities(ProductType.PRO_V3),
            connect_fn=make_connector(fake_init),
            idle_disconnect_seconds=0.0,
        )

    # P2 #5: poll_state checks boost2.active even when boost1 is B1:NONE and livestatus unanswered.
    fake_b2 = FakeTwinstarDevice("pro_v2", unanswered_queries={"livestatus"})
    fake_b2.boost1.enabled = False
    fake_b2.boost2.enabled = True
    fake_b2.boost2.start_hhmm = "1700"
    fake_b2.boost2.duration_minutes = 30
    client_b2 = _make_client(fake_b2, ProductType.PRO_V2)
    state_b2 = await client_b2.poll_state()
    assert state_b2.boost1 is not None
    assert state_b2.boost1.enabled is False
    assert state_b2.boost2 is not None
    assert state_b2.boost2.enabled is True
    assert state_b2.boost_active is True

    # P2 #6: disable_timer1() restores Timer 2 + Timer 2 color if TOff wipes them.
    fake_t1 = FakeTwinstarDevice(
        "pro_v3",
        answer_timer2color_when_set=True,
        toff_clears_timer2=True,
    )
    client_t1 = _make_client(fake_t1, ProductType.PRO_V3)
    await client_t1.set_timer1(time(8, 0), time(16, 0), 10, 10)
    await client_t1.set_timer2(time(10, 0), time(18, 0), 15, 20)
    await client_t1.set_timer2_color(ColorChannels(70, 80, 90, 60))

    fake_t1.reset_logs()
    t1_off = await client_t1.disable_timer1()
    assert t1_off.enabled is False
    assert fake_t1.timer2.enabled is True
    assert fake_t1.timer2_color.enabled is True
    assert (
        fake_t1.timer2_color.r,
        fake_t1.timer2_color.g,
        fake_t1.timer2_color.b,
        fake_t1.timer2_color.w,
    ) == (70, 80, 90, 60)
    assert "TOff" in fake_t1.written_commands
    assert "TOn2:1000_1800_15_20" in fake_t1.written_commands
    assert "T2C:ON:070:080:090:060" in fake_t1.written_commands
    await client_t1.disconnect()

    # P2 #7: disconnect() does not cancel an in-flight idle BLE teardown mid-await.
    entered_disconnect = asyncio.Event()
    release_disconnect = asyncio.Event()
    disconnect_completed = False

    class _SlowDisconnectDevice(FakeTwinstarDevice):
        async def disconnect(self) -> None:
            nonlocal disconnect_completed
            entered_disconnect.set()
            await release_disconnect.wait()
            await super().disconnect()
            disconnect_completed = True

    slow_fake = _SlowDisconnectDevice("pro_v3")
    slow_client = _make_client(slow_fake, ProductType.PRO_V3, idle_disconnect_seconds=0.02)
    await slow_client.set_brightness(50)

    # Wait until the idle task acquires lock and enters BLE disconnect.
    await asyncio.wait_for(entered_disconnect.wait(), timeout=1.0)
    explicit_task = asyncio.create_task(slow_client.disconnect())
    await asyncio.sleep(0.01)
    assert not explicit_task.done()
    # Release BLE disconnect; it must finish cleanly without CancelledError.
    release_disconnect.set()
    await asyncio.wait_for(explicit_task, timeout=1.0)
    assert disconnect_completed is True
    assert slow_fake.is_connected is False
    assert slow_client.is_connected is False


