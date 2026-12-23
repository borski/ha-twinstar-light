"""The Twinstar LightControl integration."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, PLATFORMS
from .coordinator import (
    TIMER_DRAFT_STORAGE_VERSION,
    TwinstarConfigEntry,
    TwinstarCoordinator,
    timer_draft_storage_key,
)
from .services import async_register_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

__all__ = [
    "CONFIG_SCHEMA",
    "PLATFORMS",
    "TwinstarConfigEntry",
    "async_remove_entry",
    "async_setup",
    "async_setup_entry",
    "async_unload_entry",
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up integration-level services for Twinstar LightControl."""
    async_register_services(hass)
    return True


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TwinstarConfigEntry,
) -> bool:
    """Set up Twinstar LightControl from a config entry."""
    coordinator = TwinstarCoordinator(hass, entry)
    entry.async_on_unload(coordinator.async_shutdown)

    await coordinator.async_load_timer_drafts()
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(
    hass: HomeAssistant,
    entry: TwinstarConfigEntry,
) -> bool:
    """Unload a Twinstar LightControl config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(
    hass: HomeAssistant,
    entry: TwinstarConfigEntry,
) -> None:
    """Delete the drafted timer schedules stored for a removed config entry."""
    store: Store[dict[str, object]] = Store(
        hass,
        TIMER_DRAFT_STORAGE_VERSION,
        timer_draft_storage_key(entry.entry_id),
    )
    await store.async_remove()
