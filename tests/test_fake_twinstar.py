"""Tests for tests/fake_twinstar.py verifying hardware-exact replies and quirks."""

from __future__ import annotations

from datetime import datetime

import pytest
from bleak.exc import BleakError

from tests.fake_twinstar import (
    CLOCK_CHAR_UUID,
    FAKE_PROFILES,
    OTA_CHAR_UUID,
    READ_CHAR_UUID,
    SERVICE_UUID,
    WRITE_CHAR_UUID,
    FakeTwinstarDevice,
    make_connector,
)


async def _query(dev: FakeTwinstarDevice, cmd: str) -> bytes:
    await dev.write_gatt_char(WRITE_CHAR_UUID, cmd.encode("ascii"), response=True)
    return bytes(await dev.read_gatt_char(READ_CHAR_UUID))


@pytest.mark.asyncio
async def test_pro_v3_factory_hardware_replies_byte_for_byte() -> None:
    """Pro v3 factory profile must reproduce EVERY HARDWARE reply in PROTOCOL.md byte for byte."""
    dev = FakeTwinstarDevice("pro_v3")
    assert dev.name == "Twinstar Pro v3"
    assert dev.mtu_size == 512
    assert dev.is_advertising is True

    async with dev:
        assert dev.is_connected is True
        assert dev.is_advertising is False

        # Pre-seeded 0xfef4 buffer simulates stale leftover data from previous session.
        assert bytes(await dev.read_gatt_char(READ_CHAR_UUID)) == b"T2:NONE"

        expected: list[tuple[str, bytes]] = [
            ("version", b"VER:3.0.0_c2"),
            ("username", b"USER:NONE"),
            ("powerstatus", b"OFF"),
            ("brightlevel", b"100"),
            ("colorvalues", b"CL:100,100,100,100"),
            ("timerstate", b"T1:NONE"),
            ("timer2state", b"T2:NONE"),
            # timer2color gets NO REPLY and leaves T2:NONE in 0xfef4!
            ("timer2color", b"T2:NONE"),
            ("booststate", b"B1:NONE"),
            ("boost2state", b"B2:NONE"),
            ("schedulestate", b"SCH:OFF"),
            ("scheduleday", b"SCHDAY:NONE"),
            ("schedulelist", b"SCHLIST:NONE"),
            (
                "livestatus",
                b"LIVE:PWR=OFF,BRI=100,PREV=OFF:0,RAMP=IDLE:0:0,LREM=0,BREM=0,WAVG=100,MAVG=100,MUSE=2,DAYS=1",
            ),
            # Checking timer2color again after livestatus must leave livestatus intact!
            (
                "timer2color",
                b"LIVE:PWR=OFF,BRI=100,PREV=OFF:0,RAMP=IDLE:0:0,LREM=0,BREM=0,WAVG=100,MAVG=100,MUSE=2,DAYS=1",
            ),
        ]

        for query, expected_reply in expected:
            actual = await _query(dev, query)
            assert actual == expected_reply, f"{query}: got {actual!r}, expected {expected_reply!r}"

    assert dev.is_connected is False
    assert dev.is_advertising is True
    assert dev.connection_count == 1
    assert dev.disconnection_count == 1


