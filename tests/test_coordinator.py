"""Tests for TwinstarCoordinator, TwinstarEntity, and integration setup/unload."""

from __future__ import annotations

import logging
from datetime import datetime, time, timedelta
from unittest.mock import patch

import pytest
from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info_bleak

from custom_components.twinstar_light.const import (
    CONF_ADDRESS,
    CONF_FIRMWARE,
    CONF_IDLE_DISCONNECT,
    CONF_MODEL,
    CONF_MODEL_OVERRIDE,
    CONF_NAME,
    CONF_POLL_INTERVAL,
    DOMAIN,
    MANUFACTURER,
)
from custom_components.twinstar_light.coordinator import (
    TwinstarCoordinator,
    merge_light_state,
)
from custom_components.twinstar_light.entity import TwinstarEntity
from custom_components.twinstar_light.protocol import (
    ColorChannels,
    LightState,
    ProductType,
    TwinstarConnectionError,
    UnsupportedCommandError,
)
from tests.conftest import TEST_MAC, make_service_info, patch_fake_devices
from tests.fake_twinstar import FakeTwinstarDevice

pytestmark = pytest.mark.usefixtures("enable_bluetooth", "fast_twinstar_client")


async def test_setup_entry_initial_poll_and_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_twinstar: FakeTwinstarDevice,
) -> None:
    """Test async_setup_entry polls state, disconnects cleanly, and unloads cleanly."""
    mock_config_entry.add_to_hass(hass)
    inject_bluetooth_service_info_bleak(hass, make_service_info(fake_twinstar, rssi=-58))

    with (
        patch("custom_components.twinstar_light.PLATFORMS", ()),
        patch_fake_devices(fake_twinstar),
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    coordinator = mock_config_entry.runtime_data
    assert isinstance(coordinator, TwinstarCoordinator)
    assert coordinator.data.power is False
    assert coordinator.data.brightness == 100
    assert coordinator.data.channels == ColorChannels(100, 100, 100, 100)
    assert coordinator.data.firmware is not None
    assert coordinator.data.firmware.raw == "VER:3.0.0_c2"
    assert coordinator.rssi == -58
    assert coordinator.device_available is True
    assert "timer2color" in coordinator.client.unsupported_queries
    # Poll must disconnect immediately after reading state.
    assert not fake_twinstar.is_connected
    assert fake_twinstar.disconnection_count == 1

    # Unload cleans up callbacks and disconnects cleanly.
    with patch("custom_components.twinstar_light.PLATFORMS", ()):
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


async def test_metadata_refresh_daily_and_clock_sync(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_twinstar: FakeTwinstarDevice,
) -> None:
    """Test metadata is fetched on first poll and after 24h, and drifting clock is synced."""
    mock_config_entry.add_to_hass(hass)
    fake_twinstar.username = "ReefTank"
    base_time = datetime(2026, 12, 22, 12, 0, 0, tzinfo=dt_util.DEFAULT_TIME_ZONE)
    # Drift > 60s on first poll
    fake_twinstar.clock = datetime(2026, 12, 22, 11, 55, 0)
    inject_bluetooth_service_info_bleak(hass, make_service_info(fake_twinstar))

    coordinator = TwinstarCoordinator(hass, mock_config_entry)
    try:
        with (
            patch_fake_devices(fake_twinstar),
            patch("homeassistant.util.dt.now", return_value=base_time),
        ):
            await coordinator.async_refresh()

        assert coordinator.data.firmware is not None
        assert coordinator.data.firmware.raw == "VER:3.0.0_c2"
        assert coordinator.data.username == "ReefTank"
        assert "version" in fake_twinstar.written_commands
        assert "username" in fake_twinstar.written_commands
        # Clock was synced to 12:00:00
        assert fake_twinstar.clock == datetime(2026, 12, 22, 12, 0, 0)

        # Second poll 5 minutes later (drift 30s <= 60s): no metadata queries, no clock write
        fake_twinstar.reset_logs()
        fake_twinstar.clock = datetime(2026, 12, 22, 12, 4, 30)
        later_5m = base_time + timedelta(minutes=5)
        with (
            patch_fake_devices(fake_twinstar),
            patch("homeassistant.util.dt.now", return_value=later_5m),
        ):
            await coordinator.async_refresh()

        assert "username" not in fake_twinstar.written_commands
        # Preserved metadata from first poll
        assert coordinator.data.username == "ReefTank"
        assert coordinator.data.firmware is not None
        # Clock drift was <= 60s so clock was NOT overwritten
        assert fake_twinstar.clock == datetime(2026, 12, 22, 12, 4, 30)

        # Third poll 24 hours later: metadata refreshed again
        fake_twinstar.reset_logs()
        fake_twinstar.username = "Planted90"
        later_24h = base_time + timedelta(hours=24)
        with (
            patch_fake_devices(fake_twinstar),
            patch("homeassistant.util.dt.now", return_value=later_24h),
        ):
            await coordinator.async_refresh()

        assert "version" in fake_twinstar.written_commands
        assert "username" in fake_twinstar.written_commands
        assert coordinator.data.username == "Planted90"
    finally:
        await coordinator.async_shutdown()


async def test_busy_poll_warning_once_then_debug_and_reset(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_twinstar: FakeTwinstarDevice,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test busy poll logs WARNING once, DEBUG on repeats, and resets after success."""
    mock_config_entry.add_to_hass(hass)
    inject_bluetooth_service_info_bleak(hass, make_service_info(fake_twinstar))
    coordinator = TwinstarCoordinator(hass, mock_config_entry)

    try:
        # Initial poll succeeds
        with patch_fake_devices(fake_twinstar):
            await coordinator.async_refresh()
        initial_state = coordinator.data
        assert initial_state is not None
        assert coordinator.last_poll_busy is False

        # Now official app connects to the light -> light is busy
        fake_twinstar.occupied_by_other_client = True
        caplog.set_level(logging.DEBUG, logger="custom_components.twinstar_light.coordinator")
        caplog.clear()

        with patch_fake_devices(fake_twinstar):
            await coordinator.async_refresh()
        assert coordinator.last_poll_busy is True
        assert coordinator.data == initial_state
        warnings_after_first = [
            rec for rec in caplog.records if rec.levelno == logging.WARNING
        ]
        assert len(warnings_after_first) == 1

        # Second consecutive busy poll -> DEBUG only, no new WARNING
        caplog.clear()
        with patch_fake_devices(fake_twinstar):
            await coordinator.async_refresh()
        assert coordinator.last_poll_busy is True
        assert not [rec for rec in caplog.records if rec.levelno == logging.WARNING]
        assert any(rec.levelno == logging.DEBUG for rec in caplog.records)

        # Official app disconnects -> poll succeeds and resets warning latch
        fake_twinstar.occupied_by_other_client = False
        caplog.clear()
        with patch_fake_devices(fake_twinstar):
            await coordinator.async_refresh()
        assert coordinator.last_poll_busy is False

        # Later busy event logs WARNING once again
        fake_twinstar.occupied_by_other_client = True
        caplog.clear()
        with patch_fake_devices(fake_twinstar):
            await coordinator.async_refresh()
        warnings_again = [rec for rec in caplog.records if rec.levelno == logging.WARNING]
        assert len(warnings_again) == 1
    finally:
        await coordinator.async_shutdown()


async def test_initial_refresh_busy_and_generic_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_twinstar: FakeTwinstarDevice,
) -> None:
    """Test initial refresh busy fails with UpdateFailed (ConfigEntryNotReady) and generic errors fail."""
    mock_config_entry.add_to_hass(hass)
    fake_twinstar.occupied_by_other_client = True
    inject_bluetooth_service_info_bleak(hass, make_service_info(fake_twinstar))

    coordinator = TwinstarCoordinator(hass, mock_config_entry)
    try:
        with (
            patch_fake_devices(fake_twinstar),
            pytest.raises(UpdateFailed),
        ):
            await coordinator._async_update_data()

        with (
            patch.object(
                coordinator.client,
                "poll_state",
                side_effect=TwinstarConnectionError("read failure"),
            ),
            pytest.raises(UpdateFailed),
        ):
            await coordinator._async_update_data()
    finally:
        await coordinator.async_shutdown()


async def test_availability_never_flaps_while_ha_connected(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_twinstar: FakeTwinstarDevice,
) -> None:
    """Test SPEC section 4 availability rule: unavailable only when BT unavailable AND not connected."""
    mock_config_entry.add_to_hass(hass)
    info = make_service_info(fake_twinstar, rssi=-65)
    inject_bluetooth_service_info_bleak(hass, info)

    coordinator = TwinstarCoordinator(hass, mock_config_entry)
    entity = TwinstarEntity(coordinator)
    listener_calls = 0

    def _on_update() -> None:
        nonlocal listener_calls
        listener_calls += 1

    unsub = coordinator.async_add_listener(_on_update)
    try:
        assert coordinator.device_available is True
        assert entity.available is True
        assert coordinator.rssi == -65

        # New advertisement updates RSSI and notifies listeners
        new_info = make_service_info(fake_twinstar, rssi=-52)
        coordinator._async_handle_bluetooth_event(new_info, bluetooth.BluetoothChange.ADVERTISEMENT)
        assert coordinator.rssi == -52
        assert listener_calls >= 1

        # Simulate HA holding an active BLE connection (e.g. during idle window after command)
        with patch_fake_devices(fake_twinstar):
            await coordinator.async_set_power(True, brightness=80)
        assert coordinator.client.is_connected is True

        # Bluetooth stack reports unavailable while HA holds the connection -> MUST stay available
        # both during the connection and immediately after idle disconnect closes it!
        prev_calls = listener_calls
        coordinator._async_handle_unavailable(new_info)
        assert coordinator.device_available is True
        assert entity.available is True
        assert listener_calls == prev_calls

        # Closing HA's own connection does not flap to unavailable from that earlier callback
        await coordinator.client.disconnect()
        assert coordinator.client.is_connected is False
        assert coordinator.device_available is True
        assert entity.available is True

        # Now Bluetooth stack marks unavailable while HA is disconnected -> becomes unavailable!
        coordinator._async_handle_unavailable(new_info)
        assert coordinator.device_available is False
        assert entity.available is False
        assert listener_calls > prev_calls

        # Advertisement returns -> available again
        coordinator._async_handle_bluetooth_event(new_info, bluetooth.BluetoothChange.ADVERTISEMENT)
        assert coordinator.device_available is True
        assert entity.available is True
    finally:
        unsub()
        await coordinator.async_shutdown()


async def test_execute_commands_and_error_translation(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    fake_twinstar: FakeTwinstarDevice,
) -> None:
    """Test all coordinator command helpers push readback state and translate errors."""
    mock_config_entry.add_to_hass(hass)
    fake_twinstar.unanswered_queries.discard("timer2color")
    inject_bluetooth_service_info_bleak(hass, make_service_info(fake_twinstar))

    coordinator = TwinstarCoordinator(hass, mock_config_entry)
    try:
        with patch_fake_devices(fake_twinstar):
            await coordinator.async_refresh()

            # Power + brightness
            await coordinator.async_set_power(True, brightness=60)
            assert coordinator.data.power is True
            assert coordinator.data.brightness == 60

            # Brightness only
            read_bri = await coordinator.async_set_brightness(45)
            assert read_bri == 45
            assert coordinator.data.brightness == 45

            # Channels
            await coordinator.async_set_channels(ColorChannels(80, 70, 60, 90))
            assert coordinator.data.channels == ColorChannels(80, 70, 60, 90)

            # Timer 2, Timer 2 color, Timer 1 (with restore guard), disable timers
            await coordinator.async_set_timer2(time(14, 0), time(20, 0), 15, 15)
            assert coordinator.data.timer2 is not None
            assert coordinator.data.timer2.enabled is True

            await coordinator.async_set_timer2_color(ColorChannels(50, 60, 70, 80))
            assert coordinator.data.timer2_color is not None
            assert coordinator.data.timer2_color.enabled is True

            await coordinator.async_set_timer1(time(8, 0), time(13, 0), 10, 10)
            assert coordinator.data.timer1 is not None
            assert coordinator.data.timer1.enabled is True
            assert coordinator.data.timer2 is not None
            assert coordinator.data.timer2.enabled is True

            await coordinator.async_disable_timer1()
            assert coordinator.data.timer1.enabled is False
            await coordinator.async_disable_timer2()
            assert coordinator.data.timer2.enabled is False
            await coordinator.async_set_timer2_color(None)
            assert coordinator.data.timer2_color is not None
            assert coordinator.data.timer2_color.enabled is False

            # Boost manual & scheduled
            await coordinator.async_set_boost_manual(True)
            assert coordinator.data.boost_manual_active is True
            await coordinator.async_set_boost_schedule(1, time(12, 0), 30)
            assert coordinator.data.boost1 is not None
            assert coordinator.data.boost1.enabled is True
            await coordinator.async_set_boost_schedule(2, time(16, 0), 45)
            assert coordinator.data.boost2 is not None
            assert coordinator.data.boost2.enabled is True
            await coordinator.async_disable_boost_schedule(1)
            assert coordinator.data.boost1.enabled is False
            await coordinator.async_disable_boost_schedule(2)
            assert coordinator.data.boost2.enabled is False

            # Sync clock
            target = datetime(2026, 12, 22, 18, 30, 0, tzinfo=dt_util.DEFAULT_TIME_ZONE)
            with patch("homeassistant.util.dt.now", return_value=target):
                synced = await coordinator.async_sync_clock()
            assert synced == datetime(2026, 12, 22, 18, 30, 0)
            assert coordinator.data.clock == datetime(2026, 12, 22, 18, 30, 0)

            # Raw command
            reply = await coordinator.async_send_raw_command("powerstatus")
            assert reply == "ON"

            # Forbidden command -> translated HomeAssistantError
            with pytest.raises(HomeAssistantError) as exc_forbidden:
                await coordinator.async_send_raw_command("OTA:START:123")
            assert exc_forbidden.value.translation_domain == DOMAIN
            assert exc_forbidden.value.translation_key == "forbidden_command"

            # Disconnect and occupy device -> DeviceBusyError -> translated HomeAssistantError
            await coordinator.client.disconnect()
            fake_twinstar.occupied_by_other_client = True
            with pytest.raises(HomeAssistantError) as exc_busy:
                await coordinator.async_set_power(False)
            assert exc_busy.value.translation_domain == DOMAIN
            assert exc_busy.value.translation_key == "device_busy"

        # UnsupportedCommandError -> translated HomeAssistantError
        with (
            patch.object(
                coordinator.client,
                "set_boost_manual",
                side_effect=UnsupportedCommandError("no boost"),
            ),
            pytest.raises(HomeAssistantError) as exc_unsup,
        ):
            await coordinator.async_set_boost_manual(True)
        assert exc_unsup.value.translation_key == "unsupported_command"

        # Generic TwinstarError -> translated HomeAssistantError
        with (
            patch.object(
                coordinator.client,
                "set_power",
                side_effect=TwinstarConnectionError("ble error"),
            ),
            pytest.raises(HomeAssistantError) as exc_failed,
        ):
            await coordinator.async_set_power(True)
        assert exc_failed.value.translation_key == "command_failed"
    finally:
        await coordinator.async_shutdown()


async def test_model_override_and_entity_device_info(
    hass: HomeAssistant,
    fake_twinstar: FakeTwinstarDevice,
) -> None:
    """Test model override option, invalid override fallback, and TwinstarEntity DeviceInfo."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=dr.format_mac(TEST_MAC),
        title="Twinstar Pro v3",
        data={
            CONF_ADDRESS: TEST_MAC,
            CONF_NAME: "Twinstar Pro v3",
            CONF_MODEL: ProductType.PRO_V3.value,
            CONF_FIRMWARE: "VER:3.0.0_c2",
        },
        options={
            CONF_MODEL_OVERRIDE: ProductType.STANDARD_V2.value,
            CONF_POLL_INTERVAL: 12,
            CONF_IDLE_DISCONNECT: 15,
        },
    )
    entry.add_to_hass(hass)
    inject_bluetooth_service_info_bleak(hass, make_service_info(fake_twinstar))

    coordinator = TwinstarCoordinator(hass, entry)
    try:
        assert coordinator.detected_product_type is ProductType.PRO_V3
        assert coordinator.capabilities.product_type is ProductType.STANDARD_V2
        assert coordinator.update_interval == timedelta(minutes=12)
        assert coordinator.client.idle_disconnect_seconds == 15.0

        entity = TwinstarEntity(coordinator)
        assert entity.has_entity_name is True
        info = entity.device_info
        assert info.identifiers == {(DOMAIN, dr.format_mac(TEST_MAC))}
        assert info.connections == {(dr.CONNECTION_BLUETOOTH, dr.format_mac(TEST_MAC))}
        assert info.manufacturer == MANUFACTURER
        assert info.model == "LightControl Standard v2"
        assert info.name == "Twinstar Pro v3"
        assert info.sw_version == "VER:3.0.0_c2"
    finally:
        await coordinator.async_shutdown()

    # Invalid stored model and invalid override gracefully fall back to name detection
    bad_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=dr.format_mac(TEST_MAC),
        title="Twinstar Pro v4",
        data={
            CONF_ADDRESS: TEST_MAC,
            CONF_MODEL: "unknown_model",
        },
        options={CONF_MODEL_OVERRIDE: "not_a_real_model"},
    )
    bad_entry.add_to_hass(hass)
    bad_coord = TwinstarCoordinator(hass, bad_entry)
    try:
        assert bad_coord.detected_product_type is ProductType.PRO_V4
        assert bad_coord.capabilities.product_type is ProductType.PRO_V4
        assert bad_coord.firmware_raw is None
        with patch_fake_devices(fake_twinstar):
            await bad_coord.async_refresh()
        assert bad_coord.firmware_raw == "VER:3.0.0_c2"
    finally:
        await bad_coord.async_shutdown()


def test_merge_light_state_helpers() -> None:
    """Test merge_light_state edge cases."""
    patch_state = LightState(power=True, brightness=50)
    assert merge_light_state(None, patch_state) == patch_state

    base = LightState(power=False, brightness=100)
    assert merge_light_state(base, LightState()) == base
    merged = merge_light_state(base, LightState(power=True))
    assert merged.power is True
    assert merged.brightness == 100
