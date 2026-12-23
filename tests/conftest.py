"""Shared pytest fixtures for Twinstar LightControl integration tests."""

from __future__ import annotations

from collections.abc import Generator
from datetime import datetime
from typing import Any
from unittest.mock import patch

import pytest
from bleak.backends.device import BLEDevice
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant.common import MockConfigEntry

from custom_components.twinstar_light.const import (
    CONF_ADDRESS,
    CONF_FIRMWARE,
    CONF_MODEL,
    CONF_NAME,
    DOMAIN,
)
from custom_components.twinstar_light.protocol import ProductType, TwinstarClient
from tests.fake_twinstar import FakeTwinstarDevice, make_connector

TEST_MAC = "AA:BB:CC:DD:EE:01"
TEST_MAC_2 = "AA:BB:CC:DD:EE:02"
TEST_MAC_OTHER = "AA:BB:CC:DD:EE:99"


@pytest.fixture(autouse=True, scope="session")
def _mock_linux_adapters_history() -> Generator[None]:
    """Avoid dbus_fast unpack_variants calls on macOS when pytest_homeassistant mocks Linux BT."""
    with patch(
        "bluetooth_adapters.systems.linux.LinuxAdapters.history",
        new={},
    ):
        yield


@pytest.fixture(autouse=True)
def _block_real_ble_connections() -> Generator[None]:
    """Safety net (Hard Rule 1): never allow unpatched establish_connection to hit real BLE."""

    async def _forbid_real_ble(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(
            "Real BLE establish_connection called without patch_fake_devices"
        )

    with patch(
        "custom_components.twinstar_light.protocol.client.establish_connection",
        side_effect=_forbid_real_ble,
    ):
        yield


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(request: pytest.FixtureRequest) -> None:
    """Enable custom integrations automatically for tests that use `hass`."""
    if "hass" in request.fixturenames:
        request.getfixturevalue("enable_custom_integrations")


def make_service_info(
    device: FakeTwinstarDevice,
    *,
    rssi: int = -60,
    source: str = "local",
    connectable: bool = True,
    time_val: float = 100.0,
) -> BluetoothServiceInfoBleak:
    """Create a BluetoothServiceInfoBleak advertisement for a FakeTwinstarDevice."""
    ble_device = device.make_ble_device()
    advertisement = device.make_advertisement_data(rssi=rssi)
    return BluetoothServiceInfoBleak(
        name=device.name,
        address=device.address.upper(),
        rssi=rssi,
        manufacturer_data={},
        service_data={},
        service_uuids=[],
        source=source,
        device=ble_device,
        advertisement=advertisement,
        connectable=connectable,
        time=time_val,
        tx_power=None,
    )


def make_non_twinstar_service_info(
    *,
    name: str = "Random Sensor",
    address: str = TEST_MAC_OTHER,
    rssi: int = -70,
    source: str = "local",
    connectable: bool = True,
    time_val: float = 100.0,
) -> BluetoothServiceInfoBleak:
    """Create a BluetoothServiceInfoBleak for an unrelated BLE device."""
    ble_device = BLEDevice(address=address, name=name, details={"fake": True})
    return BluetoothServiceInfoBleak(
        name=name,
        address=address.upper(),
        rssi=rssi,
        manufacturer_data={},
        service_data={},
        service_uuids=[],
        source=source,
        device=ble_device,
        advertisement=None,
        connectable=connectable,
        time=time_val,
        tx_power=None,
    )


@pytest.fixture
def fast_twinstar_client() -> Generator[None]:
    """Speed up TwinstarClient wait intervals for fast deterministic integration tests."""
    original_init = TwinstarClient.__init__

    def _fast_init(self: TwinstarClient, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("query_wait_seconds", 0.0)
        kwargs.setdefault("retry_wait_seconds", 0.0)
        kwargs.setdefault("power_settle_poll_seconds", 0.01)
        original_init(self, *args, **kwargs)

    with patch.object(TwinstarClient, "__init__", _fast_init):
        yield


@pytest.fixture
def fake_twinstar() -> FakeTwinstarDevice:
    """Return a default Pro v3 fake Twinstar controller with obviously fake MAC."""
    return FakeTwinstarDevice(
        "pro_v3",
        address=TEST_MAC,
        clock=datetime(2026, 12, 22, 12, 0, 0),
    )


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a MockConfigEntry for the default fake Twinstar Pro v3 controller."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=dr.format_mac(TEST_MAC),
        title="Twinstar Pro v3",
        data={
            CONF_ADDRESS: TEST_MAC,
            CONF_NAME: "Twinstar Pro v3",
            CONF_MODEL: ProductType.PRO_V3.value,
            CONF_FIRMWARE: "VER:3.0.0_c2",
        },
        options={},
    )


def patch_fake_devices(*devices: FakeTwinstarDevice) -> Any:
    """Context manager routing bleak-retry-connector establish_connection to FakeTwinstarDevices."""
    by_address = {device.address.upper(): make_connector(device) for device in devices}

    async def _route_connect(
        client_class: Any,
        device: BLEDevice,
        name: str,
        *args: Any,
        **kwargs: Any,
    ) -> FakeTwinstarDevice:
        connector = by_address.get(device.address.upper())
        if connector is None:
            raise AssertionError(f"Unexpected BLE connect to unknown address {device.address}")
        return await connector(client_class, device, name, *args, **kwargs)

    return patch(
        "custom_components.twinstar_light.protocol.client.establish_connection",
        side_effect=_route_connect,
    )