@pytest.mark.asyncio
async def test_all_9_profiles_instantiate_and_answer_version() -> None:
    expected_profiles = {
        "standard_v1": ("Twinstar Light", b"VER:1.0.0_c2"),
        "standard_v2": ("Twinstar Standard v2", b"VER:2.0.0_c2"),
        "standard_v3": ("Twinstar Standard v3", b"VER:3.0.0_c2"),
        "standard_v4": ("Twinstar Standard v4", b"VER:4.0.0_c3"),
        "pro_v1": ("Twinstar Light Pro", b"VER:1.0.0_c2"),
        "pro_v2": ("Twinstar Pro v2", b"VER:2.0.0_c2"),
        "pro_v3": ("Twinstar Pro v3", b"VER:3.0.0_c2"),
        "pro_v4": ("Twinstar Pro v4", b"VER:4.0.0_c3"),
        "pro_b_plus": ("Twinstar Pro B+", b"VER:3.0.0_BLINE_c2"),
    }
    assert set(FAKE_PROFILES) == set(expected_profiles)

    for key, (expected_name, expected_ver) in expected_profiles.items():
        dev = FakeTwinstarDevice(key)
        assert dev.name == expected_name
        async with dev:
            svc = dev.services.get_service(SERVICE_UUID)
            assert svc is not None
            assert dev.services.get_characteristic(WRITE_CHAR_UUID) is not None
            assert dev.services.get_characteristic(READ_CHAR_UUID) is not None
            assert dev.services.get_characteristic(CLOCK_CHAR_UUID) is not None
            assert dev.services.get_characteristic(OTA_CHAR_UUID) is not None
            assert await _query(dev, "version") == expected_ver


@pytest.mark.asyncio
async def test_wrong_device_modes() -> None:
    missing_svc = FakeTwinstarDevice("pro_v3", wrong_device=True)
    assert missing_svc.services.get_service(SERVICE_UUID) is None
    assert missing_svc.services.get_characteristic(WRITE_CHAR_UUID) is None

    missing_dead = FakeTwinstarDevice("pro_v3", wrong_device="missing_dead")
    assert missing_dead.services.get_service(SERVICE_UUID) is not None
    assert missing_dead.services.get_characteristic(WRITE_CHAR_UUID) is None
    assert missing_dead.services.get_characteristic(READ_CHAR_UUID) is not None

    missing_fef4 = FakeTwinstarDevice("pro_v3", wrong_device="missing_fef4")
    assert missing_fef4.services.get_service(SERVICE_UUID) is not None
    assert missing_fef4.services.get_characteristic(WRITE_CHAR_UUID) is not None
    assert missing_fef4.services.get_characteristic(READ_CHAR_UUID) is None


@pytest.mark.asyncio
async def test_single_connection_and_busy_constraint() -> None:
    dev = FakeTwinstarDevice("pro_v3", occupied_by_other_client=True)
    assert dev.is_advertising is False
    assert dev.device_provider() is None

    with pytest.raises(BleakError, match="busy"):
        await dev.connect()

    dev.occupied_by_other_client = False
    assert dev.is_advertising is True
    assert dev.device_provider() is not None

    await dev.connect()
    assert dev.is_advertising is False
    assert dev.device_provider() is None
    with pytest.raises(BleakError, match="already connected"):
        await dev.connect()

    await dev.disconnect()
    assert dev.is_advertising is True


@pytest.mark.asyncio
async def test_stale_reply_delay_mechanics() -> None:
    dev = FakeTwinstarDevice(
        "pro_v3",
        initial_reply=b"T2:NONE",
        stale_reads_before_update=2,
    )
    async with dev:
        await dev.write_gatt_char(WRITE_CHAR_UUID, b"powerstatus", response=True)
        # First 2 reads return stale previous buffer; 3rd read returns new value.
        assert bytes(await dev.read_gatt_char(READ_CHAR_UUID)) == b"T2:NONE"
        assert bytes(await dev.read_gatt_char(READ_CHAR_UUID)) == b"T2:NONE"
        assert bytes(await dev.read_gatt_char(READ_CHAR_UUID)) == b"OFF"
        # Subsequent reads stay at updated value.
        assert bytes(await dev.read_gatt_char(READ_CHAR_UUID)) == b"OFF"


