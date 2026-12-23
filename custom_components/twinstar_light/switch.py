"""Switch platform for Twinstar LightControl manual Boost and timers."""

from __future__ import annotations

from datetime import time
from typing import Any, Literal

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import TwinstarConfigEntry, TwinstarCoordinator
from .entity import TwinstarEntity
from .protocol import Timer2Color, TimerSchedule

DEFAULT_TIMER_SCHEDULE = TimerSchedule(
    enabled=True,
    on_time=time(9, 0),
    off_time=time(17, 0),
    sunrise_minutes=30,
    sunset_minutes=30,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TwinstarConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Twinstar LightControl switch entities according to model capabilities."""
    coordinator = entry.runtime_data
    caps = coordinator.capabilities
    entities: list[SwitchEntity] = []

    if caps.has_boost and caps.supports_manual_boost:
        entities.append(TwinstarBoostSwitch(coordinator))

    if caps.has_timer1:
        entities.append(TwinstarTimerSwitch(coordinator, slot=1))

    if caps.has_timer2:
        entities.append(TwinstarTimerSwitch(coordinator, slot=2))

    async_add_entities(entities)


class TwinstarBoostSwitch(TwinstarEntity, SwitchEntity):
    """Manual Boost switch (`BoostOn` / `BoostOff`) on Boost-capable models."""

    _attr_translation_key = "boost"

    def __init__(self, coordinator: TwinstarCoordinator) -> None:
        """Initialize the manual Boost switch."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.formatted_mac}_boost"

    @property
    def is_on(self) -> bool | None:
        """Return manual Boost status from controller readback."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.boost_manual_active

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable manual Boost and update from readback."""
        await self.coordinator.async_set_boost_manual(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable manual Boost and update from readback."""
        await self.coordinator.async_set_boost_manual(False)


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
        self._last_schedule: TimerSchedule | None = None
        self._last_timer2_color: Timer2Color | None = None
        self._snapshot_enabled_schedule()

    def _current_timer(self) -> TimerSchedule | None:
        data = self.coordinator.data
        if data is None:
            return None
        return data.timer1 if self._slot == 1 else data.timer2

    def _snapshot_enabled_schedule(self) -> None:
        timer = self._current_timer()
        if timer is not None and timer.enabled and timer.on_time is not None and timer.off_time is not None:
            self._last_schedule = timer
        if self._slot == 2 and self.coordinator.data is not None:
            color = self.coordinator.data.timer2_color
            if color is not None and color.enabled and color.channels is not None:
                self._last_timer2_color = color

    @callback
    def _handle_coordinator_update(self) -> None:
        """Remember the latest enabled timer schedule whenever coordinator data refreshes."""
        self._snapshot_enabled_schedule()
        super()._handle_coordinator_update()

    @property
    def is_on(self) -> bool | None:
        """Return whether the timer is enabled from controller readback."""
        timer = self._current_timer()
        if timer is None:
            return None
        return timer.enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Re-send the remembered schedule (or sensible default) to enable the timer."""
        self._snapshot_enabled_schedule()
        schedule = self._last_schedule or DEFAULT_TIMER_SCHEDULE
        assert schedule.on_time is not None
        assert schedule.off_time is not None

        if self._slot == 1:
            await self.coordinator.async_set_timer1(
                schedule.on_time,
                schedule.off_time,
                schedule.sunrise_minutes,
                schedule.sunset_minutes,
            )
            return

        await self.coordinator.async_set_timer2(
            schedule.on_time,
            schedule.off_time,
            schedule.sunrise_minutes,
            schedule.sunset_minutes,
        )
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
        """Remember the current schedule and disable the timer."""
        self._snapshot_enabled_schedule()
        if self._slot == 1:
            await self.coordinator.async_disable_timer1()
        else:
            await self.coordinator.async_disable_timer2()
