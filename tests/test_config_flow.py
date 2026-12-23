"""Tests for the Twinstar LightControl config flow and options flow (100% coverage)."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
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
    DEFAULT_IDLE_DISCONNECT,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    MODEL_OVERRIDE_AUTO,
)
from custom_components.twinstar_light.protocol import (
    ProductType,
    TwinstarConnectionError,
)
from tests.conftest import (
    TEST_MAC,
    TEST_MAC_2,
    make_non_twinstar_service_info,
    make_service_info,
    patch_fake_devices,
)
from tests.fake_twinstar import FakeTwinstarDevice

pytestmark = pytest.mark.usefixtures("enable_bluetooth", "fast_twinstar_client")


@pytest.fixture(autouse=True)
def _mock_setup_entry() -> AsyncMock:
    """Prevent full entry setup during config flow unit tests."""
    with patch(
        "custom_components.twinstar_light.async_setup_entry",
        return_value=True,
    ) as mock_setup:
        yield mock_setup


async def test_bluetooth_discovery_success(hass: HomeAssistant) -> None:
    """Test Bluetooth discovery connects, probes model/firmware, confirms, and creates entry."""
    fake = FakeTwinstarDevice("pro_v3", address=TEST_MAC)
    info = make_service_info(fake)

    with patch_fake_devices(fake):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_BLUETOOTH},
            data=info,
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bluetooth_confirm"
    assert result["errors"] == {}
    assert result["description_placeholders"] == {
        "name": "Twinstar Pro v3",
        "address": TEST_MAC,
        "model": "LightControl Pro v3",
        "firmware": "VER:3.0.0_c2",
    }
    assert not fake.is_connected

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={},
    )
    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "Twinstar Pro v3"
    assert result2["data"] == {
        CONF_ADDRESS: TEST_MAC,
        CONF_NAME: "Twinstar Pro v3",
        CONF_MODEL: ProductType.PRO_V3.value,
        CONF_FIRMWARE: "VER:3.0.0_c2",
    }
    assert result2["result"].unique_id == dr.format_mac(TEST_MAC)


async def test_bluetooth_discovery_refines_bline_firmware(hass: HomeAssistant) -> None:
    """Test firmware BLINE tag refines model to Pro B+ during discovery probe."""
    fake = FakeTwinstarDevice(
        "pro_b_plus",
        address=TEST_MAC,
        name="Twinstar Pro v3",
        firmware_version="VER:3.0.0_BLINE_c2",
    )
    info = make_service_info(fake)

    with patch_fake_devices(fake):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_BLUETOOTH},
            data=info,
        )

    assert result["type"] is FlowResultType.FORM
    assert result["description_placeholders"]["model"] == "LightControl Pro B+"

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={},
    )
    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["data"][CONF_MODEL] == ProductType.PRO_B_PLUS.value


async def test_bluetooth_discovery_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test Bluetooth discovery aborts when device MAC is already configured."""
    mock_config_entry.add_to_hass(hass)
    fake = FakeTwinstarDevice("pro_v3", address=TEST_MAC)
    info = make_service_info(fake)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_BLUETOOTH},
        data=info,
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_bluetooth_discovery_wrong_device(hass: HomeAssistant) -> None:
    """Test Bluetooth discovery aborts when device lacks Twinstar GATT service 0x0180."""
    fake = FakeTwinstarDevice("pro_v3", address=TEST_MAC, wrong_device="missing_service")
    info = make_service_info(fake)

    with patch_fake_devices(fake):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_BLUETOOTH},
            data=info,
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_twinstar_device"


async def test_bluetooth_discovery_busy_then_retry_paths(hass: HomeAssistant) -> None:
    """Test busy error during discovery and all retry outcomes on confirm submit."""
    fake = FakeTwinstarDevice(
        "pro_v3",
        address=TEST_MAC,
        occupied_by_other_client=True,
    )
    info = make_service_info(fake)

    with patch_fake_devices(fake):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_BLUETOOTH},
            data=info,
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bluetooth_confirm"
    assert result["errors"] == {"base": "device_busy"}
    assert result["description_placeholders"]["firmware"] == "Unknown"

    # Retry while still busy (falls back to discovery_info.device since BT cache empty)
    with patch_fake_devices(fake):
        result_still_busy = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={},
        )
    assert result_still_busy["type"] is FlowResultType.FORM
    assert result_still_busy["errors"] == {"base": "device_busy"}

    # Retry when probe encounters generic TwinstarError
    with patch(
        "custom_components.twinstar_light.config_flow._async_probe_device",
        side_effect=TwinstarConnectionError("gatt read failed"),
    ):
        result_conn_err = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={},
        )
    assert result_conn_err["type"] is FlowResultType.FORM
    assert result_conn_err["errors"] == {"base": "cannot_connect"}

    # Retry when Bluetooth stack has no device and discovery_info is absent
    flow_handler = hass.config_entries.flow._progress[result["flow_id"]]
    saved_info = flow_handler._discovery_info
    flow_handler._discovery_info = None
    result_no_ble = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={},
    )
    assert result_no_ble["type"] is FlowResultType.FORM
    assert result_no_ble["errors"] == {"base": "device_busy"}
    flow_handler._discovery_info = saved_info

    # Now free the controller and inject live advertisement so retry succeeds
    fake.occupied_by_other_client = False
    with patch_fake_devices(fake):
        inject_bluetooth_service_info_bleak(hass, make_service_info(fake))
        result_ok = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={},
        )
        await hass.async_block_till_done()
    assert result_ok["type"] is FlowResultType.CREATE_ENTRY
    assert result_ok["data"][CONF_FIRMWARE] == "VER:3.0.0_c2"


