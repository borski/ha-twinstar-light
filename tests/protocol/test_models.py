"""Unit tests for model capabilities, detection rules, and state mapping helpers."""

from __future__ import annotations

from dataclasses import replace
from datetime import time

import pytest

from custom_components.twinstar_light.protocol import (
    CLOCK_CHAR_UUID,
    MODEL_CAPABILITIES,
    OTA_CHAR_UUID,
    READ_CHAR_UUID,
    SERVICE_UUID,
    WRITE_CHAR_UUID,
    BoostSchedule,
    ColorChannels,
    FirmwareVersion,
    LightState,
    ProductType,
    Timer2Color,
    TimerSchedule,
    channels_to_ha_rgbw,
    detect_product_type_from_name,
    device_brightness_to_ha,
    get_capabilities,
    ha_brightness_to_device,
    ha_rgbw_to_channels,
    is_ota_characteristic,
    normalize_gatt_uuid,
    refine_product_type_from_version,
)


def test_gatt_uuids_and_ota_detection() -> None:
    assert SERVICE_UUID == "00000180-0000-1000-8000-00805f9b34fb"
    assert WRITE_CHAR_UUID == "0000dead-0000-1000-8000-00805f9b34fb"
    assert READ_CHAR_UUID == "0000fef4-0000-1000-8000-00805f9b34fb"
    assert CLOCK_CHAR_UUID == "0000fef5-0000-1000-8000-00805f9b34fb"
    assert OTA_CHAR_UUID == "0000feed-0000-1000-8000-00805f9b34fb"

    assert normalize_gatt_uuid("0x0180") == SERVICE_UUID
    assert normalize_gatt_uuid("DEAD") == WRITE_CHAR_UUID
    assert normalize_gatt_uuid("fef4") == READ_CHAR_UUID
    assert normalize_gatt_uuid(OTA_CHAR_UUID.upper()) == OTA_CHAR_UUID

    assert is_ota_characteristic(OTA_CHAR_UUID)
    assert is_ota_characteristic("0000FEED-0000-1000-8000-00805F9B34FB")
    assert is_ota_characteristic("0xfeed")
    assert is_ota_characteristic("feed")
    assert not is_ota_characteristic(WRITE_CHAR_UUID)
    assert not is_ota_characteristic("0xdead")


