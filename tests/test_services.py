"""Integration tests for Twinstar LightControl platform entity services."""

from __future__ import annotations

from datetime import datetime

import pytest
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.components.time import DOMAIN as TIME_DOMAIN
from homeassistant.const import ATTR_ENTITY_ID, STATE_OFF, STATE_ON
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
    UnknownUser,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info_bleak

from custom_components.twinstar_light.const import (
    CONF_ADDRESS,
    CONF_FIRMWARE,
    CONF_MODEL,
    CONF_NAME,
    DOMAIN,
    SERVICE_SEND_RAW_COMMAND,
    SERVICE_SET_BOOST_SCHEDULE,
    SERVICE_SET_TIMER,
)
from custom_components.twinstar_light.protocol import ColorChannels, ProductType
from tests.conftest import TEST_MAC, make_service_info, patch_fake_devices
from tests.fake_twinstar import FakeTwinstarDevice

pytestmark = pytest.mark.usefixtures("enable_bluetooth", "fast_twinstar_client")


async def _setup_for_services(
    hass: HomeAssistant,
    product_type: ProductType = ProductType.PRO_V3,
    *,
    fake: FakeTwinstarDevice | None = None,
) -> tuple[MockConfigEntry, FakeTwinstarDevice, str]:
    """Set up a model entry and return (entry, fake_device, light_entity_id)."""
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
    inject_bluetooth_service_info_bleak(hass, make_service_info(device))

    with patch_fake_devices(device):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    reg = er.async_get(hass)
    light_id = reg.async_get_entity_id(
        LIGHT_DOMAIN, DOMAIN, f"{dr.format_mac(device.address)}_light"
    )
    assert light_id is not None
    return entry, device, light_id


async def test_set_timer_service_timer1_timer2_and_color_mix(
    hass: HomeAssistant,
) -> None:
    """Test set_timer for Timer 1, Timer 2 with color mix, partial color mix, and T2C:OFF."""
    fake = FakeTwinstarDevice(
        "pro_v3",
        address=TEST_MAC,
        unanswered_queries=set(),
    )
    entry, fake, light_id = await _setup_for_services(hass, ProductType.PRO_V3, fake=fake)
    mac = dr.format_mac(TEST_MAC)
    reg = er.async_get(hass)
    t1_sw = reg.async_get_entity_id(SWITCH_DOMAIN, DOMAIN, f"{mac}_timer1")
    t2_sw = reg.async_get_entity_id(SWITCH_DOMAIN, DOMAIN, f"{mac}_timer2")
    t1_on = reg.async_get_entity_id(TIME_DOMAIN, DOMAIN, f"{mac}_timer1_on")
    t1_sr = reg.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, f"{mac}_timer1_sunrise")
    assert t1_sw is not None
    assert t2_sw is not None
    assert t1_on is not None
    assert t1_sr is not None

    with patch_fake_devices(fake):
        # Set Timer 2 with full color mix
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_TIMER,
            {
                "timer": 2,
                "on_time": "14:00:00",
                "off_time": "20:30:00",
                "sunrise_minutes": 20,
                "sunset_minutes": 15,
                "color_red": 80,
                "color_green": 60,
                "color_blue": 40,
                "color_white": 90,
            },
            target={ATTR_ENTITY_ID: light_id},
            blocking=True,
        )
        assert "TOn2:1400_2030_20_15" in fake.written_commands
        assert "T2C:ON:080:060:040:090" in fake.written_commands
        assert hass.states.get(t2_sw).state == STATE_ON  # type: ignore[union-attr]
        assert entry.runtime_data.data.timer2_color is not None
        assert entry.runtime_data.data.timer2_color.channels == ColorChannels(80, 60, 40, 90)

        # Partial color update preserves remaining Timer 2 channels
        fake.reset_logs()
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_TIMER,
            {
                "timer": 2,
                "on_time": "14:00:00",
                "off_time": "20:30:00",
                "color_red": 50,
            },
            target={ATTR_ENTITY_ID: light_id},
            blocking=True,
        )
        assert "T2C:ON:050:060:040:090" in fake.written_commands

        # Set Timer 1 via service -> restores Timer 2 + Timer 2 color automatically!
        fake.reset_logs()
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_TIMER,
            {
                "timer": 1,
                "on_time": "08:00:00",
                "off_time": "13:00:00",
                "sunrise_minutes": 10,
                "sunset_minutes": 15,
            },
            target={ATTR_ENTITY_ID: light_id},
            blocking=True,
        )
        assert "TOn:0800_1300_10_15" in fake.written_commands
        assert "TOn2:1400_2030_0_0" in fake.written_commands
        assert "T2C:ON:050:060:040:090" in fake.written_commands
        assert hass.states.get(t1_sw).state == STATE_ON  # type: ignore[union-attr]
        assert hass.states.get(t1_on).state == "08:00:00"  # type: ignore[union-attr]
        assert hass.states.get(t1_sr).state == "10.0"  # type: ignore[union-attr]

        # Disable Timer 2 color mix via disable_timer2_color
        fake.reset_logs()
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_TIMER,
            {
                "timer": 2,
                "on_time": "14:00:00",
                "off_time": "20:00:00",
                "disable_timer2_color": True,
            },
            target={ATTR_ENTITY_ID: light_id},
            blocking=True,
        )
        assert "T2C:OFF" in fake.written_commands
        assert fake.timer2_color.enabled is False

        # Partial color update when timer2_color is disabled falls back to current light channels
        fake.reset_logs()
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_TIMER,
            {
                "timer": 2,
                "on_time": "14:00:00",
                "off_time": "20:00:00",
                "color_white": 75,
            },
            target={ATTR_ENTITY_ID: light_id},
            blocking=True,
        )
        assert "T2C:ON:100:100:100:075" in fake.written_commands

    # Passing Timer 2 color options with timer=1 raises ServiceValidationError without touching BLE
    fake.reset_logs()
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_TIMER,
            {
                "timer": 1,
                "on_time": "08:00:00",
                "off_time": "16:00:00",
                "color_red": 50,
            },
            target={ATTR_ENTITY_ID: light_id},
            blocking=True,
        )
    assert err.value.translation_key == "timer2_color_requires_timer2"
    assert not fake.written_commands

    await hass.config_entries.async_unload(entry.entry_id)


