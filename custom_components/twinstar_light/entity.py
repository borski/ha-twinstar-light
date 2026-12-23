"""Base entity class for Twinstar LightControl entities."""

from __future__ import annotations

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import TwinstarCoordinator


class TwinstarEntity(CoordinatorEntity[TwinstarCoordinator]):
    """Shared base class for all Twinstar LightControl entities."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: TwinstarCoordinator) -> None:
        """Initialize the base entity."""
        super().__init__(coordinator)

    @property
    def device_info(self) -> DeviceInfo:
        """Return device registry metadata for this controller."""
        firmware = self.coordinator.firmware
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.formatted_mac)},
            connections={(dr.CONNECTION_BLUETOOTH, self.coordinator.formatted_mac)},
            manufacturer=MANUFACTURER,
            model=self.coordinator.capabilities.model_name,
            name=self.coordinator.device_name,
            sw_version=firmware.raw if firmware is not None else self.coordinator.firmware_raw,
        )

    @property
    def available(self) -> bool:
        """Return availability per SPEC section 4 (no flapping while HA is connected)."""
        return self.coordinator.device_available
