"""Button platform for Twinstar LightControl clock synchronization."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import TwinstarConfigEntry, TwinstarCoordinator
from .entity import TwinstarEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TwinstarConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Twinstar LightControl button entities."""
    async_add_entities([TwinstarSyncClockButton(entry.runtime_data)])


class TwinstarSyncClockButton(TwinstarEntity, ButtonEntity):
    """Diagnostic button to sync Home Assistant local time to the controller."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "sync_clock"

    def __init__(self, coordinator: TwinstarCoordinator) -> None:
        """Initialize the sync clock button."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.formatted_mac}_sync_clock"

    async def async_press(self) -> None:
        """Write current local time to the controller and read it back."""
        await self.coordinator.async_sync_clock()