async def test_set_timer_service_rejects_unsupported_models(
    hass: HomeAssistant,
) -> None:
    """Test set_timer rejects Timer 2 on v1 and Timer 2 color on Standard v3."""
    # Single-timer model (Standard v1) rejects timer=2
    entry_v1, fake_v1, light_v1 = await _setup_for_services(hass, ProductType.STANDARD_V1)
    fake_v1.reset_logs()
    with pytest.raises(HomeAssistantError) as err_v1:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_TIMER,
            {
                "timer": 2,
                "on_time": "14:00:00",
                "off_time": "18:00:00",
            },
            target={ATTR_ENTITY_ID: light_v1},
            blocking=True,
        )
    assert err_v1.value.translation_key == "unsupported_command"
    assert not fake_v1.written_commands
    await hass.config_entries.async_unload(entry_v1.entry_id)

    # Standard v3 supports Timer 2 but NOT Timer 2 color mix
    entry_s3, fake_s3, light_s3 = await _setup_for_services(hass, ProductType.STANDARD_V3)
    fake_s3.reset_logs()
    with pytest.raises(HomeAssistantError) as err_s3:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_TIMER,
            {
                "timer": 2,
                "on_time": "14:00:00",
                "off_time": "18:00:00",
                "color_red": 50,
            },
            target={ATTR_ENTITY_ID: light_s3},
            blocking=True,
        )
    assert err_s3.value.translation_key == "unsupported_command"
    assert not fake_s3.written_commands
    await hass.config_entries.async_unload(entry_s3.entry_id)