def test_capability_table_covers_all_nine_models() -> None:
    assert set(MODEL_CAPABILITIES.keys()) == set(ProductType)
    assert len(MODEL_CAPABILITIES) == 9

    for product_type in ProductType:
        caps = get_capabilities(product_type)
        assert caps.product_type is product_type
        assert caps.has_timer1 is True
        assert caps.command_terminator == b""
        assert caps.channels_independent_of_master is True
        assert caps.manual_boost_auto_expires is False

    # Standard models have no RGBW and no Boost
    for std_type in (
        ProductType.STANDARD_V1,
        ProductType.STANDARD_V2,
        ProductType.STANDARD_V3,
        ProductType.STANDARD_V4,
    ):
        caps = get_capabilities(std_type)
        assert not caps.is_pro
        assert not caps.has_rgbw
        assert not caps.has_boost
        assert caps.boost_slots == 0
        assert not caps.has_timer2_color
        assert not caps.supports_manual_boost

    # Pro v1..v4
    pro_v1 = get_capabilities(ProductType.PRO_V1)
    assert pro_v1.is_pro
    assert pro_v1.has_rgbw
    assert pro_v1.has_boost
    assert pro_v1.boost_slots == 1
    assert not pro_v1.has_timer2
    assert not pro_v1.has_timer2_color
    assert pro_v1.plant_start_days == 25
    assert not pro_v1.uppercase_power
    assert not pro_v1.clock_via_characteristic
    assert not pro_v1.combined_level_write
    assert not pro_v1.low_brightness_turn_on_quirk
    assert not pro_v1.timer1_clears_timer2
    assert pro_v1.boost_off_uses_zero_time

    pro_v2 = get_capabilities(ProductType.PRO_V2)
    assert pro_v2.boost_slots == 2
    assert pro_v2.has_timer2
    assert pro_v2.has_timer2_color
    assert not pro_v2.boost_off_uses_zero_time
    assert pro_v2.plant_start_days == 60
    assert not pro_v2.uppercase_power
    assert pro_v2.clock_via_characteristic
    assert pro_v2.combined_level_write
    assert not pro_v2.low_brightness_turn_on_quirk
    assert pro_v2.timer1_clears_timer2

    pro_v3 = get_capabilities(ProductType.PRO_V3)
    assert pro_v3.uppercase_power
    assert pro_v3.low_brightness_turn_on_quirk
    assert pro_v3.boost_slots == 2
    assert pro_v3.model_name == "LightControl Pro v3"

    pro_v4 = get_capabilities(ProductType.PRO_V4)
    assert pro_v4.uppercase_power
    assert not pro_v4.low_brightness_turn_on_quirk
    assert pro_v4.protocol_version == 4

    # Pro B+
    b_plus = get_capabilities(ProductType.PRO_B_PLUS)
    assert b_plus.is_pro
    assert b_plus.has_rgbw
    assert not b_plus.has_boost
    assert b_plus.boost_slots == 0
    assert not b_plus.supports_manual_boost
    assert b_plus.has_timer2
    assert b_plus.has_timer2_color
    assert b_plus.uppercase_power
    assert b_plus.clock_via_characteristic
    assert b_plus.plant_start_days == 60

    # Standard v1 vs v2 vs v3/v4 power case & dual timer
    assert not get_capabilities(ProductType.STANDARD_V1).has_timer2
    assert get_capabilities(ProductType.STANDARD_V1).plant_start_days == 25
    assert not get_capabilities(ProductType.STANDARD_V1).clock_via_characteristic
    assert not get_capabilities(ProductType.STANDARD_V2).uppercase_power
    assert get_capabilities(ProductType.STANDARD_V2).has_timer2
    assert get_capabilities(ProductType.STANDARD_V2).clock_via_characteristic
    assert get_capabilities(ProductType.STANDARD_V3).uppercase_power
    assert get_capabilities(ProductType.STANDARD_V4).uppercase_power

    # Frozen dataclass supports replace() for single-place overrides in tests
    v1_nul = replace(pro_v1, command_terminator=b"\x00")
    assert v1_nul.command_terminator == b"\x00"
    assert not pro_v3.boost_off_uses_zero_time
    assert not pro_v4.boost_off_uses_zero_time


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Twinstar Pro v3", ProductType.PRO_V3),
        ("TWINSTAR PRO V3", ProductType.PRO_V3),
        ("Twinstar Pro v1", ProductType.PRO_V1),
        ("Twinstar Pro v2", ProductType.PRO_V2),
        ("Twinstar Pro v4", ProductType.PRO_V4),
        ("Twinstar Pro v9", ProductType.PRO_V4),
        ("Twinstar Pro v0", ProductType.PRO_V1),
        ("Twinstar Standard v1", ProductType.STANDARD_V1),
        ("Twinstar Standard v2", ProductType.STANDARD_V2),
        ("Twinstar Standard v3", ProductType.STANDARD_V3),
        ("Twinstar Standard v4", ProductType.STANDARD_V4),
        ("LightControl v2", ProductType.STANDARD_V2),
        ("LightControl Pro v2", ProductType.PRO_V2),
        ("LightControl Pro", ProductType.PRO_V1),
        ("LightControl", ProductType.STANDARD_V1),
        # 600S advertised name contains "Light" -> stays v1
        ("Twinstar Light Pro", ProductType.PRO_V1),
        ("Twinstar Light Pro 600S", ProductType.PRO_V1),
        ("Twinstar Light", ProductType.STANDARD_V1),
        # Spec section 5 exception: starts with twinstar, no "light", contains standard or pro -> v3
        ("Twinstar Pro", ProductType.PRO_V3),
        ("Twinstar Standard", ProductType.STANDARD_V3),
        ("TWINSTAR STANDARD", ProductType.STANDARD_V3),
        # Plain "Twinstar" without standard/pro stays v1
        ("Twinstar", ProductType.STANDARD_V1),
        # Pro B+ regex `(^|[^a-z0-9])b\s*\+`
        ("Twinstar Pro B+", ProductType.PRO_B_PLUS),
        ("Twinstar B+", ProductType.PRO_B_PLUS),
        ("Twinstar B +", ProductType.PRO_B_PLUS),
        ("B+", ProductType.PRO_B_PLUS),
        ("LightControl-b+", ProductType.PRO_B_PLUS),
        # Non-matching `b+` preceded by alphanumeric should NOT trigger Pro B+
        ("Twinstar Sub+ v2", ProductType.STANDARD_V2),
        # Non-word "pro" inside another word should NOT trigger Pro
        ("Twinstar Apropos v2", ProductType.STANDARD_V2),
    ],
)
def test_detect_product_type_from_name(name: str, expected: ProductType) -> None:
    assert detect_product_type_from_name(name) is expected