async def test_bluetooth_discovery_cannot_connect_then_wrong_device_on_retry(
    hass: HomeAssistant,
) -> None:
    """Test non-busy TwinstarError on discovery followed by NotTwinstarDeviceError on retry."""
    fake = FakeTwinstarDevice("pro_v3", address=TEST_MAC, wrong_device="missing_dead")
    info = make_service_info(fake)

    with patch(
        "custom_components.twinstar_light.config_flow._async_probe_device",
        side_effect=TwinstarConnectionError("transient read error"),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_BLUETOOTH},
            data=info,
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bluetooth_confirm"
    assert result["errors"] == {"base": "cannot_connect"}

    with patch_fake_devices(fake):
        result_abort = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={},
        )
    assert result_abort["type"] is FlowResultType.ABORT
    assert result_abort["reason"] == "not_twinstar_device"


async def test_user_flow_no_devices_found(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test user flow aborts with core no_devices_found when only non-Twinstar or configured exist."""
    mock_config_entry.add_to_hass(hass)
    inject_bluetooth_service_info_bleak(hass, make_non_twinstar_service_info())
    configured_fake = FakeTwinstarDevice("pro_v3", address=TEST_MAC)
    inject_bluetooth_service_info_bleak(hass, make_service_info(configured_fake))

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_USER},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"
    assert result["translation_domain"] == HOMEASSISTANT_DOMAIN


async def test_user_flow_success_and_retries(hass: HomeAssistant) -> None:
    """Test user flow lists Twinstar devices, handles busy/cannot_connect, and creates entry."""
    fake = FakeTwinstarDevice("standard_v3", address=TEST_MAC, occupied_by_other_client=True)
    with patch_fake_devices(fake):
        inject_bluetooth_service_info_bleak(hass, make_non_twinstar_service_info())
        inject_bluetooth_service_info_bleak(hass, make_service_info(fake))
        await hass.async_block_till_done()

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_USER},
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"

        # Busy attempt
        result_busy = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_ADDRESS: TEST_MAC},
        )
        assert result_busy["type"] is FlowResultType.FORM
        assert result_busy["step_id"] == "user"
        assert result_busy["errors"] == {"base": "device_busy"}

        # Generic connection error
        with patch(
            "custom_components.twinstar_light.config_flow._async_probe_device",
            side_effect=TwinstarConnectionError("ble error"),
        ):
            result_err = await hass.config_entries.flow.async_configure(
                result["flow_id"],
                user_input={CONF_ADDRESS: TEST_MAC},
            )
        assert result_err["type"] is FlowResultType.FORM
        assert result_err["step_id"] == "user"
        assert result_err["errors"] == {"base": "cannot_connect"}

        # Free device -> proceeds to confirmation step -> creates entry
        fake.occupied_by_other_client = False
        result_confirm = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_ADDRESS: TEST_MAC},
        )
        assert result_confirm["type"] is FlowResultType.FORM
        assert result_confirm["step_id"] == "bluetooth_confirm"
        assert result_confirm["description_placeholders"]["model"] == "LightControl Standard v3"

        result_done = await hass.config_entries.flow.async_configure(
            result_confirm["flow_id"],
            user_input={},
        )
        await hass.async_block_till_done()
    assert result_done["type"] is FlowResultType.CREATE_ENTRY
    assert result_done["data"][CONF_MODEL] == ProductType.STANDARD_V3.value


async def test_user_flow_wrong_device(hass: HomeAssistant) -> None:
    """Test user flow aborts when selected device lacks Twinstar GATT service."""
    fake = FakeTwinstarDevice("pro_v3", address=TEST_MAC, wrong_device="missing_fef4")
    with patch_fake_devices(fake):
        inject_bluetooth_service_info_bleak(hass, make_service_info(fake))
        await hass.async_block_till_done()

        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_USER},
        )
        result_abort = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_ADDRESS: TEST_MAC},
        )
        await hass.async_block_till_done()

    assert result_abort["type"] is FlowResultType.ABORT
    assert result_abort["reason"] == "not_twinstar_device"


async def test_reconfigure_flow_success_new_controller(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfigure updates Bluetooth address, unique_id, model, and firmware."""
    mock_config_entry.add_to_hass(hass)
    # Also add another configured entry so reconfigure filters it from dropdown choices
    other_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=dr.format_mac("AA:BB:CC:DD:EE:03"),
        title="Other Light",
        data={
            CONF_ADDRESS: "AA:BB:CC:DD:EE:03",
            CONF_NAME: "Other Light",
            CONF_MODEL: ProductType.PRO_V2.value,
            CONF_FIRMWARE: "VER:2.0.0_c2",
        },
    )
    other_entry.add_to_hass(hass)

    replacement = FakeTwinstarDevice("pro_v4", address=TEST_MAC_2)
    other_fake = FakeTwinstarDevice("pro_v2", address="AA:BB:CC:DD:EE:03")

    with patch_fake_devices(replacement, other_fake):
        inject_bluetooth_service_info_bleak(hass, make_non_twinstar_service_info())
        inject_bluetooth_service_info_bleak(hass, make_service_info(other_fake))
        inject_bluetooth_service_info_bleak(hass, make_service_info(replacement))
        await hass.async_block_till_done()

        result = await mock_config_entry.start_reconfigure_flow(hass)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reconfigure"

        result_done = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_ADDRESS: TEST_MAC_2},
        )
        await hass.async_block_till_done()

    assert result_done["type"] is FlowResultType.ABORT
    assert result_done["reason"] == "reconfigure_successful"
    assert mock_config_entry.unique_id == dr.format_mac(TEST_MAC_2)
    assert mock_config_entry.title == "Twinstar Pro v4"
    assert mock_config_entry.data[CONF_ADDRESS] == TEST_MAC_2
    assert mock_config_entry.data[CONF_MODEL] == ProductType.PRO_V4.value
    assert mock_config_entry.data[CONF_FIRMWARE] == "VER:4.0.0_c3"


