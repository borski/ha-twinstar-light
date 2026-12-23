"""Light platform for Twinstar LightControl controllers."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_RGBW_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import TwinstarConfigEntry, TwinstarCoordinator
from .entity import TwinstarEntity
from .protocol import (
    channels_to_ha_rgbw,
    device_brightness_to_ha,
    ha_brightness_to_device,
    ha_rgbw_to_channels,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TwinstarConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Twinstar LightControl light entity from a config entry."""
    async_add_entities([TwinstarLightEntity(entry.runtime_data)])


class TwinstarLightEntity(TwinstarEntity, LightEntity):
    """Primary light entity for a Twinstar LightControl dimmer."""

    _attr_name = None

    def __init__(self, coordinator: TwinstarCoordinator) -> None:
        """Initialize the Twinstar light entity."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.formatted_mac}_light"
        if coordinator.capabilities.has_rgbw:
            self._attr_supported_color_modes = {ColorMode.RGBW}
            self._attr_color_mode = ColorMode.RGBW
        else:
            self._attr_supported_color_modes = {ColorMode.BRIGHTNESS}
            self._attr_color_mode = ColorMode.BRIGHTNESS

    @property
    def is_on(self) -> bool | None:
        """Return power state from controller readback."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.power

    @property
    def brightness(self) -> int | None:
        """Return Home Assistant brightness (0 to 255) from controller readback."""
        data = self.coordinator.data
        if data is None or data.brightness is None:
            return None
        return device_brightness_to_ha(data.brightness)

    @property
    def rgbw_color(self) -> tuple[int, int, int, int] | None:
        """Return RGBW color (0 to 255 per channel) on Pro controllers from readback."""
        if not self.coordinator.capabilities.has_rgbw:
            return None
        data = self.coordinator.data
        if data is None or data.channels is None:
            return None
        return channels_to_ha_rgbw(data.channels)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the light on with optional brightness and RGBW channel levels."""
        device_brightness: int | None = None
        if ATTR_BRIGHTNESS in kwargs:
            device_brightness = ha_brightness_to_device(int(kwargs[ATTR_BRIGHTNESS]))

        # Preserve Pro v3 low-brightness turn-on quirk (A3, ON, A<level>) even when
        # turning back on without an explicit brightness argument while stored level <= 2.
        turn_on_brightness = device_brightness
        if (
            self.is_on is not True
            and turn_on_brightness is None
            and self.coordinator.capabilities.low_brightness_turn_on_quirk
            and self.coordinator.data is not None
            and self.coordinator.data.brightness is not None
            and 1 <= self.coordinator.data.brightness <= 2
        ):
            turn_on_brightness = self.coordinator.data.brightness

        if ATTR_RGBW_COLOR in kwargs:
            raw_rgbw = kwargs[ATTR_RGBW_COLOR]
            channels = ha_rgbw_to_channels(
                (int(raw_rgbw[0]), int(raw_rgbw[1]), int(raw_rgbw[2]), int(raw_rgbw[3]))
            )
            if self.is_on is not True and self.coordinator.capabilities.has_rgbw:
                await self.coordinator.async_set_power(True, brightness=turn_on_brightness)
                await self.coordinator.async_set_channels(channels)
            else:
                await self.coordinator.async_set_channels(
                    channels,
                    brightness=device_brightness,
                )
            return

        if device_brightness is not None:
            if self.is_on is not True:
                await self.coordinator.async_set_power(True, brightness=turn_on_brightness)
            else:
                await self.coordinator.async_set_brightness(device_brightness)
            return

        await self.coordinator.async_set_power(True, brightness=turn_on_brightness)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the light off using the controller power command (never A0)."""
        await self.coordinator.async_set_power(False)