def test_refine_product_type_from_version() -> None:
    fw_v3 = FirmwareVersion(raw="VER:3.0.0_c2", version="3.0.0", major=3, minor=0, patch=0, chip="c2")
    fw_bline = FirmwareVersion(
        raw="VER:3.0.0_BLINE_c2",
        version="3.0.0",
        major=3,
        minor=0,
        patch=0,
        chip="c2",
        is_bline=True,
    )
    fw_bline_raw_only = FirmwareVersion(
        raw="VER:3.0.0_BLINE",
        version="3.0.0",
        major=3,
        minor=0,
        patch=0,
        chip=None,
        is_bline=False,
    )
    fw_v1 = FirmwareVersion(raw="VER:1.2.0_c2", version="1.2.0", major=1, minor=2, patch=0, chip="c2")

    assert refine_product_type_from_version(ProductType.PRO_V3, fw_v3) is ProductType.PRO_V3
    assert refine_product_type_from_version(ProductType.PRO_V3, fw_bline) is ProductType.PRO_B_PLUS
    assert refine_product_type_from_version(ProductType.STANDARD_V3, fw_bline_raw_only) is ProductType.PRO_B_PLUS
    assert refine_product_type_from_version(ProductType.PRO_V3, fw_v1) is ProductType.PRO_V1
    assert refine_product_type_from_version(ProductType.STANDARD_V3, fw_v1) is ProductType.STANDARD_V1


def test_state_dataclasses_and_validation() -> None:
    fw = FirmwareVersion(raw="VER:3.0.0_c2", version="3.0.0", major=3, minor=0, patch=0, chip="c2")
    assert fw.display_version == "3.0.0_c2"
    fw_plain = FirmwareVersion(raw="3.0.0_c2", version="3.0.0", major=3, minor=0, patch=0, chip="c2")
    assert fw_plain.display_version == "3.0.0_c2"

    ch = ColorChannels(red=100, green=50, blue=25, white=0)
    assert ch.as_tuple() == (100, 50, 25, 0)

    with pytest.raises(ValueError, match="red"):
        ColorChannels(red=101, green=0, blue=0, white=0)
    with pytest.raises(ValueError, match="red"):
        ColorChannels(red=-1, green=0, blue=0, white=0)
    with pytest.raises(TypeError):
        ColorChannels(red=True, green=0, blue=0, white=0)  # type: ignore[arg-type]

    t_disabled = TimerSchedule(enabled=False)
    assert not t_disabled.enabled
    with pytest.raises(ValueError, match="on_time"):
        TimerSchedule(enabled=True)
    with pytest.raises(ValueError, match="sunrise_minutes"):
        TimerSchedule(enabled=False, sunrise_minutes=61)
    with pytest.raises(ValueError, match="brightness"):
        TimerSchedule(enabled=False, brightness=101)

    with pytest.raises(ValueError, match="channels"):
        Timer2Color(enabled=True, channels=None)

    b_ok = BoostSchedule(enabled=True, start_time=time(12, 0), duration_minutes=60, active=True)
    assert b_ok.duration_minutes == 60
    with pytest.raises(ValueError, match="start_time"):
        BoostSchedule(enabled=True)
    with pytest.raises(ValueError, match="duration_minutes"):
        BoostSchedule(enabled=False, duration_minutes=1500)

    state = LightState(power=True, brightness=50)
    assert state.power is True
    assert state.brightness == 50


def test_ha_brightness_and_rgbw_mapping_helpers() -> None:
    # Brightness: 1..255 -> 1..100, never 0
    assert ha_brightness_to_device(1) == 1
    assert ha_brightness_to_device(2) == 1
    assert ha_brightness_to_device(128) == 50
    assert ha_brightness_to_device(255) == 100
    for val in range(1, 256):
        mapped = ha_brightness_to_device(val)
        assert 1 <= mapped <= 100

    with pytest.raises(ValueError, match="brightness_255"):
        ha_brightness_to_device(0)
    with pytest.raises(ValueError, match="brightness_255"):
        ha_brightness_to_device(256)

    # Device brightness -> HA 0..255
    assert device_brightness_to_ha(0) == 0
    assert device_brightness_to_ha(1) == 3
    assert device_brightness_to_ha(50) == 128
    assert device_brightness_to_ha(100) == 255
    with pytest.raises(ValueError, match="level"):
        device_brightness_to_ha(-1)
    with pytest.raises(ValueError, match="level"):
        device_brightness_to_ha(101)

    # RGBW mapping
    channels = ha_rgbw_to_channels((0, 128, 255, 64))
    assert channels == ColorChannels(red=0, green=50, blue=100, white=25)
    assert channels_to_ha_rgbw(ColorChannels(red=0, green=50, blue=100, white=25)) == (
        0,
        128,
        255,
        64,
    )
    with pytest.raises(ValueError, match="blue"):
        ha_rgbw_to_channels((0, 0, 256, 0))
    with pytest.raises(ValueError, match="Expected 4 RGBW"):
        ha_rgbw_to_channels((0, 0, 0))  # type: ignore[arg-type]
