"""Number platform for Twinstar LightControl channels, ramps, and Boost durations."""

from __future__ import annotations

from dataclasses import replace
from datetime import time
from typing import Literal

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import TwinstarConfigEntry, TwinstarCoordinator
from .entity import TwinstarEntity
from .protocol import ColorChannels

DEFAULT_BOOST_START = time(12, 0)

_CHANNEL_DEFINITIONS: tuple[tuple[str, Literal["red", "green", "blue", "white"]], ...] = (
    ("red_channel", "red"),
    ("green_channel", "green"),
    ("blue_channel", "blue"),
    ("plant_channel", "white"),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TwinstarConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Twinstar LightControl number entities according to model capabilities."""
    coordinator = entry.runtime_data
    caps = coordinator.capabilities
    entities: list[NumberEntity] = []

    if caps.has_rgbw:
        for translation_key, channel_attr in _CHANNEL_DEFINITIONS:
            entities.append(
                TwinstarChannelNumber(coordinator, translation_key, channel_attr)
            )

    if caps.has_timer1:
        entities.append(TwinstarTimerRampNumber(coordinator, slot=1, kind="sunrise"))
        entities.append(TwinstarTimerRampNumber(coordinator, slot=1, kind="sunset"))

    if caps.has_timer2:
        entities.append(TwinstarTimerRampNumber(coordinator, slot=2, kind="sunrise"))
        entities.append(TwinstarTimerRampNumber(coordinator, slot=2, kind="sunset"))

    if caps.has_boost and caps.boost_slots >= 1:
        entities.append(TwinstarBoostDurationNumber(coordinator, slot=1))

    if caps.has_boost and caps.boost_slots >= 2:
        entities.append(TwinstarBoostDurationNumber(coordinator, slot=2))

    async_add_entities(entities)


class TwinstarChannelNumber(TwinstarEntity, NumberEntity):
    """Individual RGBW channel slider (0 to 100%) on Pro controllers."""

    _attr_mode = NumberMode.SLIDER
    _attr_native_min_value = 0.0
    _attr_native_max_value = 100.0
    _attr_native_step = 1.0
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(
        self,
        coordinator: TwinstarCoordinator,
        translation_key: str,
        channel_attr: Literal["red", "green", "blue", "white"],
    ) -> None:
        """Initialize a single RGBW channel number entity."""
        super().__init__(coordinator)
        self._channel_attr = channel_attr
        self._attr_translation_key = translation_key
        self._attr_unique_id = f"{coordinator.formatted_mac}_{translation_key}"

    @property
    def native_value(self) -> float | None:
        """Return the channel percentage from controller readback."""
        data = self.coordinator.data
        if data is None or data.channels is None:
            return None
        level: int = getattr(data.channels, self._channel_attr)
        return float(level)

    async def async_set_native_value(self, value: float) -> None:
        """Update this channel while preserving the other current RGBW channels."""
        data = self.coordinator.data
        base = (
            data.channels
            if data is not None and data.channels is not None
            else ColorChannels(100, 100, 100, 100)
        )
        updated = replace(base, **{self._channel_attr: round(value)})
        await self.coordinator.async_set_channels(updated)


class TwinstarTimerRampNumber(TwinstarEntity, NumberEntity):
    """Sunrise or sunset ramp duration (0 to 60 minutes) for Timer 1 or Timer 2."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0.0
    _attr_native_max_value = 60.0
    _attr_native_step = 1.0
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES

    def __init__(
        self,
        coordinator: TwinstarCoordinator,
        *,
        slot: Literal[1, 2],
        kind: Literal["sunrise", "sunset"],
    ) -> None:
        """Initialize a timer ramp duration entity."""
        super().__init__(coordinator)
        self._slot = slot
        self._kind = kind
        key = f"timer{slot}_{kind}"
        self._attr_translation_key = key
        self._attr_unique_id = f"{coordinator.formatted_mac}_{key}"

    @property
    def native_value(self) -> float | None:
        """Return the armed timer's ramp, or the drafted ramp while the timer is off."""
        settings = self.coordinator.timer_settings(self._slot)
        if settings is None:
            return None
        minutes = (
            settings.sunrise_minutes if self._kind == "sunrise" else settings.sunset_minutes
        )
        return float(minutes)

    async def async_set_native_value(self, value: float) -> None:
        """Change the ramp. Only an armed timer is written to the controller."""
        minutes = round(value)
        if self._kind == "sunrise":
            await self.coordinator.async_update_timer(self._slot, sunrise_minutes=minutes)
        else:
            await self.coordinator.async_update_timer(self._slot, sunset_minutes=minutes)


class TwinstarBoostDurationNumber(TwinstarEntity, NumberEntity):
    """Scheduled Boost duration in minutes for Boost slot 1 or 2."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 1.0
    _attr_native_max_value = 1440.0
    _attr_native_step = 1.0
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES

    def __init__(
        self,
        coordinator: TwinstarCoordinator,
        *,
        slot: Literal[1, 2],
    ) -> None:
        """Initialize a Boost slot duration number entity."""
        super().__init__(coordinator)
        self._slot = slot
        key = f"boost{slot}_duration"
        self._attr_translation_key = key
        self._attr_unique_id = f"{coordinator.formatted_mac}_{key}"

    @property
    def native_value(self) -> float | None:
        """Return the scheduled Boost duration in minutes from readback."""
        data = self.coordinator.data
        if data is None:
            return None
        schedule = data.boost1 if self._slot == 1 else data.boost2
        if schedule is None or not schedule.enabled:
            return None
        return float(schedule.duration_minutes)

    async def async_set_native_value(self, value: float) -> None:
        """Write the full Boost schedule with the updated duration."""
        data = self.coordinator.data
        schedule = (
            (data.boost1 if self._slot == 1 else data.boost2)
            if data is not None
            else None
        )
        start_time = (
            schedule.start_time
            if schedule is not None and schedule.enabled and schedule.start_time is not None
            else DEFAULT_BOOST_START
        )
        await self.coordinator.async_set_boost_schedule(
            self._slot,
            start_time,
            round(value),
        )