async def test_set_boost_schedule_service_enable_disable_and_errors(
    hass: HomeAssistant,
) -> None:
    """Test set_boost_schedule enables/disables slots across Pro v3, Pro v1, and Pro B+."""
    entry, fake, light_id = await _setup_for_services(hass, ProductType.PRO_V3)
    mac = dr.format_mac(TEST_MAC)
    reg = er.async_get(hass)
    b1_sw = reg.async_get_entity_id(SWITCH_DOMAIN, DOMAIN, f"{mac}_boost1")
    b2_sw = reg.async_get_entity_id(SWITCH_DOMAIN, DOMAIN, f"{mac}_boost2")
    b1_start = reg.async_get_entity_id(TIME_DOMAIN, DOMAIN, f"{mac}_boost1_start")
    b1_dur = reg.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, f"{mac}_boost1_duration")
    b2_start = reg.async_get_entity_id(TIME_DOMAIN, DOMAIN, f"{mac}_boost2_start")
    assert b1_sw is not None
    assert b2_sw is not None
    assert b1_start is not None
    assert b1_dur is not None
    assert b2_start is not None

    with patch_fake_devices(fake):
        # Enable Boost slot 1
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_BOOST_SCHEDULE,
            {
                "slot": 1,
                "start_time": "12:15:00",
                "duration_minutes": 45,
            },
            target={ATTR_ENTITY_ID: light_id},
            blocking=True,
        )
        assert "BoostTime:1215_45" in fake.written_commands
        assert hass.states.get(b1_sw).state == STATE_ON  # type: ignore[union-attr]
        assert hass.states.get(b1_start).state == "12:15:00"  # type: ignore[union-attr]
        assert hass.states.get(b1_dur).state == "45.0"  # type: ignore[union-attr]

        # Enable Boost slot 2
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_BOOST_SCHEDULE,
            {
                "slot": 2,
                "start_time": "16:30:00",
                "duration_minutes": 30,
            },
            target={ATTR_ENTITY_ID: light_id},
            blocking=True,
        )
        assert "BoostTime2:1630_30" in fake.written_commands
        assert hass.states.get(b2_sw).state == STATE_ON  # type: ignore[union-attr]
        assert hass.states.get(b2_start).state == "16:30:00"  # type: ignore[union-attr]

        # Disable slot 1 via enabled=False -> BoostOff1, switch off, draft stays visible
        fake.reset_logs()
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_BOOST_SCHEDULE,
            {
                "slot": 1,
                "enabled": False,
            },
            target={ATTR_ENTITY_ID: light_id},
            blocking=True,
        )
        assert "BoostOff1" in fake.written_commands
        assert hass.states.get(b1_sw).state == STATE_OFF  # type: ignore[union-attr]
        assert hass.states.get(b1_start).state == "12:15:00"  # type: ignore[union-attr]

        # Disable slot 2 via duration_minutes=0 -> BoostOff2, switch off, draft stays visible
        fake.reset_logs()
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_BOOST_SCHEDULE,
            {
                "slot": 2,
                "duration_minutes": 0,
            },
            target={ATTR_ENTITY_ID: light_id},
            blocking=True,
        )
        assert "BoostOff2" in fake.written_commands
        assert hass.states.get(b2_sw).state == STATE_OFF  # type: ignore[union-attr]
        assert hass.states.get(b2_start).state == "16:30:00"  # type: ignore[union-attr]

    # Missing start_time/duration when enabled=True raises ServiceValidationError
    with pytest.raises(ServiceValidationError) as err_missing:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_BOOST_SCHEDULE,
            {"slot": 1, "enabled": True},
            target={ATTR_ENTITY_ID: light_id},
            blocking=True,
        )
    assert err_missing.value.translation_key == "boost_schedule_missing_fields"
    await hass.config_entries.async_unload(entry.entry_id)

    # Pro v1 uses BoostTime:0000_001 to disable slot 1 and rejects slot 2
    entry_v1, fake_v1, light_v1 = await _setup_for_services(hass, ProductType.PRO_V1)
    with patch_fake_devices(fake_v1):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_BOOST_SCHEDULE,
            {"slot": 1, "start_time": "12:00:00", "duration_minutes": 20},
            target={ATTR_ENTITY_ID: light_v1},
            blocking=True,
        )
        assert "BoostTime:1200_20" in fake_v1.written_commands

        fake_v1.reset_logs()
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_BOOST_SCHEDULE,
            {"slot": 1, "enabled": False},
            target={ATTR_ENTITY_ID: light_v1},
            blocking=True,
        )
        assert "BoostTime:0000_001" in fake_v1.written_commands

        with pytest.raises(HomeAssistantError) as err_slot2:
            await hass.services.async_call(
                DOMAIN,
                SERVICE_SET_BOOST_SCHEDULE,
                {"slot": 2, "start_time": "15:00:00", "duration_minutes": 20},
                target={ATTR_ENTITY_ID: light_v1},
                blocking=True,
            )
        assert err_slot2.value.translation_key == "unsupported_command"
    await hass.config_entries.async_unload(entry_v1.entry_id)

    # Pro B+ has no Boost -> raises unsupported_command
    entry_bp, _, light_bp = await _setup_for_services(hass, ProductType.PRO_B_PLUS)
    with pytest.raises(HomeAssistantError) as err_bp:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_BOOST_SCHEDULE,
            {"slot": 1, "start_time": "12:00:00", "duration_minutes": 30},
            target={ATTR_ENTITY_ID: light_bp},
            blocking=True,
        )
    assert err_bp.value.translation_key == "unsupported_command"
    await hass.config_entries.async_unload(entry_bp.entry_id)


