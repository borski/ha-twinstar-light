"""Tests for Twinstar LightControl diagnostics and MAC address redaction."""

from __future__ import annotations

import json

import pytest
from homeassistant.components.diagnostics import REDACTED
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info_bleak

from custom_components.twinstar_light.const import (
    CONF_ADDRESS,
    CONF_MODEL,
    CONF_MODEL_OVERRIDE,
    CONF_NAME,
    DOMAIN,
)
from custom_components.twinstar_light.coordinator import TwinstarCoordinator
from custom_components.twinstar_light.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.twinstar_light.protocol import ProductType
from tests.conftest import TEST_MAC, make_service_info, patch_fake_devices
from tests.fake_twinstar import FakeTwinstarDevice

pytestmark = pytest.mark.usefixtures("enable_bluetooth", "fast_twinstar_client")


async def test_diagnostics_redacts_mac_and_preserves_state(
    hass: HomeAssistant,
    fake_twinstar: FakeTwinstarDevice,
) -> None:
    """Test diagnostics redacts MAC everywhere while preserving state, capabilities, and RSSI."""
    # Intentionally include the MAC in title to verify substring scrubbing too.
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=dr.format_mac(TEST_MAC),
        title=f"Twinstar ({TEST_MAC})",
        data={
            CONF_ADDRESS: TEST_MAC,
            CONF_NAME: "Twinstar Pro v3",
            CONF_MODEL: ProductType.PRO_V3.value,
        },
        options={CONF_MODEL_OVERRIDE: ProductType.PRO_V3.value},
    )
    entry.add_to_hass(hass)
    inject_bluetooth_service_info_bleak(hass, make_service_info(fake_twinstar, rssi=-61))

    coordinator = TwinstarCoordinator(hass, entry)
    entry.runtime_data = coordinator
    try:
        with patch_fake_devices(fake_twinstar):
            await coordinator.async_refresh()

        diag = await async_get_config_entry_diagnostics(hass, entry)
        serialized = json.dumps(diag)

        # MAC must never appear in any format anywhere in diagnostics output.
        assert TEST_MAC.lower() not in serialized.lower()
        assert TEST_MAC.replace(":", "").lower() not in serialized.lower()

        assert diag["config_entry"]["unique_id"] == REDACTED
        assert diag["config_entry"]["data"][CONF_ADDRESS] == REDACTED
        assert diag["config_entry"]["title"] == REDACTED
        assert diag["device"]["address"] == REDACTED
        assert diag["device"]["formatted_mac"] == REDACTED
        assert diag["bluetooth"]["address"] == REDACTED
        assert diag["bluetooth"]["source"] == REDACTED

        # Non-sensitive diagnostic metadata is preserved.
        assert diag["capabilities"]["detected_model"] == ProductType.PRO_V3.value
        assert diag["capabilities"]["effective_model"] == ProductType.PRO_V3.value
        assert diag["capabilities"]["flags"]["has_rgbw"] is True
        assert diag["device"]["available"] is True
        assert diag["device"]["connected"] is False
        assert diag["device"]["rssi"] == -61
        assert "timer2color" in diag["device"]["unsupported_queries"]
        assert diag["state"]["power"] is False
        assert diag["state"]["brightness"] == 100
        assert diag["state"]["firmware"]["raw"] == "VER:3.0.0_c2"
    finally:
        await coordinator.async_shutdown()


async def test_diagnostics_handles_missing_state_and_service_info(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test diagnostics succeeds cleanly before first poll or advertisement."""
    mock_config_entry.add_to_hass(hass)
    coordinator = TwinstarCoordinator(hass, mock_config_entry)
    mock_config_entry.runtime_data = coordinator
    try:
        diag = await async_get_config_entry_diagnostics(hass, mock_config_entry)
        serialized = json.dumps(diag)
        assert TEST_MAC.lower() not in serialized.lower()
        assert diag["bluetooth"] is None
        assert diag["state"] is None
    finally:
        await coordinator.async_shutdown()
