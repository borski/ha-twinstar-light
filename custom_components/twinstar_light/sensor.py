"""Sensor platform for Twinstar LightControl diagnostics and live remaining times."""

from __future__ import annotations

from typing import Literal

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import (
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import TwinstarConfigEntry, TwinstarCoordinator
from .entity import TwinstarEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TwinstarConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Twinstar LightControl sensor entities."""
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = [
        TwinstarFirmwareSensor(coordinator),
        TwinstarSignalStrengthSensor(coordinator),
    ]

    if coordinator.data is not None and coordinator.data.live_status is not None:
        entities.append(
            TwinstarLiveDurationSensor(
                coordinator,
                translation_key="lighting_time_remaining",
                field_name="lighting_remaining_minutes",
            )
        )
        if coordinator.capabilities.has_boost:
            entities.append(
                TwinstarLiveDurationSensor(
                    coordinator,
                    translation_key="boost_time_remaining",
                    field_name="boost_remaining_minutes",
                )
            )

    async_add_entities(entities)


class TwinstarFirmwareSensor(TwinstarEntity, SensorEntity):
    """Diagnostic sensor reporting the controller firmware version string."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "firmware_version"

    def __init__(self, coordinator: TwinstarCoordinator) -> None:
        """Initialize the firmware version sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.formatted_mac}_firmware_version"

    @property
    def native_value(self) -> str | None:
        """Return the firmware version without the `VER:` reply prefix."""
        return self.coordinator.firmware_display


class TwinstarSignalStrengthSensor(TwinstarEntity, SensorEntity):
    """Diagnostic Bluetooth RSSI sensor (disabled by default, named from device class)."""

    _attr_device_class = SensorDeviceClass.SIGNAL_STRENGTH
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = SIGNAL_STRENGTH_DECIBELS_MILLIWATT
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: TwinstarCoordinator) -> None:
        """Initialize the Bluetooth signal strength sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.formatted_mac}_signal_strength"

    @property
    def native_value(self) -> int | None:
        """Return the latest advertisement RSSI in dBm."""
        return self.coordinator.rssi


class TwinstarLiveDurationSensor(TwinstarEntity, SensorEntity):
    """Remaining lighting or Boost duration reported by `livestatus` (`LREM` / `BREM`)."""

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES

    def __init__(
        self,
        coordinator: TwinstarCoordinator,
        *,
        translation_key: str,
        field_name: Literal["lighting_remaining_minutes", "boost_remaining_minutes"],
    ) -> None:
        """Initialize a live remaining duration sensor."""
        super().__init__(coordinator)
        self._field_name = field_name
        self._attr_translation_key = translation_key
        self._attr_unique_id = f"{coordinator.formatted_mac}_{translation_key}"

    @property
    def native_value(self) -> int | None:
        """Return the remaining duration in minutes from controller readback."""
        data = self.coordinator.data
        if data is None or data.live_status is None:
            return None
        value: int | None = getattr(data.live_status, self._field_name)
        return value