@pytest.mark.asyncio
async def test_timer1_wipes_timer2_and_timer2_color() -> None:
    dev = FakeTwinstarDevice("pro_v3", answer_timer2color_when_set=True)
    async with dev:
        await dev.write_gatt_char(WRITE_CHAR_UUID, b"TOn2:1000_1800_15_20", response=True)
        await dev.write_gatt_char(WRITE_CHAR_UUID, b"T2C:ON:080:070:060:090", response=True)
        assert await _query(dev, "timer2state") == b"T2:1000_1800_15_20_100_ON"
        assert await _query(dev, "timer2color") == b"T2C:ON:080:070:060:090"

        # Writing Timer 1 must wipe Timer 2 and Timer 2 color!
        await dev.write_gatt_char(WRITE_CHAR_UUID, b"TOn:0800_1600_10_10", response=True)
        assert await _query(dev, "timerstate") == b"T1:0800_1600_10_10_100_ON"
        assert await _query(dev, "timer2state") == b"T2:NONE"
        # Because timer2 is disabled again and timer2color is in unanswered_queries,
        # timer2color goes back to no reply (leaves T2:NONE in 0xfef4).
        assert await _query(dev, "timer2color") == b"T2:NONE"
        assert dev.timer2_color.enabled is False


@pytest.mark.asyncio
async def test_dialect_commands_v3_vs_v1() -> None:
    v3 = FakeTwinstarDevice("pro_v3")
    async with v3:
        # Strict dialect: lowercase 'on' ignored on v3, uppercase 'ON' works.
        await v3.write_gatt_char(WRITE_CHAR_UUID, b"on", response=True)
        assert await _query(v3, "powerstatus") == b"OFF"
        await v3.write_gatt_char(WRITE_CHAR_UUID, b"ON", response=True)
        assert await _query(v3, "powerstatus") == b"ON"

        # Combined level write works on v3.
        await v3.write_gatt_char(WRITE_CHAR_UUID, b"A55_R80_G60_B40_W90", response=True)
        assert await _query(v3, "brightlevel") == b"55"
        assert await _query(v3, "colorvalues") == b"CL:80,60,40,90"

        # Boost manual and scheduled slots on v3.
        await v3.write_gatt_char(WRITE_CHAR_UUID, b"BoostTime:1300_45", response=True)
        await v3.write_gatt_char(WRITE_CHAR_UUID, b"BoostTime2:1700_30", response=True)
        assert await _query(v3, "booststate") == b"B1:1300_45_YES"
        assert await _query(v3, "boost2state") == b"B2:1700_30_YES"
        await v3.write_gatt_char(WRITE_CHAR_UUID, b"BoostOff1", response=True)
        await v3.write_gatt_char(WRITE_CHAR_UUID, b"BoostOff2", response=True)
        assert await _query(v3, "booststate") == b"B1:NONE"
        assert await _query(v3, "boost2state") == b"B2:NONE"

        # Clock via 0xfef5 on v3.
        await v3.write_gatt_char(CLOCK_CHAR_UUID, b"20261222153045", response=True)
        assert bytes(await v3.read_gatt_char(CLOCK_CHAR_UUID)) == b"20261222153045"
        assert v3.clock == datetime(2026, 12, 22, 15, 30, 45)

    v1 = FakeTwinstarDevice("pro_v1")
    async with v1:
        # v1 accepts lowercase with optional trailing null terminator.
        await v1.write_gatt_char(WRITE_CHAR_UUID, b"on\x00", response=True)
        assert await _query(v1, "powerstatus") == b"ON"

        # v1 rejects combined level write in strict mode; separate writes succeed.
        await v1.write_gatt_char(WRITE_CHAR_UUID, b"A40_R20_G20_B20_W20", response=True)
        assert await _query(v1, "brightlevel") == b"100"
        await v1.write_gatt_char(WRITE_CHAR_UUID, b"A40\x00", response=True)
        await v1.write_gatt_char(WRITE_CHAR_UUID, b"R20\x00", response=True)
        assert await _query(v1, "brightlevel") == b"40"
        assert await _query(v1, "colorvalues") == b"CL:20,100,100,100"

        # v1 timer & boost reply formats and BoostTime:0000_001 disable.
        assert await _query(v1, "timerstate") == b"TOff"
        await v1.write_gatt_char(WRITE_CHAR_UUID, b"TOn:0900_1700_10_15", response=True)
        assert await _query(v1, "timerstate") == b"TOn:0900_1700_10_15"

        assert await _query(v1, "booststate") == b"BoostOff"
        await v1.write_gatt_char(WRITE_CHAR_UUID, b"BoostTime:1200_30", response=True)
        assert await _query(v1, "booststate") == b"BoostOn:1200_30"
        await v1.write_gatt_char(WRITE_CHAR_UUID, b"BoostTime:0000_001", response=True)
        assert await _query(v1, "booststate") == b"BoostOff"

        # v1 clock via 0xdead.
        await v1.write_gatt_char(WRITE_CHAR_UUID, b"20261222180000", response=True)
        assert v1.clock == datetime(2026, 12, 22, 18, 0, 0)