async def test_send_raw_command_service_success_and_busy(
    hass: HomeAssistant,
) -> None:
    """Test send_raw_command returns decoded reply and translates DeviceBusyError."""
    entry, fake, light_id = await _setup_for_services(hass, ProductType.PRO_V3)

    with patch_fake_devices(fake):
        response = await hass.services.async_call(
            DOMAIN,
            SERVICE_SEND_RAW_COMMAND,
            {"command": "version"},
            target={ATTR_ENTITY_ID: light_id},
            blocking=True,
            return_response=True,
        )
        assert response == {light_id: {"reply": "VER:3.0.0_c2"}}

        # Also works without return_response=True (SupportsResponse.OPTIONAL)
        no_resp = await hass.services.async_call(
            DOMAIN,
            SERVICE_SEND_RAW_COMMAND,
            {"command": "powerstatus"},
            target={ATTR_ENTITY_ID: light_id},
            blocking=True,
            return_response=False,
        )
        assert no_resp is None

        # Disconnect and simulate another client holding the BLE connection
        await entry.runtime_data.client.disconnect()
        fake.occupied_by_other_client = True
        with pytest.raises(HomeAssistantError) as err_busy:
            await hass.services.async_call(
                DOMAIN,
                SERVICE_SEND_RAW_COMMAND,
                {"command": "powerstatus"},
                target={ATTR_ENTITY_ID: light_id},
                blocking=True,
                return_response=True,
            )
        assert err_busy.value.translation_domain == DOMAIN
        assert err_busy.value.translation_key == "device_busy"

    await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    "forbidden_cmd",
    [
        "OTA:START:1024",
        "ota:finish",
        "OTA:ABORT",
        "PCutOff",
        "pcut_anything",
        "TOffAll",
        "toffall",
        "SCH:RESET",
        "sch:reset:1",
        "A100_OTA:START",
        "A1_PCutOff",
        "R5_TOffAll",
        "A100OTA:START",
        "XPCutOff",
    ],
)
async def test_send_raw_command_refuses_forbidden_commands_without_ble(
    hass: HomeAssistant,
    forbidden_cmd: str,
) -> None:
    """Hard Rule 2: send_raw_command MUST refuse OTA/PCut/factory reset without touching BLE."""
    entry, fake, light_id = await _setup_for_services(hass, ProductType.PRO_V3)
    fake.reset_logs()
    connections_before = fake.connection_count

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SEND_RAW_COMMAND,
            {"command": forbidden_cmd},
            target={ATTR_ENTITY_ID: light_id},
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "forbidden_command"
    # Guaranteed zero BLE activity
    assert fake.connection_count == connections_before
    assert not fake.command_log

    await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("invalid_cmd", ["", "   ", "ON\nOFF", "hello\u00e9"])
async def test_send_raw_command_rejects_invalid_commands_without_ble(
    hass: HomeAssistant,
    invalid_cmd: str,
) -> None:
    """Verify empty, control-char, or non-ASCII raw commands fail validation before BLE."""
    entry, fake, light_id = await _setup_for_services(hass, ProductType.PRO_V3)
    fake.reset_logs()
    connections_before = fake.connection_count

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SEND_RAW_COMMAND,
            {"command": invalid_cmd},
            target={ATTR_ENTITY_ID: light_id},
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "invalid_raw_command"
    assert fake.connection_count == connections_before
    assert not fake.command_log

    await hass.config_entries.async_unload(entry.entry_id)


