"""Time platform for Twinstar LightControl timer and Boost start schedules."""

from __future__ import annotations

from datetime import time
from typing import Literal

from homeassistant.components.time import TimeEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import TwinstarConfigEntry, TwinstarCoordinator
from .entity import TwinstarEntity

DEFAULT_TIMER_ON = time(9, 0)
DEFAULT_TIMER_OFF = time(17, 0)
DEFAULT_BOOST_DURATION = 30


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TwinstarConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Twinstar LightControl time entities according to model capabilities."""
    coordinator = entry.runtime_data
    caps = coordinator.capabilities
    entities: list[TimeEntity] = []

    if caps.has_timer1:
        entities.append(TwinstarTimerTimeEntity(coordinator, slot=1, boundary="on"))
        entities.append(TwinstarTimerTimeEntity(coordinator, slot=1, boundary="off"))

    if caps.has_timer2:
        entities.append(TwinstarTimerTimeEntity(coordinator, slot=2, boundary="on"))
        entities.append(TwinstarTimerTimeEntity(coordinator, slot=2, boundary="off"))

    if caps.has_boost and caps.boost_slots >= 1:
        entities.append(TwinstarBoostStartTimeEntity(coordinator, slot=1))

    if caps.has_boost and caps.boost_slots >= 2:
        entities.append(TwinstarBoostStartTimeEntity(coordinator, slot=2))

    async_add_entities(entities)


class TwinstarTimerTimeEntity(TwinstarEntity, TimeEntity):
    """On or off time for Timer 1 or Timer 2."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: TwinstarCoordinator,
        *,
        slot: Literal[1, 2],
        boundary: Literal["on", "off"],
    ) -> None:
        """Initialize a timer boundary time entity."""
        super().__init__(coordinator)
        self._slot = slot
        self._boundary = boundary
        key = f"timer{slot}_{boundary}"
        self._attr_translation_key = key
        self._attr_unique_id = f"{coordinator.formatted_mac}_{key}"

    @property
    def native_value(self) -> time | None:
        """Return the timer on or off time from controller readback."""
        data = self.coordinator.data
        if data is None:
            return None
        timer = data.timer1 if self._slot == 1 else data.timer2
        if timer is None or not timer.enabled:
            return None
        return timer.on_time if self._boundary == "on" else timer.off_time

    async def async_set_value(self, value: time) -> None:
        """Write the full timer schedule with the updated on or off time."""
        normalized = time(value.hour, value.minute)
        data = self.coordinator.data
        timer = (data.timer1 if self._slot == 1 else data.timer2) if data is not None else None
        if timer is not None and timer.enabled and timer.on_time is not None and timer.off_time is not None:
            on_time = timer.on_time
            off_time = timer.off_time
            sunrise = timer.sunrise_minutes
            sunset = timer.sunset_minutes
        else:
            on_time = DEFAULT_TIMER_ON
            off_time = DEFAULT_TIMER_OFF
            sunrise = 0
            sunset = 0

        if self._boundary == "on":
            on_time = normalized
        else:
            off_time = normalized

        if self._slot == 1:
            await self.coordinator.async_set_timer1(on_time, off_time, sunrise, sunset)
        else:
            await self.coordinator.async_set_timer2(on_time, off_time, sunrise, sunset)


class TwinstarBoostStartTimeEntity(TwinstarEntity, TimeEntity):
    """Start time for scheduled Boost slot 1 or 2."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: TwinstarCoordinator,
        *,
        slot: Literal[1, 2],
    ) -> None:
        """Initialize a Boost slot start time entity."""
        super().__init__(coordinator)
        self._slot = slot
        key = f"boost{slot}_start"
        self._attr_translation_key = key
        self._attr_unique_id = f"{coordinator.formatted_mac}_{key}"

    @property
    def native_value(self) -> time | None:
        """Return the Boost start time from controller readback."""
        data = self.coordinator.data
        if data is None:
            return None
        schedule = data.boost1 if self._slot == 1 else data.boost2
        if schedule is None or not schedule.enabled:
            return None
        return schedule.start_time

    async def async_set_value(self, value: time) -> None:
        """Write the full Boost schedule with the updated start time."""
        normalized = time(value.hour, value.minute)
        data = self.coordinator.data
        schedule = (
            (data.boost1 if self._slot == 1 else data.boost2)
            if data is not None
            else None
        )
        duration = (
            schedule.duration_minutes
            if schedule is not None and schedule.enabled and schedule.duration_minutes >= 1
            else DEFAULT_BOOST_DURATION
        )
        await self.coordinator.async_set_boost_schedule(self._slot, normalized, duration)
