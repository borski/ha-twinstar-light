"""Switch platform for Twinstar LightControl timers and scheduled Boost."""

from __future__ import annotations

from typing import Any, Literal

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import TwinstarConfigEntry, TwinstarCoordinator
from .entity import TwinstarEntity
from .protocol import BoostSchedule, Timer2Color, TimerSchedule


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TwinstarConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Twinstar LightControl switch entities according to model capabilities."""
    coordinator = entry.runtime_data
    caps = coordinator.capabilities
    entities: list[SwitchEntity] = []

    if caps.has_timer1:
        entities.append(TwinstarTimerSwitch(coordinator, slot=1))

    if caps.has_timer2:
        entities.append(TwinstarTimerSwitch(coordinator, slot=2))

    if caps.has_boost and caps.boost_slots >= 1:
        entities.append(TwinstarBoostSwitch(coordinator, slot=1))

    if caps.has_boost and caps.boost_slots >= 2:
        entities.append(TwinstarBoostSwitch(coordinator, slot=2))

    async_add_entities(entities)


class TwinstarTimerSwitch(TwinstarEntity, SwitchEntity):
    """Enable/disable switch for Timer 1 or Timer 2."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: TwinstarCoordinator,
        *,
        slot: Literal[1, 2],
    ) -> None:
        """Initialize a timer enable/disable switch."""
        super().__init__(coordinator)
        self._slot = slot
        key = f"timer{slot}"
        self._attr_translation_key = key
        self._attr_unique_id = f"{coordinator.formatted_mac}_{key}"
        self._last_timer2_color: Timer2Color | None = None
        self._snapshot_timer2_color()

    def _current_timer(self) -> TimerSchedule | None:
        data = self.coordinator.data
        if data is None:
            return None
        return data.timer1 if self._slot == 1 else data.timer2

    def _snapshot_timer2_color(self) -> None:
        if self._slot == 2 and self.coordinator.data is not None:
            color = self.coordinator.data.timer2_color
            if color is not None and color.enabled and color.channels is not None:
                self._last_timer2_color = color

    @callback
    def _handle_coordinator_update(self) -> None:
        """Remember the latest Timer 2 color mix whenever coordinator data refreshes."""
        self._snapshot_timer2_color()
        super()._handle_coordinator_update()

    @property
    def is_on(self) -> bool | None:
        """Return whether the timer is enabled from controller readback."""
        timer = self._current_timer()
        if timer is None:
            return None
        return timer.enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Arm the timer with the schedule shown by its time and ramp entities."""
        self._snapshot_timer2_color()
        await self.coordinator.async_enable_timer(self._slot)
        if self._slot == 1:
            return

        if (
            self._last_timer2_color is not None
            and self._last_timer2_color.enabled
            and self._last_timer2_color.channels is not None
            and self.coordinator.capabilities.has_timer2_color
        ):
            await self.coordinator.async_set_timer2_color(
                self._last_timer2_color.channels
            )

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the timer. Its schedule stays on the time and ramp entities."""
        self._snapshot_timer2_color()
        if self._slot == 1:
            await self.coordinator.async_disable_timer1()
        else:
            await self.coordinator.async_disable_timer2()


class TwinstarBoostSwitch(TwinstarEntity, SwitchEntity):
    """Enable/disable switch for scheduled Boost slot 1 or 2."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: TwinstarCoordinator,
        *,
        slot: Literal[1, 2],
    ) -> None:
        """Initialize a scheduled Boost enable/disable switch."""
        super().__init__(coordinator)
        self._slot = slot
        key = f"boost{slot}"
        self._attr_translation_key = key
        self._attr_unique_id = f"{coordinator.formatted_mac}_{key}"

    def _current_boost(self) -> BoostSchedule | None:
        data = self.coordinator.data
        if data is None:
            return None
        return data.boost1 if self._slot == 1 else data.boost2

    @property
    def is_on(self) -> bool | None:
        """Return whether the Boost schedule slot is enabled from controller readback."""
        boost = self._current_boost()
        if boost is None:
            return None
        return boost.enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Arm the Boost slot with the schedule shown by its start time and duration entities."""
        await self.coordinator.async_enable_boost(self._slot)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the Boost slot. Its schedule stays on the start time and duration entities."""
        await self.coordinator.async_disable_boost_schedule(self._slot)