async def test_set_timer_partial_color_reads_before_writing_and_refuses_unknown(
    hass: HomeAssistant,
) -> None:
    """Partial Timer 2 color must query the light when state is None and never fill 100%."""
    fake = FakeTwinstarDevice(
        "pro_v3",
        address=TEST_MAC,
        unanswered_queries={"colorvalues", "timer2color"},
    )
    fake.red, fake.green, fake.blue, fake.white = 30, 40, 50, 60
    entry, fake, light_id = await _setup_for_services(hass, ProductType.PRO_V3, fake=fake)

    with patch_fake_devices(fake):
        # Still unanswered -> raises state_unknown without writing TOn2 or T2C
        fake.reset_logs()
        with pytest.raises(HomeAssistantError) as err:
            await hass.services.async_call(
                DOMAIN,
                SERVICE_SET_TIMER,
                {
                    "timer": 2,
                    "on_time": "14:00:00",
                    "off_time": "20:00:00",
                    "color_red": 20,
                },
                target={ATTR_ENTITY_ID: light_id},
                blocking=True,
            )
        assert err.value.translation_key == "state_unknown"
        assert not any(cmd.startswith(("TOn2:", "T2C:")) for cmd in fake.written_commands)

        # Full 4-channel color call succeeds even when previous color state is None
        fake.reset_logs()
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_TIMER,
            {
                "timer": 2,
                "on_time": "14:00:00",
                "off_time": "20:00:00",
                "color_red": 10,
                "color_green": 20,
                "color_blue": 30,
                "color_white": 40,
            },
            target={ATTR_ENTITY_ID: light_id},
            blocking=True,
        )
        assert "TOn2:1400_2000_0_0" in fake.written_commands
        assert "T2C:ON:010:020:030:040" in fake.written_commands

        # Reset readback to None, let timer2color stay silent, let colorvalues answer ->
        # partial update reads colorvalues and uses real channels (30/40/50/60), not 100s
        entry.runtime_data.data = entry.runtime_data.data.__class__()
        fake.unanswered_queries.discard("colorvalues")
        fake.reset_logs()
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_TIMER,
            {
                "timer": 2,
                "on_time": "15:00:00",
                "off_time": "21:00:00",
                "color_red": 25,
            },
            target={ATTR_ENTITY_ID: light_id},
            blocking=True,
        )
        assert "T2C:ON:025:040:050:060" in fake.written_commands

        # If timer2color answers as enabled, partial update preserves the read Timer 2 color
        entry.runtime_data.data = entry.runtime_data.data.__class__()
        fake.unanswered_queries.clear()
        fake.reset_logs()
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_TIMER,
            {
                "timer": 2,
                "on_time": "15:00:00",
                "off_time": "21:00:00",
                "color_blue": 95,
            },
            target={ATTR_ENTITY_ID: light_id},
            blocking=True,
        )
        assert "T2C:ON:025:040:095:060" in fake.written_commands

    await hass.config_entries.async_unload(entry.entry_id)


async def test_send_raw_command_requires_admin_user(
    hass: HomeAssistant,
) -> None:
    """send_raw_command must reject non-admin and unknown users before touching BLE."""
    entry, fake, light_id = await _setup_for_services(hass, ProductType.PRO_V3)
    admin_user = await hass.auth.async_create_user("Admin User", group_ids=[GROUP_ID_ADMIN])
    regular_user = await hass.auth.async_create_user("Regular User", group_ids=[GROUP_ID_USER])

    with patch_fake_devices(fake):
        # Non-admin user is rejected with Unauthorized without touching BLE
        fake.reset_logs()
        connections_before = fake.connection_count
        with pytest.raises(Unauthorized):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_SEND_RAW_COMMAND,
                {"command": "version"},
                target={ATTR_ENTITY_ID: light_id},
                blocking=True,
                return_response=True,
                context=Context(user_id=regular_user.id),
            )
        assert fake.connection_count == connections_before
        assert not fake.command_log

        # Unknown user ID is rejected with UnknownUser without touching BLE
        with pytest.raises(UnknownUser):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_SEND_RAW_COMMAND,
                {"command": "version"},
                target={ATTR_ENTITY_ID: light_id},
                blocking=True,
                return_response=True,
                context=Context(user_id="missing-user-id"),
            )
        assert fake.connection_count == connections_before
        assert not fake.command_log

        # Admin user succeeds
        resp = await hass.services.async_call(
            DOMAIN,
            SERVICE_SEND_RAW_COMMAND,
            {"command": "version"},
            target={ATTR_ENTITY_ID: light_id},
            blocking=True,
            return_response=True,
            context=Context(user_id=admin_user.id),
        )
        assert resp == {light_id: {"reply": "VER:3.0.0_c2"}}

    await hass.config_entries.async_unload(entry.entry_id)
