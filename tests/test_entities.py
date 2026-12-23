"""Integration tests for all Twinstar LightControl entity platforms."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import patch

import pytest
from homeassistant.components import bluetooth
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.components.button import SERVICE_PRESS
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_MODE,
    ATTR_RGBW_COLOR,
    ATTR_SUPPORTED_COLOR_MODES,
    ColorMode,
)
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.components.number import ATTR_VALUE as NUMBER_ATTR_VALUE
from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN
from homeassistant.components.number import SERVICE_SET_VALUE as NUMBER_SET_VALUE
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.components.time import ATTR_TIME as TIME_ATTR_TIME
from homeassistant.components.time import DOMAIN as TIME_DOMAIN
from homeassistant.components.time import SERVICE_SET_VALUE as TIME_SET_VALUE
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info_bleak

from custom_components.twinstar_light.const import (
    CONF_ADDRESS,
    CONF_FIRMWARE,
    CONF_MODEL,
    CONF_NAME,
    DOMAIN,
    MANUFACTURER,
)
from custom_components.twinstar_light.light import TwinstarLightEntity
from custom_components.twinstar_light.number import (
    TwinstarBoostDurationNumber,
    TwinstarChannelNumber,
    TwinstarTimerRampNumber,
)
from custom_components.twinstar_light.protocol import (
    MODEL_CAPABILITIES,
    ColorChannels,
    ProductType,
    channels_to_ha_rgbw,
    device_brightness_to_ha,
)
from custom_components.twinstar_light.sensor import TwinstarLiveDurationSensor
from custom_components.twinstar_light.switch import TwinstarBoostSwitch, TwinstarTimerSwitch
from custom_components.twinstar_light.time import (
    TwinstarBoostStartTimeEntity,
    TwinstarTimerTimeEntity,
)
from tests.conftest import TEST_MAC, make_service_info, patch_fake_devices
from tests.fake_twinstar import FakeTwinstarDevice

pytestmark = pytest.mark.usefixtures("enable_bluetooth", "fast_twinstar_client")


async def _setup_model(
    hass: HomeAssistant,
    product_type: ProductType,
    *,
    fake: FakeTwinstarDevice | None = None,
    rssi: int = -60,
) -> tuple[MockConfigEntry, FakeTwinstarDevice]:
    """Create a FakeTwinstarDevice + MockConfigEntry and run full integration setup."""
    device = fake or FakeTwinstarDevice(
        product_type.value,
        address=TEST_MAC,
        clock=datetime(2026, 12, 22, 12, 0, 0),
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=dr.format_mac(device.address),
        title=device.name,
        data={
            CONF_ADDRESS: device.address,
            CONF_NAME: device.name,
            CONF_MODEL: product_type.value,
            CONF_FIRMWARE: device.firmware_version,
        },
        options={},
    )
    entry.add_to_hass(hass)
    inject_bluetooth_service_info_bleak(hass, make_service_info(device, rssi=rssi))

    with patch_fake_devices(device):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    return entry, device


def _expected_suffixes_for_model(product_type: ProductType) -> set[str]:
    """Compute the exact set of entity unique_id suffixes expected for a model."""
    caps = MODEL_CAPABILITIES[product_type]
    suffixes: set[str] = {
        "light",
        "firmware_version",
        "signal_strength",
        "sync_clock",
    }
    if caps.has_rgbw:
        suffixes.update({"red_channel", "green_channel", "blue_channel", "plant_channel"})
    if caps.has_timer1:
        suffixes.update({"timer1", "timer1_on", "timer1_off", "timer1_sunrise", "timer1_sunset"})
    if caps.has_timer2:
        suffixes.update({"timer2", "timer2_on", "timer2_off", "timer2_sunrise", "timer2_sunset"})
    if caps.has_boost and caps.supports_manual_boost:
        suffixes.add("boost")
    if caps.has_boost and caps.boost_slots >= 1:
        suffixes.update({"boost1_start", "boost1_duration"})
    if caps.has_boost and caps.boost_slots >= 2:
        suffixes.update({"boost2_start", "boost2_duration"})
    if caps.protocol_version >= 2:
        suffixes.add("lighting_time_remaining")
        if caps.has_boost:
            suffixes.add("boost_time_remaining")
    return suffixes


@pytest.mark.parametrize("product_type", list(ProductType))
async def test_entity_creation_for_all_nine_models(
    hass: HomeAssistant,
    product_type: ProductType,
) -> None:
    """Verify exact capability-driven entity set and naming rules for all 9 models."""
    entry, fake = await _setup_model(hass, product_type)
    caps = MODEL_CAPABILITIES[product_type]
    formatted_mac = dr.format_mac(fake.address)
    prefix = f"{formatted_mac}_"

    entity_registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    actual_suffixes = {e.unique_id.removeprefix(prefix) for e in entries}
    expected_suffixes = _expected_suffixes_for_model(product_type)
    assert actual_suffixes == expected_suffixes

    # Main light entity has no redundant sub-name and the right ColorMode.
    light_entry = next(e for e in entries if e.unique_id == f"{prefix}light")
    assert light_entry.original_name is None
    assert light_entry.translation_key is None
    light_state = hass.states.get(light_entry.entity_id)
    assert light_state is not None
    expected_mode = ColorMode.RGBW if caps.has_rgbw else ColorMode.BRIGHTNESS
    assert light_state.attributes[ATTR_SUPPORTED_COLOR_MODES] == [expected_mode]
    # HA reports color_mode as None while the light is off, and expected_mode when on.
    assert light_state.attributes[ATTR_COLOR_MODE] is None
    with patch_fake_devices(fake):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: light_entry.entity_id},
            blocking=True,
        )
    light_state_on = hass.states.get(light_entry.entity_id)
    assert light_state_on is not None
    assert light_state_on.attributes[ATTR_COLOR_MODE] == expected_mode
    await entry.runtime_data.client.disconnect()

    # Signal strength sensor is disabled by default and omits redundant translation_key.
    rssi_entry = next(e for e in entries if e.unique_id == f"{prefix}signal_strength")
    assert rssi_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert rssi_entry.translation_key is None
    assert rssi_entry.original_device_class == "signal_strength"

    # Device registry metadata matches spec section 7.
    device_registry = dr.async_get(hass)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, formatted_mac),
        entry.entry_id,
    )
    assert device is not None
    assert device.manufacturer == MANUFACTURER
    assert device.model == caps.model_name
    assert device.sw_version == fake.firmware_version
    assert (dr.CONNECTION_BLUETOOTH, formatted_mac) in device.connections

    # Clean unload leaves no active BLE connection.
    assert not fake.is_connected
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_light_standard_brightness_and_turn_off_never_sends_a0(
    hass: HomeAssistant,
) -> None:
    """Test Standard v3 brightness-only mode, mapping, and power-off command."""
    entry, fake = await _setup_model(hass, ProductType.STANDARD_V3)
    entity_registry = er.async_get(hass)
    light_id = entity_registry.async_get_entity_id(
        LIGHT_DOMAIN, DOMAIN, f"{dr.format_mac(TEST_MAC)}_light"
    )
    assert light_id is not None

    state = hass.states.get(light_id)
    assert state is not None
    assert state.state == STATE_OFF

    with patch_fake_devices(fake):
        # Plain turn_on
        fake.reset_logs()
        await hass.services.async_call(
            LIGHT_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: light_id},
            blocking=True,
        )
        state = hass.states.get(light_id)
        assert state is not None
        assert state.state == STATE_ON
        assert state.attributes[ATTR_BRIGHTNESS] == 255
        assert ATTR_RGBW_COLOR not in state.attributes
        assert "ON" in fake.written_commands

        # Brightness update while already on sends A50 (not ON)
        fake.reset_logs()
        await hass.services.async_call(
            LIGHT_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: light_id, ATTR_BRIGHTNESS: 128},
            blocking=True,
        )
        state = hass.states.get(light_id)
        assert state is not None
        assert state.attributes[ATTR_BRIGHTNESS] == device_brightness_to_ha(50)
        assert "A50" in fake.written_commands
        assert "ON" not in fake.written_commands

        # Turn off sends OFF and NEVER A0
        fake.reset_logs()
        await hass.services.async_call(
            LIGHT_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: light_id},
            blocking=True,
        )
        state = hass.states.get(light_id)
        assert state is not None
        assert state.state == STATE_OFF
        assert "OFF" in fake.written_commands
        assert "A0" not in fake.written_commands

    # Direct RGBW call on a standard controller raises translated HomeAssistantError without turning on
    entity = TwinstarLightEntity(entry.runtime_data)
    with (
        patch_fake_devices(fake),
        pytest.raises(HomeAssistantError) as err,
    ):
        await entity.async_turn_on(rgbw_color=(255, 0, 0, 0))
    assert err.value.translation_key == "unsupported_command"
    assert fake.power is False

    await hass.config_entries.async_unload(entry.entry_id)


async def test_light_pro_v3_low_brightness_quirk_and_rgbw_sync(
    hass: HomeAssistant,
) -> None:
    """Test Pro v3 low-brightness A3/ON/A2 quirk, RGBW color, and channel slider sync."""
    entry, fake = await _setup_model(hass, ProductType.PRO_V3)
    mac = dr.format_mac(TEST_MAC)
    reg = er.async_get(hass)
    light_id = reg.async_get_entity_id(LIGHT_DOMAIN, DOMAIN, f"{mac}_light")
    red_id = reg.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, f"{mac}_red_channel")
    green_id = reg.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, f"{mac}_green_channel")
    blue_id = reg.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, f"{mac}_blue_channel")
    plant_id = reg.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, f"{mac}_plant_channel")
    assert light_id is not None
    assert red_id is not None
    assert green_id is not None
    assert blue_id is not None
    assert plant_id is not None

    with patch_fake_devices(fake):
        # Turn on from OFF at HA brightness 5 (maps to device brightness 2 <= 2) -> A3, ON, A2
        fake.reset_logs()
        await hass.services.async_call(
            LIGHT_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: light_id, ATTR_BRIGHTNESS: 5},
            blocking=True,
        )
        cmds = fake.written_commands
        assert cmds[:3] == ["A3", "ON", "A2"]
        state = hass.states.get(light_id)
        assert state is not None
        assert state.state == STATE_ON
        assert state.attributes[ATTR_BRIGHTNESS] == device_brightness_to_ha(2)

        # Turn off, then turn back on with plain turn_on() while stored brightness == 2 -> still uses A3, ON, A2
        await hass.services.async_call(
            LIGHT_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: light_id},
            blocking=True,
        )
        fake.reset_logs()
        await hass.services.async_call(
            LIGHT_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: light_id},
            blocking=True,
        )
        assert fake.written_commands[:3] == ["A3", "ON", "A2"]
        state = hass.states.get(light_id)
        assert state is not None
        assert state.state == STATE_ON
        assert state.attributes[ATTR_BRIGHTNESS] == device_brightness_to_ha(2)

        # Update RGBW + brightness while ON -> combined A.._R.._G.._B.._W..
        fake.reset_logs()
        await hass.services.async_call(
            LIGHT_DOMAIN,
            SERVICE_TURN_ON,
            {
                ATTR_ENTITY_ID: light_id,
                ATTR_BRIGHTNESS: 204,
                ATTR_RGBW_COLOR: (255, 128, 0, 204),
            },
            blocking=True,
        )
        assert "A80_R100_G50_B0_W80" in fake.written_commands
        state = hass.states.get(light_id)
        assert state is not None
        assert state.attributes[ATTR_BRIGHTNESS] == device_brightness_to_ha(80)
        assert state.attributes[ATTR_RGBW_COLOR] == channels_to_ha_rgbw(
            ColorChannels(100, 50, 0, 80)
        )
        # Channel number entities reflect exact same readback state!
        assert hass.states.get(red_id).state == "100.0"  # type: ignore[union-attr]
        assert hass.states.get(green_id).state == "50.0"  # type: ignore[union-attr,arg-type]
        assert hass.states.get(blue_id).state == "0.0"  # type: ignore[union-attr,arg-type]
        assert hass.states.get(plant_id).state == "80.0"  # type: ignore[union-attr]

        # Adjusting Red channel number entity updates controller and light rgbw_color
        fake.reset_logs()
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NUMBER_SET_VALUE,
            {ATTR_ENTITY_ID: red_id, NUMBER_ATTR_VALUE: 40},
            blocking=True,
        )
        assert "R40_G50_B0_W80" in fake.written_commands
        assert hass.states.get(red_id).state == "40.0"  # type: ignore[union-attr]
        light_state = hass.states.get(light_id)
        assert light_state is not None
        assert light_state.attributes[ATTR_RGBW_COLOR] == channels_to_ha_rgbw(
            ColorChannels(40, 50, 0, 80)
        )

        # Turn off, then turn on with RGBW + brightness from OFF
        await hass.services.async_call(
            LIGHT_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: light_id},
            blocking=True,
        )
        fake.reset_logs()
        await hass.services.async_call(
            LIGHT_DOMAIN,
            SERVICE_TURN_ON,
            {
                ATTR_ENTITY_ID: light_id,
                ATTR_BRIGHTNESS: 153,
                ATTR_RGBW_COLOR: (204, 204, 102, 255),
            },
            blocking=True,
        )
        assert "ON" in fake.written_commands
        assert "A60" in fake.written_commands
        assert "R80_G80_B40_W100" in fake.written_commands
        assert fake.power is True
        assert fake.brightness == 60
        assert (fake.red, fake.green, fake.blue, fake.white) == (80, 80, 40, 100)

    await hass.config_entries.async_unload(entry.entry_id)


async def test_timer_entities_and_timer1_wipes_restores_timer2_and_color(
    hass: HomeAssistant,
) -> None:
    """Test Timer 1 & 2 switches, times, ramps, and Timer 2 + color auto-restore on Timer 1 edit."""
    fake = FakeTwinstarDevice(
        "pro_v3",
        address=TEST_MAC,
        unanswered_queries=set(),  # timer2color answers so we verify full color restore too
    )
    entry, fake = await _setup_model(hass, ProductType.PRO_V3, fake=fake)
    mac = dr.format_mac(TEST_MAC)
    reg = er.async_get(hass)

    t1_sw = reg.async_get_entity_id(SWITCH_DOMAIN, DOMAIN, f"{mac}_timer1")
    t2_sw = reg.async_get_entity_id(SWITCH_DOMAIN, DOMAIN, f"{mac}_timer2")
    t1_on = reg.async_get_entity_id(TIME_DOMAIN, DOMAIN, f"{mac}_timer1_on")
    t1_off = reg.async_get_entity_id(TIME_DOMAIN, DOMAIN, f"{mac}_timer1_off")
    t2_on = reg.async_get_entity_id(TIME_DOMAIN, DOMAIN, f"{mac}_timer2_on")
    t2_off = reg.async_get_entity_id(TIME_DOMAIN, DOMAIN, f"{mac}_timer2_off")
    t1_sr = reg.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, f"{mac}_timer1_sunrise")
    t1_ss = reg.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, f"{mac}_timer1_sunset")
    t2_sr = reg.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, f"{mac}_timer2_sunrise")
    t2_ss = reg.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, f"{mac}_timer2_sunset")
    assert t1_sw is not None
    assert t2_sw is not None
    assert t1_on is not None
    assert t1_off is not None
    assert t2_on is not None
    assert t2_off is not None
    assert t1_sr is not None
    assert t1_ss is not None
    assert t2_sr is not None
    assert t2_ss is not None

    # Initially both timers are NONE -> switches off, times & ramps unknown
    assert hass.states.get(t1_sw).state == STATE_OFF  # type: ignore[union-attr]
    assert hass.states.get(t2_sw).state == STATE_OFF  # type: ignore[union-attr]
    assert hass.states.get(t1_on).state == STATE_UNKNOWN  # type: ignore[union-attr]
    assert hass.states.get(t1_sr).state == STATE_UNKNOWN  # type: ignore[union-attr]

    with patch_fake_devices(fake):
        # Configure Timer 2 via time and number entities (starting from NONE uses defaults)
        await hass.services.async_call(
            TIME_DOMAIN,
            TIME_SET_VALUE,
            {ATTR_ENTITY_ID: t2_on, TIME_ATTR_TIME: "14:00:00"},
            blocking=True,
        )
        await hass.services.async_call(
            TIME_DOMAIN,
            TIME_SET_VALUE,
            {ATTR_ENTITY_ID: t2_off, TIME_ATTR_TIME: "20:00:00"},
            blocking=True,
        )
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NUMBER_SET_VALUE,
            {ATTR_ENTITY_ID: t2_sr, NUMBER_ATTR_VALUE: 15},
            blocking=True,
        )
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NUMBER_SET_VALUE,
            {ATTR_ENTITY_ID: t2_ss, NUMBER_ATTR_VALUE: 25},
            blocking=True,
        )
        assert hass.states.get(t2_sw).state == STATE_ON  # type: ignore[union-attr]
        assert hass.states.get(t2_on).state == "14:00:00"  # type: ignore[union-attr]
        assert hass.states.get(t2_off).state == "20:00:00"  # type: ignore[union-attr]
        assert hass.states.get(t2_sr).state == "15.0"  # type: ignore[union-attr]
        assert hass.states.get(t2_ss).state == "25.0"  # type: ignore[union-attr]

        # Set a custom Timer 2 color mix
        await entry.runtime_data.async_set_timer2_color(ColorChannels(70, 60, 50, 90))
        assert fake.timer2_color.enabled is True

        # Now edit Timer 1 on/off/sunrise/sunset via HA entities.
        # Fake device wipes Timer 2 + color on every TOn:, and client restores them!
        fake.reset_logs()
        await hass.services.async_call(
            TIME_DOMAIN,
            TIME_SET_VALUE,
            {ATTR_ENTITY_ID: t1_on, TIME_ATTR_TIME: "08:30:00"},
            blocking=True,
        )
        assert "TOn:0830_1700_0_0" in fake.written_commands
        assert "TOn2:1400_2000_15_25" in fake.written_commands
        assert "T2C:ON:070:060:050:090" in fake.written_commands
        assert hass.states.get(t1_sw).state == STATE_ON  # type: ignore[union-attr]
        assert hass.states.get(t2_sw).state == STATE_ON  # type: ignore[union-attr]
        assert fake.timer2.enabled is True
        assert fake.timer2_color.enabled is True
        assert (fake.timer2_color.r, fake.timer2_color.g, fake.timer2_color.b, fake.timer2_color.w) == (
            70,
            60,
            50,
            90,
        )

        # Update Timer 1 off time, sunrise, sunset
        await hass.services.async_call(
            TIME_DOMAIN,
            TIME_SET_VALUE,
            {ATTR_ENTITY_ID: t1_off, TIME_ATTR_TIME: "13:30:00"},
            blocking=True,
        )
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NUMBER_SET_VALUE,
            {ATTR_ENTITY_ID: t1_sr, NUMBER_ATTR_VALUE: 10},
            blocking=True,
        )
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NUMBER_SET_VALUE,
            {ATTR_ENTITY_ID: t1_ss, NUMBER_ATTR_VALUE: 20},
            blocking=True,
        )
        assert hass.states.get(t1_on).state == "08:30:00"  # type: ignore[union-attr]
        assert hass.states.get(t1_off).state == "13:30:00"  # type: ignore[union-attr]
        assert hass.states.get(t1_sr).state == "10.0"  # type: ignore[union-attr]
        assert hass.states.get(t1_ss).state == "20.0"  # type: ignore[union-attr]

        # Turn Timer 1 switch OFF then ON -> re-sends remembered 08:30-13:30 10/20 schedule!
        fake.reset_logs()
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: t1_sw},
            blocking=True,
        )
        assert "TOff" in fake.written_commands
        assert hass.states.get(t1_sw).state == STATE_OFF  # type: ignore[union-attr]

        fake.reset_logs()
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: t1_sw},
            blocking=True,
        )
        assert "TOn:0830_1330_10_20" in fake.written_commands
        assert hass.states.get(t1_sw).state == STATE_ON  # type: ignore[union-attr]

        # Turn Timer 2 switch OFF then ON -> re-sends remembered schedule AND Timer 2 color!
        fake.reset_logs()
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: t2_sw},
            blocking=True,
        )
        assert "TOff2" in fake.written_commands
        assert hass.states.get(t2_sw).state == STATE_OFF  # type: ignore[union-attr]

        fake.reset_logs()
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: t2_sw},
            blocking=True,
        )
        assert "TOn2:1400_2000_15_25" in fake.written_commands
        assert "T2C:ON:070:060:050:090" in fake.written_commands
        assert hass.states.get(t2_sw).state == STATE_ON  # type: ignore[union-attr]

    await hass.config_entries.async_unload(entry.entry_id)


async def test_timer_ramp_from_disabled_uses_defaults(hass: HomeAssistant) -> None:
    """Test setting timer1_sunrise when Timer 1 is disabled uses default on/off times."""
    entry, fake = await _setup_model(hass, ProductType.STANDARD_V1)
    mac = dr.format_mac(TEST_MAC)
    reg = er.async_get(hass)
    t1_sr = reg.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, f"{mac}_timer1_sunrise")
    t1_sw = reg.async_get_entity_id(SWITCH_DOMAIN, DOMAIN, f"{mac}_timer1")
    assert t1_sr is not None
    assert t1_sw is not None

    with patch_fake_devices(fake):
        # Turn on Timer 1 switch with no prior schedule -> writes 09:00-17:00 30/30
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: t1_sw},
            blocking=True,
        )
        assert "TOn:0900_1700_30_30" in fake.written_commands

        # Disable Timer 1, then set sunrise ramp directly from disabled state
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: t1_sw},
            blocking=True,
        )
        fake.reset_logs()
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NUMBER_SET_VALUE,
            {ATTR_ENTITY_ID: t1_sr, NUMBER_ATTR_VALUE: 15},
            blocking=True,
        )
        assert "TOn:0900_1700_15_0" in fake.written_commands

    await hass.config_entries.async_unload(entry.entry_id)


async def test_boost_switch_start_times_and_durations(hass: HomeAssistant) -> None:
    """Test manual Boost switch and Boost 1/2 start time and duration entities."""
    entry, fake = await _setup_model(hass, ProductType.PRO_V3)
    mac = dr.format_mac(TEST_MAC)
    reg = er.async_get(hass)

    boost_sw = reg.async_get_entity_id(SWITCH_DOMAIN, DOMAIN, f"{mac}_boost")
    b1_start = reg.async_get_entity_id(TIME_DOMAIN, DOMAIN, f"{mac}_boost1_start")
    b2_start = reg.async_get_entity_id(TIME_DOMAIN, DOMAIN, f"{mac}_boost2_start")
    b1_dur = reg.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, f"{mac}_boost1_duration")
    b2_dur = reg.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, f"{mac}_boost2_duration")
    brem_sensor = reg.async_get_entity_id("sensor", DOMAIN, f"{mac}_boost_time_remaining")
    assert boost_sw is not None
    assert b1_start is not None
    assert b2_start is not None
    assert b1_dur is not None
    assert b2_dur is not None
    assert brem_sensor is not None

    assert hass.states.get(boost_sw).state == STATE_OFF  # type: ignore[union-attr]
    assert hass.states.get(b1_start).state == STATE_UNKNOWN  # type: ignore[union-attr]
    assert hass.states.get(b1_dur).state == STATE_UNKNOWN  # type: ignore[union-attr]

    with patch_fake_devices(fake):
        # Manual Boost ON/OFF
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: boost_sw},
            blocking=True,
        )
        assert "BoostOn" in fake.written_commands
        assert hass.states.get(boost_sw).state == STATE_ON  # type: ignore[union-attr]
        assert hass.states.get(brem_sensor).state == "60"  # type: ignore[union-attr]

        await hass.services.async_call(
            SWITCH_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: boost_sw},
            blocking=True,
        )
        assert "BoostOff" in fake.written_commands
        assert hass.states.get(boost_sw).state == STATE_OFF  # type: ignore[union-attr]
        assert hass.states.get(brem_sensor).state == "0"  # type: ignore[union-attr]

        # Boost 1 start from NONE -> uses default 30 min duration
        await hass.services.async_call(
            TIME_DOMAIN,
            TIME_SET_VALUE,
            {ATTR_ENTITY_ID: b1_start, TIME_ATTR_TIME: "11:30:00"},
            blocking=True,
        )
        assert "BoostTime:1130_30" in fake.written_commands
        assert hass.states.get(b1_start).state == "11:30:00"  # type: ignore[union-attr]
        assert hass.states.get(b1_dur).state == "30.0"  # type: ignore[union-attr]

        # Boost 1 duration preserves start time 11:30
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NUMBER_SET_VALUE,
            {ATTR_ENTITY_ID: b1_dur, NUMBER_ATTR_VALUE: 45},
            blocking=True,
        )
        assert "BoostTime:1130_45" in fake.written_commands
        assert hass.states.get(b1_dur).state == "45.0"  # type: ignore[union-attr]

        # Boost 2 duration from NONE -> uses default 12:00 start time
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NUMBER_SET_VALUE,
            {ATTR_ENTITY_ID: b2_dur, NUMBER_ATTR_VALUE: 60},
            blocking=True,
        )
        assert "BoostTime2:1200_60" in fake.written_commands
        assert hass.states.get(b2_start).state == "12:00:00"  # type: ignore[union-attr]
        assert hass.states.get(b2_dur).state == "60.0"  # type: ignore[union-attr]

        # Boost 2 start preserves duration 60
        await hass.services.async_call(
            TIME_DOMAIN,
            TIME_SET_VALUE,
            {ATTR_ENTITY_ID: b2_start, TIME_ATTR_TIME: "15:15:00"},
            blocking=True,
        )
        assert "BoostTime2:1515_60" in fake.written_commands
        assert hass.states.get(b2_start).state == "15:15:00"  # type: ignore[union-attr]

    await hass.config_entries.async_unload(entry.entry_id)


async def test_sensors_livestatus_signal_strength_and_sync_clock_button(
    hass: HomeAssistant,
) -> None:
    """Test firmware, signal strength (enabled), livestatus LREM/BREM, and sync clock button."""
    fake = FakeTwinstarDevice("pro_v3", address=TEST_MAC)
    fake.lighting_remaining_minutes = 125
    fake.boost_remaining_minutes = 15

    entry, fake = await _setup_model(hass, ProductType.PRO_V3, fake=fake, rssi=-64)
    mac = dr.format_mac(TEST_MAC)
    reg = er.async_get(hass)

    fw_id = reg.async_get_entity_id("sensor", DOMAIN, f"{mac}_firmware_version")
    rssi_id = reg.async_get_entity_id("sensor", DOMAIN, f"{mac}_signal_strength")
    lrem_id = reg.async_get_entity_id("sensor", DOMAIN, f"{mac}_lighting_time_remaining")
    brem_id = reg.async_get_entity_id("sensor", DOMAIN, f"{mac}_boost_time_remaining")
    sync_id = reg.async_get_entity_id(BUTTON_DOMAIN, DOMAIN, f"{mac}_sync_clock")
    assert fw_id is not None
    assert rssi_id is not None
    assert lrem_id is not None
    assert brem_id is not None
    assert sync_id is not None

    assert hass.states.get(fw_id).state == "VER:3.0.0_c2"  # type: ignore[union-attr]
    assert hass.states.get(lrem_id).state == "125"  # type: ignore[union-attr]
    assert hass.states.get(brem_id).state == "15"  # type: ignore[union-attr]
    # Signal strength is disabled by default -> no state yet
    assert hass.states.get(rssi_id) is None

    # Enable signal strength in registry and reload
    reg.async_update_entity(rssi_id, disabled_by=None)
    with patch_fake_devices(fake):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    rssi_state = hass.states.get(rssi_id)
    assert rssi_state is not None
    assert rssi_state.state == "-64"
    assert rssi_state.attributes["unit_of_measurement"] == "dBm"

    # Advertisement updates RSSI live
    entry.runtime_data._async_handle_bluetooth_event(
        make_service_info(fake, rssi=-48),
        bluetooth.BluetoothChange.ADVERTISEMENT,
    )
    assert hass.states.get(rssi_id).state == "-48"  # type: ignore[union-attr]

    # Press Sync clock button -> writes local time to controller
    target_now = datetime(2026, 12, 23, 9, 45, 30, tzinfo=dt_util.DEFAULT_TIME_ZONE)
    with (
        patch_fake_devices(fake),
        patch("homeassistant.util.dt.now", return_value=target_now),
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            SERVICE_PRESS,
            {ATTR_ENTITY_ID: sync_id},
            blocking=True,
        )
    assert fake.clock == datetime(2026, 12, 23, 9, 45, 30)

    await hass.config_entries.async_unload(entry.entry_id)


async def test_livestatus_sensors_not_created_when_livestatus_unanswered(
    hass: HomeAssistant,
) -> None:
    """Verify LREM/BREM sensors are NOT created if livestatus does not answer."""
    fake = FakeTwinstarDevice(
        "pro_v3",
        address=TEST_MAC,
        unanswered_queries={"timer2color", "livestatus"},
    )
    entry, fake = await _setup_model(hass, ProductType.PRO_V3, fake=fake)
    mac = dr.format_mac(TEST_MAC)
    reg = er.async_get(hass)

    assert reg.async_get_entity_id("sensor", DOMAIN, f"{mac}_lighting_time_remaining") is None
    assert reg.async_get_entity_id("sensor", DOMAIN, f"{mac}_boost_time_remaining") is None
    assert reg.async_get_entity_id("sensor", DOMAIN, f"{mac}_firmware_version") is not None

    await hass.config_entries.async_unload(entry.entry_id)


async def test_live_entity_availability_no_flapping_while_ha_connected(
    hass: HomeAssistant,
) -> None:
    """Test SPEC section 4 availability through live HA entity states."""
    entry, fake = await _setup_model(hass, ProductType.PRO_V3)
    mac = dr.format_mac(TEST_MAC)
    reg = er.async_get(hass)
    light_id = reg.async_get_entity_id(LIGHT_DOMAIN, DOMAIN, f"{mac}_light")
    fw_id = reg.async_get_entity_id("sensor", DOMAIN, f"{mac}_firmware_version")
    assert light_id is not None
    assert fw_id is not None

    coordinator = entry.runtime_data
    info = make_service_info(fake)

    with patch_fake_devices(fake):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: light_id},
            blocking=True,
        )
    assert coordinator.client.is_connected is True
    assert hass.states.get(light_id).state == STATE_ON  # type: ignore[union-attr]

    # BT stack fires unavailable while HA holds the connection -> entities MUST stay available!
    coordinator._async_handle_unavailable(info)
    assert hass.states.get(light_id).state == STATE_ON  # type: ignore[union-attr]
    assert hass.states.get(fw_id).state == "VER:3.0.0_c2"  # type: ignore[union-attr]

    # HA disconnects and BT stack marks unavailable -> entities become unavailable
    await coordinator.client.disconnect()
    coordinator._async_handle_unavailable(info)
    assert hass.states.get(light_id).state == STATE_UNAVAILABLE  # type: ignore[union-attr]
    assert hass.states.get(fw_id).state == STATE_UNAVAILABLE  # type: ignore[union-attr]

    # New advertisement arrives -> entities recover immediately
    coordinator._async_handle_bluetooth_event(info, bluetooth.BluetoothChange.ADVERTISEMENT)
    assert hass.states.get(light_id).state == STATE_ON  # type: ignore[union-attr]
    assert hass.states.get(fw_id).state == "VER:3.0.0_c2"  # type: ignore[union-attr]

    await hass.config_entries.async_unload(entry.entry_id)


async def test_entity_properties_handle_none_coordinator_data(
    hass: HomeAssistant,
) -> None:
    """Verify every entity property safely returns None when coordinator.data is None."""
    entry, fake = await _setup_model(hass, ProductType.PRO_V3)
    coordinator = entry.runtime_data
    coordinator.data = None  # type: ignore[assignment]

    light = TwinstarLightEntity(coordinator)
    assert light.is_on is None
    assert light.brightness is None
    assert light.rgbw_color is None

    channel_num = TwinstarChannelNumber(coordinator, "red_channel", "red")
    assert channel_num.native_value is None

    ramp_num = TwinstarTimerRampNumber(coordinator, slot=1, kind="sunrise")
    assert ramp_num.native_value is None

    boost_num = TwinstarBoostDurationNumber(coordinator, slot=1)
    assert boost_num.native_value is None

    boost_sw = TwinstarBoostSwitch(coordinator)
    assert boost_sw.is_on is None

    timer_sw = TwinstarTimerSwitch(coordinator, slot=1)
    assert timer_sw.is_on is None

    timer_time = TwinstarTimerTimeEntity(coordinator, slot=1, boundary="on")
    assert timer_time.native_value is None

    boost_time = TwinstarBoostStartTimeEntity(coordinator, slot=1)
    assert boost_time.native_value is None

    live_sensor = TwinstarLiveDurationSensor(
        coordinator,
        translation_key="lighting_time_remaining",
        field_name="lighting_remaining_minutes",
    )
    assert live_sensor.native_value is None

    # Setting a channel number when coordinator.data is None uses 100/100/100/100 base safely
    with patch_fake_devices(fake):
        await channel_num.async_set_native_value(55.0)
        assert fake.red == 55
        assert (fake.green, fake.blue, fake.white) == (100, 100, 100)

    await hass.config_entries.async_unload(entry.entry_id)


async def test_light_standard_rgbw_property_is_none(hass: HomeAssistant) -> None:
    """Verify rgbw_color property always returns None on standard controllers."""
    entry, _ = await _setup_model(hass, ProductType.STANDARD_V2)
    light = TwinstarLightEntity(entry.runtime_data)
    assert light.rgbw_color is None
    await hass.config_entries.async_unload(entry.entry_id)