async def test_reconfigure_flow_errors_and_aborts(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfigure handles missing device, busy, cannot_connect, duplicate, and wrong device."""
    mock_config_entry.add_to_hass(hass)
    other_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=dr.format_mac(TEST_MAC_2),
        title="Other Light",
        data={
            CONF_ADDRESS: TEST_MAC_2,
            CONF_NAME: "Other Light",
            CONF_MODEL: ProductType.PRO_V2.value,
        },
    )
    other_entry.add_to_hass(hass)

    # Current controller is discovered and busy initially
    current_fake = FakeTwinstarDevice(
        "pro_v3",
        address=TEST_MAC,
        occupied_by_other_client=True,
    )
    inject_bluetooth_service_info_bleak(hass, make_service_info(current_fake))

    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM

    # Address not currently advertising -> device_busy
    result_unseen = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_ADDRESS: "AA:BB:CC:DD:EE:44"},
    )
    assert result_unseen["type"] is FlowResultType.FORM
    assert result_unseen["errors"] == {"base": "device_busy"}

    # Device advertising but busy -> device_busy
    with patch_fake_devices(current_fake):
        result_busy = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_ADDRESS: TEST_MAC},
        )
    assert result_busy["type"] is FlowResultType.FORM
    assert result_busy["errors"] == {"base": "device_busy"}

    # Generic connection error -> cannot_connect
    with patch(
        "custom_components.twinstar_light.config_flow._async_probe_device",
        side_effect=TwinstarConnectionError("ble error"),
    ):
        result_err = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_ADDRESS: TEST_MAC},
        )
    assert result_err["type"] is FlowResultType.FORM
    assert result_err["errors"] == {"base": "cannot_connect"}

    # Selecting MAC owned by another entry -> abort already_configured
    result_dup = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_ADDRESS: TEST_MAC_2},
    )
    assert result_dup["type"] is FlowResultType.ABORT
    assert result_dup["reason"] == "already_configured"

    # Reconfigure hitting wrong device -> abort not_twinstar_device
    wrong_fake = FakeTwinstarDevice("pro_v3", address=TEST_MAC, wrong_device="missing_service")
    result2 = await mock_config_entry.start_reconfigure_flow(hass)
    with patch_fake_devices(wrong_fake):
        result_wrong = await hass.config_entries.flow.async_configure(
            result2["flow_id"],
            user_input={CONF_ADDRESS: TEST_MAC},
        )
    assert result_wrong["type"] is FlowResultType.ABORT
    assert result_wrong["reason"] == "not_twinstar_device"


async def test_options_flow(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test options flow defaults and saving updated model override, poll, and idle settings."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    schema_defaults = {
        key.schema: key.default() if callable(key.default) else key.default
        for key in result["data_schema"].schema
    }
    assert schema_defaults[CONF_MODEL_OVERRIDE] == MODEL_OVERRIDE_AUTO
    assert schema_defaults[CONF_POLL_INTERVAL] == DEFAULT_POLL_INTERVAL
    assert schema_defaults[CONF_IDLE_DISCONNECT] == DEFAULT_IDLE_DISCONNECT

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_MODEL_OVERRIDE: ProductType.PRO_V4.value,
            CONF_POLL_INTERVAL: 15,
            CONF_IDLE_DISCONNECT: 20,
        },
    )
    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["data"] == {
        CONF_MODEL_OVERRIDE: ProductType.PRO_V4.value,
        CONF_POLL_INTERVAL: 15,
        CONF_IDLE_DISCONNECT: 20,
    }
    assert mock_config_entry.options == result2["data"]