@pytest.mark.asyncio
async def test_hard_safety_guards_on_0xfeed_and_forbidden_commands() -> None:
    dev = FakeTwinstarDevice("pro_v3")
    async with dev:
        with pytest.raises(AssertionError, match="0xfeed"):
            await dev.write_gatt_char(OTA_CHAR_UUID, b"anything", response=True)

        for forbidden in (b"OTA:START:1024", b"ota:abort", b"PCutOff", b"pcut", b"TOffAll", b"SCH:RESET"):
            with pytest.raises(AssertionError, match="FORBIDDEN"):
                await dev.write_gatt_char(WRITE_CHAR_UUID, forbidden, response=True)

        assert dev.command_log == []


@pytest.mark.asyncio
async def test_make_connector_and_disconnected_callback() -> None:
    dev = FakeTwinstarDevice("pro_v3")
    disconnected: list[FakeTwinstarDevice] = []
    connector = make_connector(dev)

    client = await connector(
        object,
        dev.make_ble_device(),
        dev.name,
        disconnected_callback=disconnected.append,
    )
    assert client is dev
    assert dev.is_connected is True
    await client.disconnect()
    assert disconnected == [dev]
    assert dev.is_connected is False


@pytest.mark.asyncio
async def test_additional_fake_device_features() -> None:
    with pytest.raises(ValueError, match="Unknown Twinstar profile"):
        FakeTwinstarDevice("nonexistent_v9")

    dev = FakeTwinstarDevice("pro_v3", brightlevel_prefix=True)
    adv = dev.make_advertisement_data(rssi=-55)
    assert adv.local_name == "Twinstar Pro v3"
    assert adv.service_uuids == []
    assert adv.manufacturer_data == {}
    assert adv.rssi == -55

    # Read/write while disconnected raises BleakError.
    with pytest.raises(BleakError, match="Not connected"):
        await dev.read_gatt_char(READ_CHAR_UUID)
    with pytest.raises(BleakError, match="Not connected"):
        await dev.write_gatt_char(WRITE_CHAR_UUID, b"version")

    async with dev:
        # Short UUID aliases work.
        await dev.write_gatt_char("0xdead", b"brightlevel", response=True)
        assert bytes(await dev.read_gatt_char("fef4")) == b"brightlevel:100"

        # USER rename and manual boost update livestatus.
        await dev.write_gatt_char(WRITE_CHAR_UUID, b"USER:MyTank", response=True)
        assert await _query(dev, "username") == b"USER:MyTank"
        await dev.write_gatt_char(WRITE_CHAR_UUID, b"BoostOn", response=True)
        assert dev.boost_manual_active is True
        assert b"BREM=60" in await _query(dev, "livestatus")
        await dev.write_gatt_char(WRITE_CHAR_UUID, b"BoostOff", response=True)
        assert dev.boost_manual_active is False
        assert b"BREM=0" in await _query(dev, "livestatus")

        # Reply override lets tests inject corrupt replies.
        dev.reply_overrides["powerstatus"] = b"GARBAGE"
        assert await _query(dev, "powerstatus") == b"GARBAGE"

        # Descriptor read on 0xfef5 CCCD works.
        clock_char = dev.services.get_characteristic(CLOCK_CHAR_UUID)
        assert clock_char is not None
        assert len(clock_char.descriptors) == 1
        assert bytes(await dev.read_gatt_descriptor(clock_char.descriptors[0].handle)) == b"\x00\x00"

