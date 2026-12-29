"""DataUpdateCoordinator for Twinstar LightControl Bluetooth dimmers."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, fields, replace
from datetime import datetime, time, timedelta
from typing import Any, Literal, TypeVar

from bleak.backends.device import BLEDevice
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth.match import ADDRESS, BluetoothCallbackMatcher
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ADDRESS,
    CONF_FIRMWARE,
    CONF_IDLE_DISCONNECT,
    CONF_MODEL,
    CONF_MODEL_OVERRIDE,
    CONF_NAME,
    CONF_POLL_INTERVAL,
    DEFAULT_IDLE_DISCONNECT,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    METADATA_REFRESH_INTERVAL,
    MODEL_OVERRIDE_AUTO,
)
from .protocol import (
    BoostSchedule,
    ColorChannels,
    DeviceBusyError,
    FirmwareVersion,
    ForbiddenCommandError,
    LightState,
    ModelCapabilities,
    NoReplyError,
    ProductType,
    Timer2Color,
    TimerSchedule,
    TwinstarClient,
    TwinstarError,
    UnsupportedCommandError,
    detect_product_type_from_name,
    get_capabilities,
)

_LOGGER = logging.getLogger(__name__)

type TwinstarConfigEntry = ConfigEntry[TwinstarCoordinator]

_T = TypeVar("_T")

TIMER_DRAFT_STORAGE_VERSION = 1

type TimerSlot = Literal[1, 2]
type BoostSlot = Literal[1, 2]
type ChannelName = Literal["red", "green", "blue", "white"]


@dataclass(frozen=True, slots=True)
class TimerSettings:
    """The four user-editable values of a Timer 1 or Timer 2 schedule."""

    on_time: time
    off_time: time
    sunrise_minutes: int
    sunset_minutes: int


@dataclass(frozen=True, slots=True)
class BoostSettings:
    """The two user-editable values of a Boost 1 or Boost 2 schedule."""

    start_time: time
    duration_minutes: int


DEFAULT_TIMER_SETTINGS = TimerSettings(
    on_time=time(9, 0),
    off_time=time(17, 0),
    sunrise_minutes=30,
    sunset_minutes=30,
)

DEFAULT_BOOST_SETTINGS = BoostSettings(
    start_time=time(12, 0),
    duration_minutes=30,
)


def timer_draft_storage_key(entry_id: str) -> str:
    """Return the storage key holding the drafted schedules of one config entry."""
    return f"{DOMAIN}.timer_drafts.{entry_id}"


def _timer_settings_to_dict(settings: TimerSettings) -> dict[str, Any]:
    return {
        "on_time": settings.on_time.strftime("%H:%M"),
        "off_time": settings.off_time.strftime("%H:%M"),
        "sunrise_minutes": settings.sunrise_minutes,
        "sunset_minutes": settings.sunset_minutes,
    }


def _timer_settings_from_dict(raw: object) -> TimerSettings | None:
    """Parse one stored timer draft, returning None for anything malformed."""
    if not isinstance(raw, dict):
        return None
    try:
        on_time = time.fromisoformat(raw["on_time"])
        off_time = time.fromisoformat(raw["off_time"])
        sunrise = raw["sunrise_minutes"]
        sunset = raw["sunset_minutes"]
    except (KeyError, TypeError, ValueError):
        return None
    for minutes in (sunrise, sunset):
        if isinstance(minutes, bool) or not isinstance(minutes, int) or not 0 <= minutes <= 60:
            return None
    return TimerSettings(
        on_time=time(on_time.hour, on_time.minute),
        off_time=time(off_time.hour, off_time.minute),
        sunrise_minutes=sunrise,
        sunset_minutes=sunset,
    )


def _boost_settings_to_dict(settings: BoostSettings) -> dict[str, Any]:
    return {
        "start_time": settings.start_time.strftime("%H:%M"),
        "duration_minutes": settings.duration_minutes,
    }


def _boost_settings_from_dict(raw: object) -> BoostSettings | None:
    """Parse one stored Boost draft, returning None for anything malformed."""
    if not isinstance(raw, dict):
        return None
    try:
        start_time = time.fromisoformat(raw["start_time"])
        duration = raw["duration_minutes"]
    except (KeyError, TypeError, ValueError):
        return None
    if isinstance(duration, bool) or not isinstance(duration, int) or not 1 <= duration <= 1440:
        return None
    return BoostSettings(
        start_time=time(start_time.hour, start_time.minute),
        duration_minutes=duration,
    )


def _settings_from_enabled_timer(timer: TimerSchedule | None) -> TimerSettings | None:
    """Return the schedule stored on the controller, or None when the timer is not armed."""
    if timer is None or not timer.enabled or timer.on_time is None or timer.off_time is None:
        return None
    return TimerSettings(
        on_time=timer.on_time,
        off_time=timer.off_time,
        sunrise_minutes=timer.sunrise_minutes,
        sunset_minutes=timer.sunset_minutes,
    )


def _settings_from_enabled_boost(boost: BoostSchedule | None) -> BoostSettings | None:
    """Return the Boost schedule stored on the controller, or None when it is not armed."""
    if boost is None or not boost.enabled or boost.start_time is None or boost.duration_minutes < 1:
        return None
    return BoostSettings(
        start_time=boost.start_time,
        duration_minutes=boost.duration_minutes,
    )


def merge_light_state(base: LightState | None, patch: LightState) -> LightState:
    """Merge non-None readback fields from patch onto base without optimistic guesses."""
    if base is None:
        return patch
    updates: dict[str, Any] = {}
    for state_field in fields(LightState):
        value = getattr(patch, state_field.name)
        if value is not None:
            updates[state_field.name] = value
    if not updates:
        return base
    return replace(base, **updates)


def _resolve_product_type(raw_model: object, device_name: str) -> ProductType:
    """Parse a stored model string or fall back to advertised-name detection."""
    if isinstance(raw_model, str):
        try:
            return ProductType(raw_model)
        except ValueError:
            pass
    return detect_product_type_from_name(device_name)


class TwinstarCoordinator(DataUpdateCoordinator[LightState]):
    """Coordinate on-demand BLE polls, commands, and availability for one controller."""

    config_entry: TwinstarConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: TwinstarConfigEntry,
        *,
        client: TwinstarClient | None = None,
    ) -> None:
        """Initialize the coordinator and register Bluetooth listeners."""
        self._address: str = config_entry.data[CONF_ADDRESS]
        self._ble_address: str = self._address.upper()
        self._formatted_mac: str = dr.format_mac(self._address)
        self._device_name: str = (
            config_entry.data.get(CONF_NAME)
            or config_entry.title
            or f"Twinstar ({self._ble_address})"
        )

        self._detected_product_type: ProductType = _resolve_product_type(
            config_entry.data.get(CONF_MODEL),
            self._device_name,
        )

        override_raw = config_entry.options.get(CONF_MODEL_OVERRIDE, MODEL_OVERRIDE_AUTO)
        self._model_override: ProductType | None = None
        if isinstance(override_raw, str) and override_raw != MODEL_OVERRIDE_AUTO:
            try:
                self._model_override = ProductType(override_raw)
            except ValueError:
                _LOGGER.warning(
                    "Ignoring unknown model_override %r for %s",
                    override_raw,
                    self._device_name,
                )

        effective_type = self._model_override or self._detected_product_type
        effective_caps = get_capabilities(effective_type)

        poll_interval_minutes = int(
            config_entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)
        )
        idle_disconnect_seconds = float(
            config_entry.options.get(CONF_IDLE_DISCONNECT, DEFAULT_IDLE_DISCONNECT)
        )

        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_{self._formatted_mac}",
            update_interval=timedelta(minutes=poll_interval_minutes),
        )

        self._client: TwinstarClient = client or TwinstarClient(
            device_provider=self._ble_device_provider,
            capabilities=effective_caps,
            name=self._device_name,
            auto_refine_model=self._model_override is None,
            idle_disconnect_seconds=idle_disconnect_seconds,
        )

        self._last_service_info: bluetooth.BluetoothServiceInfoBleak | None = (
            bluetooth.async_last_service_info(
                hass,
                self._ble_address,
                connectable=True,
            )
        )
        self._rssi: int | None = (
            self._last_service_info.rssi if self._last_service_info is not None else None
        )
        self._bt_available: bool = bluetooth.async_address_present(
            hass,
            self._ble_address,
            connectable=True,
        )

        self._last_metadata_refresh: datetime | None = None
        self._last_firmware: FirmwareVersion | None = None
        self._last_username: str | None = None
        self._busy_warning_logged: bool = False
        self._last_poll_busy: bool = False

        # A disabled timer or Boost slot stores nothing on the controller, so the
        # schedule the user is editing lives here until its switch arms it.
        self._timer_drafts: dict[TimerSlot, TimerSettings] = {
            1: DEFAULT_TIMER_SETTINGS,
            2: DEFAULT_TIMER_SETTINGS,
        }
        self._boost_drafts: dict[BoostSlot, BoostSettings] = {
            1: DEFAULT_BOOST_SETTINGS,
            2: DEFAULT_BOOST_SETTINGS,
        }
        self._timer_draft_store: Store[dict[str, Any]] = Store(
            hass,
            TIMER_DRAFT_STORAGE_VERSION,
            timer_draft_storage_key(config_entry.entry_id),
        )

        self._unsub_callbacks: list[Callable[[], None]] = [
            bluetooth.async_register_callback(
                hass,
                self._async_handle_bluetooth_event,
                BluetoothCallbackMatcher({ADDRESS: self._ble_address}),
                bluetooth.BluetoothScanningMode.ACTIVE,
            ),
            bluetooth.async_track_unavailable(
                hass,
                self._async_handle_unavailable,
                self._ble_address,
                connectable=True,
            ),
        ]

    @property
    def client(self) -> TwinstarClient:
        """Return the underlying protocol client."""
        return self._client

    @property
    def address(self) -> str:
        """Return the uppercase Bluetooth address used with Home Assistant's BT stack."""
        return self._ble_address

    @property
    def formatted_mac(self) -> str:
        """Return the canonical lowercase formatted MAC address for registries."""
        return self._formatted_mac

    @property
    def device_name(self) -> str:
        """Return the friendly device name for this controller."""
        return self._device_name

    @property
    def detected_product_type(self) -> ProductType:
        """Return the auto-detected controller model (before any manual override)."""
        return self._detected_product_type

    @property
    def capabilities(self) -> ModelCapabilities:
        """Return the active capabilities, honoring any user model override."""
        if self._model_override is not None:
            return get_capabilities(self._model_override)
        return self._client.capabilities

    @property
    def firmware(self) -> FirmwareVersion | None:
        """Return the latest parsed firmware version, if available."""
        if self.data is not None and self.data.firmware is not None:
            return self.data.firmware
        return self._last_firmware or self._client.firmware

    @property
    def firmware_display(self) -> str | None:
        """Return the firmware version without the controller's `VER:` reply prefix."""
        raw = self.firmware_raw
        if raw is None:
            return None
        return raw[4:] if raw.upper().startswith("VER:") else raw

    @property
    def firmware_raw(self) -> str | None:
        """Return the raw firmware string, falling back to stored config entry metadata."""
        fw = self.firmware
        if fw is not None:
            return fw.raw
        stored = self.config_entry.data.get(CONF_FIRMWARE)
        return stored if isinstance(stored, str) else None

    @property
    def rssi(self) -> int | None:
        """Return the most recent advertisement RSSI in dBm."""
        return self._rssi

    @property
    def last_service_info(self) -> bluetooth.BluetoothServiceInfoBleak | None:
        """Return the most recently observed Bluetooth service info."""
        return self._last_service_info

    @property
    def last_poll_busy(self) -> bool:
        """Return True when the most recent poll attempt hit a busy controller."""
        return self._last_poll_busy

    @property
    def device_available(self) -> bool:
        """Return availability per SPEC section 4.

        Entities are marked unavailable only when the Bluetooth stack has not
        seen an advertisement within its unavailable interval AND Home Assistant
        does not currently hold the BLE connection itself.
        """
        if self._client.is_connected:
            return True
        return self._bt_available

    @callback
    def _ble_device_provider(self) -> BLEDevice | None:
        """Fetch the latest connectable BLEDevice from Home Assistant's Bluetooth stack."""
        return bluetooth.async_ble_device_from_address(
            self.hass,
            self._ble_address,
            connectable=True,
        )

    @callback
    def _async_handle_bluetooth_event(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        """Capture RSSI and mark the device present on incoming advertisements."""
        prev_available = self.device_available
        prev_rssi = self._rssi
        self._last_service_info = service_info
        self._rssi = service_info.rssi
        self._bt_available = True
        if self.device_available != prev_available or self._rssi != prev_rssi:
            self.async_update_listeners()

    @callback
    def _async_handle_unavailable(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
    ) -> None:
        """Handle Bluetooth stack unavailable notifications without flapping during HA connections."""
        if self._client.is_connected:
            # The light stops advertising while HA holds the BLE link, so ignore
            # unavailable callbacks triggered during HA's own connection window.
            return
        self._bt_available = False
        self.async_update_listeners()

    async def async_load_timer_drafts(self) -> None:
        """Load drafted timer and Boost schedules saved by an earlier run."""
        stored = await self._timer_draft_store.async_load()
        if not isinstance(stored, dict):
            return
        slots: tuple[TimerSlot, ...] = (1, 2)
        for slot in slots:
            timer_settings = _timer_settings_from_dict(stored.get(f"timer{slot}"))
            if timer_settings is not None:
                self._timer_drafts[slot] = timer_settings
            boost_settings = _boost_settings_from_dict(stored.get(f"boost{slot}"))
            if boost_settings is not None:
                self._boost_drafts[slot] = boost_settings

    async def _async_save_timer_drafts(self) -> None:
        data: dict[str, Any] = {
            f"timer{slot}": _timer_settings_to_dict(settings)
            for slot, settings in self._timer_drafts.items()
        }
        for slot, boost_settings in self._boost_drafts.items():
            data[f"boost{slot}"] = _boost_settings_to_dict(boost_settings)
        await self._timer_draft_store.async_save(data)

    async def _async_follow_device_timers(self, state: LightState | None) -> None:
        """Keep each draft equal to its armed schedule so disabling keeps it."""
        if state is None:
            return
        changed = False
        device_timers: tuple[tuple[TimerSlot, TimerSchedule | None], ...] = (
            (1, state.timer1),
            (2, state.timer2),
        )
        for slot, timer in device_timers:
            settings = _settings_from_enabled_timer(timer)
            if settings is not None and settings != self._timer_drafts[slot]:
                self._timer_drafts[slot] = settings
                changed = True
        device_boosts: tuple[tuple[BoostSlot, BoostSchedule | None], ...] = (
            (1, state.boost1),
            (2, state.boost2),
        )
        for slot, boost in device_boosts:
            boost_settings = _settings_from_enabled_boost(boost)
            if boost_settings is not None and boost_settings != self._boost_drafts[slot]:
                self._boost_drafts[slot] = boost_settings
                changed = True
        if changed:
            await self._async_save_timer_drafts()

    def _device_timer(self, slot: TimerSlot) -> TimerSchedule | None:
        if self.data is None:
            return None
        return self.data.timer1 if slot == 1 else self.data.timer2

    def _device_boost(self, slot: BoostSlot) -> BoostSchedule | None:
        if self.data is None:
            return None
        return self.data.boost1 if slot == 1 else self.data.boost2

    async def _async_read_required(
        self,
        action: Callable[[TwinstarClient], Awaitable[_T]],
        *,
        merge_state: Callable[[LightState, _T], LightState],
        setting: str,
    ) -> _T:
        """Read a required setting from the controller, failing if it still does not reply."""
        try:
            return await self.async_execute_command(action, merge_state=merge_state)
        except HomeAssistantError as err:
            if isinstance(err.__cause__, NoReplyError):
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="state_unknown",
                    translation_placeholders={"setting": setting},
                ) from err.__cause__
            raise

    async def async_ensure_channels(self) -> ColorChannels:
        """Return known RGBW channels, reading `colorvalues` first if currently unknown."""
        if self.data is not None and self.data.channels is not None:
            return self.data.channels
        return await self._async_read_required(
            lambda client: client.get_channels(),
            merge_state=lambda base, channels: replace(base, channels=channels),
            setting="color channels",
        )

    async def async_set_single_channel(
        self,
        channel: ChannelName,
        value: int,
    ) -> LightState:
        """Update one RGBW channel while preserving the controller's other current channels."""
        base = await self.async_ensure_channels()
        updated = replace(base, **{channel: value})
        return await self.async_set_channels(updated)

    async def async_resolve_timer2_color_base(self) -> ColorChannels:
        """Return base channels for a partial Timer 2 color update, reading first if unknown."""
        t2c = self.data.timer2_color if self.data is not None else None
        if t2c is None and self.capabilities.has_timer2_color:
            try:
                t2c = await self.async_execute_command(
                    lambda client: client.get_timer2_color(),
                    merge_state=lambda base, color: replace(base, timer2_color=color),
                )
            except HomeAssistantError as err:
                if not isinstance(err.__cause__, NoReplyError):
                    raise
                t2c = None

        if t2c is not None and t2c.enabled and t2c.channels is not None:
            return t2c.channels

        return await self.async_ensure_channels()

    async def _async_ensure_timer(self, slot: TimerSlot) -> TimerSchedule:
        """Return known timer state for a slot, reading from the controller if unknown."""
        timer = self._device_timer(slot)
        if timer is not None:
            return timer
        return await self._async_read_required(
            lambda client: client.get_timer(slot),
            merge_state=lambda base, schedule: (
                replace(base, timer1=schedule) if slot == 1 else replace(base, timer2=schedule)
            ),
            setting=f"Timer {slot} schedule",
        )

    async def _async_ensure_boost(self, slot: BoostSlot) -> BoostSchedule:
        """Return known Boost state for a slot, reading from the controller if unknown."""
        boost = self._device_boost(slot)
        if boost is not None:
            return boost
        return await self._async_read_required(
            lambda client: client.get_boost_schedule(slot),
            merge_state=lambda base, schedule: (
                replace(base, boost1=schedule) if slot == 1 else replace(base, boost2=schedule)
            ),
            setting=f"Boost {slot} schedule",
        )

    def timer_settings(self, slot: TimerSlot) -> TimerSettings | None:
        """Return the schedule to show for a timer.

        An armed timer shows what the controller stores. A disabled timer shows
        the draft. Returns None while the timer state has not been read.
        """
        timer = self._device_timer(slot)
        if timer is None:
            return None
        return _settings_from_enabled_timer(timer) or self._timer_drafts[slot]

    def boost_settings(self, slot: BoostSlot) -> BoostSettings | None:
        """Return the schedule to show for a Boost slot.

        An armed Boost slot shows what the controller stores. A disabled Boost
        slot shows the draft. Returns None while the Boost state has not been read.
        """
        boost = self._device_boost(slot)
        if boost is None:
            return None
        return _settings_from_enabled_boost(boost) or self._boost_drafts[slot]

    async def async_update_timer(
        self,
        slot: TimerSlot,
        *,
        on_time: time | None = None,
        off_time: time | None = None,
        sunrise_minutes: int | None = None,
        sunset_minutes: int | None = None,
    ) -> None:
        """Change part of a timer schedule.

        Reads the slot first when its current state is unknown. An armed timer
        is rewritten on the controller; a disabled timer only updates the draft.
        """
        timer = await self._async_ensure_timer(slot)
        armed = _settings_from_enabled_timer(timer)
        base = armed or self._timer_drafts[slot]
        updated = TimerSettings(
            on_time=on_time if on_time is not None else base.on_time,
            off_time=off_time if off_time is not None else base.off_time,
            sunrise_minutes=(
                sunrise_minutes if sunrise_minutes is not None else base.sunrise_minutes
            ),
            sunset_minutes=(
                sunset_minutes if sunset_minutes is not None else base.sunset_minutes
            ),
        )
        if armed is not None:
            await self._async_write_timer(slot, updated)
            return
        if updated != self._timer_drafts[slot]:
            self._timer_drafts[slot] = updated
            await self._async_save_timer_drafts()
        self.async_update_listeners()

    async def async_enable_timer(self, slot: TimerSlot) -> None:
        """Arm a timer with its current schedule (the draft when it was reported off)."""
        timer = await self._async_ensure_timer(slot)
        settings = _settings_from_enabled_timer(timer) or self._timer_drafts[slot]
        await self._async_write_timer(slot, settings)

    async def async_update_boost(
        self,
        slot: BoostSlot,
        *,
        start_time: time | None = None,
        duration_minutes: int | None = None,
    ) -> None:
        """Change part of a Boost schedule.

        Reads the slot first when its current state is unknown. An armed Boost
        slot is rewritten on the controller; a disabled slot only updates the draft.
        """
        boost = await self._async_ensure_boost(slot)
        armed = _settings_from_enabled_boost(boost)
        base = armed or self._boost_drafts[slot]
        updated = BoostSettings(
            start_time=start_time if start_time is not None else base.start_time,
            duration_minutes=(
                duration_minutes if duration_minutes is not None else base.duration_minutes
            ),
        )
        if armed is not None:
            await self.async_set_boost_schedule(
                slot,
                updated.start_time,
                updated.duration_minutes,
            )
            return
        if updated != self._boost_drafts[slot]:
            self._boost_drafts[slot] = updated
            await self._async_save_timer_drafts()
        self.async_update_listeners()

    async def async_enable_boost(self, slot: BoostSlot) -> None:
        """Arm a Boost slot with its current schedule (the draft when it was reported off)."""
        boost = await self._async_ensure_boost(slot)
        settings = _settings_from_enabled_boost(boost) or self._boost_drafts[slot]
        await self.async_set_boost_schedule(
            slot,
            settings.start_time,
            settings.duration_minutes,
        )

    async def _async_write_timer(self, slot: TimerSlot, settings: TimerSettings) -> None:
        if slot == 1:
            await self.async_set_timer1(
                settings.on_time,
                settings.off_time,
                settings.sunrise_minutes,
                settings.sunset_minutes,
            )
        else:
            await self.async_set_timer2(
                settings.on_time,
                settings.off_time,
                settings.sunrise_minutes,
                settings.sunset_minutes,
            )

    async def _async_update_data(self) -> LightState:
        """Connect on demand, poll read-only state, sync clock if drifting, and disconnect."""
        now = dt_util.now()
        include_metadata = (
            self._last_metadata_refresh is None
            or (now - self._last_metadata_refresh) >= METADATA_REFRESH_INTERVAL
        )

        try:
            state = await self._client.poll_state(
                include_metadata=include_metadata,
                sync_clock_if_needed=True,
                now=now,
            )
        except DeviceBusyError as err:
            self._last_poll_busy = True
            if not self._busy_warning_logged:
                _LOGGER.warning(
                    "Twinstar controller %s is busy. The Twinstar app may be connected. "
                    "Will retry on the next poll",
                    self._device_name,
                )
                self._busy_warning_logged = True
            else:
                _LOGGER.debug(
                    "Twinstar controller %s is still busy: %s",
                    self._device_name,
                    err,
                )
            if self.data is None:
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="device_busy",
                ) from err
            return self.data
        except TwinstarError as err:
            raise UpdateFailed(
                f"Error communicating with {self._device_name}: {err}"
            ) from err

        self._bt_available = True
        self._last_poll_busy = False
        if self._busy_warning_logged:
            _LOGGER.debug(
                "Twinstar controller %s responded again after being busy",
                self._device_name,
            )
            self._busy_warning_logged = False

        if include_metadata:
            self._last_metadata_refresh = now
            if state.firmware is not None:
                self._last_firmware = state.firmware
            if state.username is not None:
                self._last_username = state.username
            if self._model_override is None:
                self._detected_product_type = self._client.capabilities.product_type

        await self._async_follow_device_timers(state)

        return replace(
            state,
            firmware=state.firmware or self._last_firmware,
            username=state.username if state.username is not None else self._last_username,
        )

    async def async_execute_command(
        self,
        action: Callable[[TwinstarClient], Awaitable[_T]],
        *,
        merge_state: Callable[[LightState, _T], LightState] | None = None,
    ) -> _T:
        """Execute a write+readback command, translate errors, and push readback state."""
        try:
            result = await action(self._client)
        except DeviceBusyError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="device_busy",
            ) from err
        except ForbiddenCommandError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="forbidden_command",
            ) from err
        except UnsupportedCommandError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="unsupported_command",
            ) from err
        except TwinstarError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        self._bt_available = True
        self._last_poll_busy = False
        self._busy_warning_logged = False

        if merge_state is not None:
            updated = merge_state(self.data or LightState(), result)
            await self._async_follow_device_timers(updated)
            self.async_set_updated_data(updated)
        elif isinstance(result, LightState):
            updated = merge_light_state(self.data, result)
            await self._async_follow_device_timers(updated)
            self.async_set_updated_data(updated)

        return result

    async def async_set_power(
        self,
        on: bool,
        *,
        brightness: int | None = None,
    ) -> LightState:
        """Turn the light on or off (optionally with brightness) and push readback state."""
        return await self.async_execute_command(
            lambda client: client.set_power(on, brightness=brightness)
        )

    async def async_set_brightness(self, level: int) -> int:
        """Set master brightness (0..100) and push readback state."""
        return await self.async_execute_command(
            lambda client: client.set_brightness(level),
            merge_state=lambda base, read_level: replace(base, brightness=read_level),
        )

    async def async_set_channels(
        self,
        channels: ColorChannels,
        *,
        brightness: int | None = None,
    ) -> LightState:
        """Set RGBW channels (and optional master brightness) and push readback state."""
        return await self.async_execute_command(
            lambda client: client.set_channels(channels, brightness=brightness)
        )

    async def async_set_timer1(
        self,
        on_time: time,
        off_time: time,
        sunrise_minutes: int = 0,
        sunset_minutes: int = 0,
    ) -> LightState:
        """Write Timer 1 (with Timer 2 restore guard) and push readback state."""
        return await self.async_execute_command(
            lambda client: client.set_timer1(
                on_time,
                off_time,
                sunrise_minutes,
                sunset_minutes,
            )
        )

    async def async_disable_timer1(self) -> TimerSchedule:
        """Disable Timer 1 and push readback state."""
        return await self.async_execute_command(
            lambda client: client.disable_timer1(),
            merge_state=lambda base, timer1: replace(base, timer1=timer1),
        )

    async def async_set_timer2(
        self,
        on_time: time,
        off_time: time,
        sunrise_minutes: int = 0,
        sunset_minutes: int = 0,
    ) -> TimerSchedule:
        """Write Timer 2 and push readback state."""
        return await self.async_execute_command(
            lambda client: client.set_timer2(
                on_time,
                off_time,
                sunrise_minutes,
                sunset_minutes,
            ),
            merge_state=lambda base, timer2: replace(base, timer2=timer2),
        )

    async def async_disable_timer2(self) -> TimerSchedule:
        """Disable Timer 2 and push readback state."""
        return await self.async_execute_command(
            lambda client: client.disable_timer2(),
            merge_state=lambda base, timer2: replace(base, timer2=timer2),
        )

    async def async_set_timer2_color(
        self,
        channels: ColorChannels | None,
    ) -> Timer2Color | None:
        """Set or disable Timer 2 custom color mix and push readback state."""
        return await self.async_execute_command(
            lambda client: client.set_timer2_color(channels),
            merge_state=lambda base, color: (
                replace(base, timer2_color=color) if color is not None else base
            ),
        )

    async def async_set_boost_schedule(
        self,
        slot: int,
        start_time: time,
        duration_minutes: int,
    ) -> BoostSchedule:
        """Set scheduled Boost slot 1 or 2 and push readback state."""
        return await self.async_execute_command(
            lambda client: client.set_boost_schedule(slot, start_time, duration_minutes),
            merge_state=lambda base, schedule: (
                replace(base, boost1=schedule)
                if slot == 1
                else replace(base, boost2=schedule)
            ),
        )

    async def async_disable_boost_schedule(self, slot: int) -> BoostSchedule:
        """Disable scheduled Boost slot 1 or 2 and push readback state."""
        return await self.async_execute_command(
            lambda client: client.disable_boost_schedule(slot),
            merge_state=lambda base, schedule: (
                replace(base, boost1=schedule)
                if slot == 1
                else replace(base, boost2=schedule)
            ),
        )

    async def async_sync_clock(self) -> datetime | None:
        """Write local time to the controller clock and push readback clock."""
        now = dt_util.now()
        return await self.async_execute_command(
            lambda client: client.sync_clock(now),
            merge_state=lambda base, read_clock: (
                replace(base, clock=read_clock) if read_clock is not None else base
            ),
        )

    async def async_send_raw_command(self, command: str) -> str:
        """Validate and send a raw ASCII command, returning the raw reply."""
        return await self.async_execute_command(
            lambda client: client.send_raw_command(command)
        )

    async def async_shutdown(self) -> None:
        """Unsubscribe Bluetooth callbacks, disconnect BLE client, and stop refreshes."""
        while self._unsub_callbacks:
            unsub = self._unsub_callbacks.pop()
            unsub()
        await self._client.disconnect()
        await super().async_shutdown()
