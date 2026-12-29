"""Async BLE client for Twinstar LightControl controllers."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime, time
from typing import Literal, Protocol, runtime_checkable

from bleak import BleakClient
from bleak.backends.device import BLEDevice
from bleak.exc import BleakError
from bleak_retry_connector import establish_connection

from .commands import (
    ALL_READ_ONLY_QUERIES,
    QUERY_BOOST1,
    QUERY_BOOST2,
    QUERY_BRIGHTNESS,
    QUERY_COLOR,
    QUERY_LIVE_STATUS,
    QUERY_POWER,
    QUERY_SCHEDULE_DAY,
    QUERY_SCHEDULE_LIST,
    QUERY_SCHEDULE_STATE,
    QUERY_TIMER1,
    QUERY_TIMER2,
    QUERY_TIMER2_COLOR,
    QUERY_USERNAME,
    QUERY_VERSION,
    build_boost_schedule_command,
    build_boost_schedule_off_command,
    build_brightness_command,
    build_clock_payload,
    build_levels_commands,
    build_power_command,
    build_timer1_command,
    build_timer1_off_command,
    build_timer2_color_command,
    build_timer2_color_off_command,
    build_timer2_command,
    build_timer2_off_command,
    build_turn_on_sequence,
    clock_target_uuid,
    encode_command,
    validate_safe_command,
)
from .errors import (
    DeviceBusyError,
    ForbiddenCommandError,
    MalformedReplyError,
    NoReplyError,
    NotTwinstarDeviceError,
    TwinstarConnectionError,
    TwinstarError,
    UnexpectedReplyError,
    UnsupportedCommandError,
)
from .models import (
    CLOCK_CHAR_UUID,
    READ_CHAR_UUID,
    SERVICE_UUID,
    WRITE_CHAR_UUID,
    ModelCapabilities,
    ProductType,
    get_capabilities,
    is_ota_characteristic,
    normalize_gatt_uuid,
    refine_product_type_from_version,
)
from .parser import (
    decode_reply,
    is_known_query,
    matches_reply_shape,
    parse_boost1_state,
    parse_boost2_state,
    parse_brightness,
    parse_clock,
    parse_color_values,
    parse_live_status,
    parse_power,
    parse_schedule_day,
    parse_schedule_list,
    parse_schedule_state,
    parse_timer1_state,
    parse_timer2_color,
    parse_timer2_state,
    parse_username,
    parse_version,
)
from .state import (
    BoostSchedule,
    ColorChannels,
    FirmwareVersion,
    LightState,
    LiveStatus,
    ScheduleDay,
    ScheduleList,
    Timer2Color,
    TimerSchedule,
)

_LOGGER = logging.getLogger(__name__)

CLOCK_DRIFT_THRESHOLD_SECONDS = 60.0


def _derive_boost_active(
    *,
    live_status: LiveStatus | None,
    boost1: BoostSchedule | None,
    boost2: BoostSchedule | None = None,
) -> bool | None:
    """Derive whether Boost is running, strictly from device readback fields.

    Prefers `BREM` in `livestatus`, then the active flag in `booststate` /
    `boost2state`.
    """
    if live_status is not None and live_status.boost_remaining_minutes is not None:
        return live_status.boost_remaining_minutes > 0
    active_flags = [
        slot.active
        for slot in (boost1, boost2)
        if slot is not None and slot.active is not None
    ]
    if active_flags:
        return any(active_flags)
    return None


class _GattCharacteristicLike(Protocol):
    @property
    def uuid(self) -> str: ...


class _GattServiceLike(Protocol):
    @property
    def uuid(self) -> str: ...

    @property
    def characteristics(self) -> Iterable[_GattCharacteristicLike]: ...


@runtime_checkable
class BleakClientLike(Protocol):
    """Minimal BleakClient protocol used by TwinstarClient for easy testing."""

    @property
    def is_connected(self) -> bool: ...

    @property
    def services(self) -> Iterable[_GattServiceLike]: ...

    async def disconnect(self) -> object: ...

    async def write_gatt_char(
        self,
        char_specifier: str,
        data: bytes | bytearray,
        response: bool = ...,
    ) -> None: ...

    async def read_gatt_char(self, char_specifier: str) -> bytearray: ...


DeviceProvider = Callable[[], BLEDevice | str | None]
ConnectFn = Callable[[BLEDevice | str], Awaitable[BleakClientLike]]


class TwinstarClient:
    """Serialized, connection-on-demand BLE client for a Twinstar LightControl device."""

    def __init__(
        self,
        device_provider: DeviceProvider,
        capabilities: ModelCapabilities | None = None,
        *,
        name: str = "Twinstar",
        connect_fn: ConnectFn | None = None,
        auto_refine_model: bool = True,
        idle_disconnect_seconds: float = 8.0,
        query_wait_seconds: float = 0.15,
        retry_wait_seconds: float = 0.10,
        max_retries: int = 3,
        power_settle_seconds: float = 5.0,
        power_settle_poll_seconds: float = 0.3,
    ) -> None:
        if idle_disconnect_seconds <= 0:
            raise ValueError("idle_disconnect_seconds must be positive")
        self._device_provider = device_provider
        self._capabilities = capabilities or get_capabilities(ProductType.PRO_V3)
        self._name = name
        self._connect_fn = connect_fn
        self._auto_refine_model = auto_refine_model
        self._idle_disconnect_seconds = idle_disconnect_seconds
        self._query_wait_seconds = query_wait_seconds
        self._retry_wait_seconds = retry_wait_seconds
        self._max_retries = max_retries
        self._power_settle_seconds = max(0.0, power_settle_seconds)
        self._power_settle_poll_seconds = max(0.01, power_settle_poll_seconds)

        self._lock = asyncio.Lock()
        self._client: BleakClientLike | None = None
        self._last_read_bytes: bytes | None = None
        self._unsupported_queries: set[str] = set()
        self._firmware: FirmwareVersion | None = None
        self._activity_seq: int = 0
        self._idle_timer: asyncio.TimerHandle | None = None
        self._idle_disconnect_task: asyncio.Task[None] | None = None

    @property
    def capabilities(self) -> ModelCapabilities:
        """Return the active controller capability profile."""
        return self._capabilities

    @capabilities.setter
    def capabilities(self, value: ModelCapabilities) -> None:
        self._capabilities = value

    @property
    def is_connected(self) -> bool:
        """Return True while this client holds an active BLE connection."""
        return self._client is not None and bool(self._client.is_connected)

    @property
    def unsupported_queries(self) -> frozenset[str]:
        """Return queries observed to give no reply on the current firmware."""
        return frozenset(self._unsupported_queries)

    @property
    def firmware(self) -> FirmwareVersion | None:
        """Return the last observed firmware version, if known."""
        return self._firmware

    @property
    def idle_disconnect_seconds(self) -> float:
        """Return the idle disconnect timeout in seconds."""
        return self._idle_disconnect_seconds

    @idle_disconnect_seconds.setter
    def idle_disconnect_seconds(self, value: float) -> None:
        if value <= 0:
            raise ValueError("idle_disconnect_seconds must be positive")
        self._idle_disconnect_seconds = value

    def reset_unsupported_queries(self) -> None:
        """Clear cached unsupported queries so they will be probed again."""
        self._unsupported_queries.clear()

    def _cancel_idle_timer(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def _schedule_idle_disconnect(self) -> None:
        self._cancel_idle_timer()
        seq = self._activity_seq
        loop = asyncio.get_running_loop()

        def _on_idle() -> None:
            self._idle_timer = None
            task = loop.create_task(self._idle_disconnect_if_unchanged(seq))
            self._idle_disconnect_task = task

            def _clear_task(done_task: asyncio.Task[None]) -> None:
                if self._idle_disconnect_task is done_task:
                    self._idle_disconnect_task = None
                if not done_task.cancelled():
                    exc = done_task.exception()
                    if exc is not None:
                        _LOGGER.debug("Idle disconnect error for %s: %s", self._name, exc)

            task.add_done_callback(_clear_task)

        self._idle_timer = loop.call_later(self._idle_disconnect_seconds, _on_idle)

    async def _idle_disconnect_if_unchanged(self, expected_seq: int) -> None:
        async with self._lock:
            if self._activity_seq != expected_seq:
                return
            _LOGGER.debug(
                "Idle window (%.2fs) elapsed for %s, disconnecting",
                self._idle_disconnect_seconds,
                self._name,
            )
            await self._disconnect_locked()

    async def _default_connect(self, device: BLEDevice | str) -> BleakClientLike:
        if isinstance(device, BLEDevice):

            def _ble_device_callback() -> BLEDevice:
                refreshed = self._device_provider()
                if isinstance(refreshed, BLEDevice):
                    return refreshed
                return device

            client = await establish_connection(
                BleakClient,
                device,
                self._name,
                ble_device_callback=_ble_device_callback,
            )
            return client

        raw_client = BleakClient(device)
        await raw_client.connect()
        return raw_client

    def _has_characteristic(self, client: BleakClientLike, target_uuid: str) -> bool:
        expected = normalize_gatt_uuid(target_uuid)
        for service in client.services:
            if normalize_gatt_uuid(service.uuid) != SERVICE_UUID:
                continue
            for char in service.characteristics:
                if normalize_gatt_uuid(char.uuid) == expected:
                    return True
        return False

    def _verify_gatt_layout(self, client: BleakClientLike) -> None:
        has_service = False
        has_write = False
        has_read = False
        for service in client.services:
            if normalize_gatt_uuid(service.uuid) != SERVICE_UUID:
                continue
            has_service = True
            for char in service.characteristics:
                char_uuid = normalize_gatt_uuid(char.uuid)
                if char_uuid == WRITE_CHAR_UUID:
                    has_write = True
                elif char_uuid == READ_CHAR_UUID:
                    has_read = True

        if not (has_service and has_write and has_read):
            raise NotTwinstarDeviceError(
                f"Device {self._name} is missing Twinstar GATT service 0x0180 "
                f"with characteristics 0xdead and 0xfef4"
            )

    async def _ensure_connected_locked(self) -> BleakClientLike:
        if self._client is not None and self._client.is_connected:
            return self._client

        self._client = None
        self._last_read_bytes = None

        device = self._device_provider()
        if device is None:
            raise DeviceBusyError(
                f"{self._name} is not advertising. The Twinstar app may be connected"
            )

        connector = self._connect_fn or self._default_connect
        try:
            client = await connector(device)
        except TwinstarError:
            raise
        except (BleakError, TimeoutError, OSError) as err:
            raise DeviceBusyError(
                f"Could not connect to {self._name}: {err}"
            ) from err

        try:
            self._verify_gatt_layout(client)
        except BaseException:
            with contextlib.suppress(Exception):
                await client.disconnect()
            raise

        self._client = client
        self._last_read_bytes = None
        _LOGGER.debug("Connected to %s", self._name)
        return client

    async def _disconnect_locked(self) -> None:
        self._cancel_idle_timer()
        client = self._client
        self._client = None
        self._last_read_bytes = None
        if client is not None:
            with contextlib.suppress(Exception):
                if client.is_connected:
                    await client.disconnect()
            _LOGGER.debug("Disconnected from %s", self._name)

    async def disconnect(self) -> None:
        """Explicitly disconnect from the controller and cancel any idle timer."""
        self._cancel_idle_timer()
        async with self._lock:
            self._activity_seq += 1
            await self._disconnect_locked()

    async def _write_gatt_char(
        self,
        client: BleakClientLike,
        char_uuid: str,
        payload: bytes,
        *,
        response: bool = True,
    ) -> None:
        if is_ota_characteristic(char_uuid):
            raise ForbiddenCommandError(
                "Writing to OTA characteristic 0xfeed is strictly forbidden"
            )
        _LOGGER.debug("GATT write %s <- %r", char_uuid, payload)
        try:
            await client.write_gatt_char(char_uuid, payload, response=response)
        except TwinstarError:
            raise
        except (BleakError, TimeoutError, OSError) as err:
            raise TwinstarConnectionError(
                f"BLE write to {char_uuid} failed: {err}"
            ) from err
        if normalize_gatt_uuid(char_uuid) == WRITE_CHAR_UUID:
            self._last_read_bytes = None

    async def _read_gatt_char(
        self,
        client: BleakClientLike,
        char_uuid: str,
    ) -> bytes:
        try:
            data = bytes(await client.read_gatt_char(char_uuid))
        except TwinstarError:
            raise
        except (BleakError, TimeoutError, OSError) as err:
            raise TwinstarConnectionError(
                f"BLE read from {char_uuid} failed: {err}"
            ) from err
        _LOGGER.debug("GATT read %s -> %r", char_uuid, data)
        return data

    async def _write_command_locked(
        self,
        client: BleakClientLike,
        command: str,
    ) -> None:
        payload = encode_command(command, self._capabilities)
        await self._write_gatt_char(client, WRITE_CHAR_UUID, payload, response=True)

    async def _prime_for_query_locked(
        self,
        client: BleakClientLike,
        query: str,
    ) -> bytes:
        if query == QUERY_VERSION:
            primers: tuple[str, ...] = (QUERY_POWER, QUERY_BRIGHTNESS)
        elif query == QUERY_POWER:
            primers = (QUERY_VERSION, QUERY_BRIGHTNESS)
        else:
            primers = (QUERY_VERSION, QUERY_POWER)

        raw = self._last_read_bytes or b""
        for primer in primers:
            _LOGGER.debug(
                "Priming 0xfef4 with %r before %r to avoid stale same-shape reply",
                primer,
                query,
            )
            await self._write_command_locked(client, primer)
            await asyncio.sleep(self._query_wait_seconds)
            raw = await self._read_gatt_char(client, READ_CHAR_UUID)
            self._last_read_bytes = raw
            for _ in range(self._max_retries):
                if matches_reply_shape(primer, raw):
                    break
                await asyncio.sleep(self._retry_wait_seconds)
                raw = await self._read_gatt_char(client, READ_CHAR_UUID)
                self._last_read_bytes = raw
            if not matches_reply_shape(query, raw):
                return raw

        raise NoReplyError(
            f"Primer queries failed to clear stale same-shape 0xfef4 reply "
            f"({raw!r}) before querying {query!r}"
        )

    async def _query_locked(
        self,
        client: BleakClientLike,
        query: str,
    ) -> str:
        validate_safe_command(query)
        normalized_query = query.strip()
        known = is_known_query(normalized_query)

        if self._last_read_bytes is None:
            self._last_read_bytes = await self._read_gatt_char(client, READ_CHAR_UUID)

        pre_bytes = self._last_read_bytes
        if known and matches_reply_shape(normalized_query, pre_bytes):
            pre_bytes = await self._prime_for_query_locked(client, normalized_query)

        await self._write_command_locked(client, normalized_query)
        await asyncio.sleep(self._query_wait_seconds)

        raw = await self._read_gatt_char(client, READ_CHAR_UUID)
        self._last_read_bytes = raw

        if not known:
            return decode_reply(raw)

        if matches_reply_shape(normalized_query, raw):
            return decode_reply(raw)

        for attempt in range(1, self._max_retries + 1):
            _LOGGER.debug(
                "Reply %r did not match shape for %r (retry %d/%d)",
                raw,
                normalized_query,
                attempt,
                self._max_retries,
            )
            await asyncio.sleep(self._retry_wait_seconds)
            raw = await self._read_gatt_char(client, READ_CHAR_UUID)
            self._last_read_bytes = raw
            if matches_reply_shape(normalized_query, raw):
                return decode_reply(raw)

        if raw == pre_bytes:
            raise NoReplyError(
                f"No reply received for query {normalized_query!r}, 0xfef4 stayed {raw!r}"
            )
        raise UnexpectedReplyError(
            f"Unexpected reply {raw!r} for query {normalized_query!r} "
            f"after {self._max_retries} retries"
        )

    def _record_firmware(self, firmware: FirmwareVersion) -> None:
        if self._firmware is not None and self._firmware.raw != firmware.raw:
            _LOGGER.debug(
                "Firmware changed from %s to %s, clearing unsupported queries cache",
                self._firmware.raw,
                firmware.raw,
            )
            self._unsupported_queries.clear()
        self._firmware = firmware
        if self._auto_refine_model:
            refined = refine_product_type_from_version(
                self._capabilities.product_type,
                firmware,
            )
            if refined != self._capabilities.product_type:
                _LOGGER.debug(
                    "Refined controller model from %s to %s based on firmware %s",
                    self._capabilities.product_type,
                    refined,
                    firmware.raw,
                )
                self._capabilities = get_capabilities(refined)

    async def _read_clock_locked(self, client: BleakClientLike) -> datetime | None:
        if not self._capabilities.clock_via_characteristic:
            return None
        if not self._has_characteristic(client, CLOCK_CHAR_UUID):
            return None
        raw = await self._read_gatt_char(client, CLOCK_CHAR_UUID)
        try:
            return parse_clock(raw)
        except MalformedReplyError as err:
            _LOGGER.debug("Ignoring malformed clock read from 0xfef5: %s", err)
            return None

    async def _sync_clock_locked(
        self,
        client: BleakClientLike,
        target: datetime,
    ) -> datetime | None:
        target_uuid = clock_target_uuid(self._capabilities)
        payload = build_clock_payload(target, self._capabilities)
        await self._write_gatt_char(client, target_uuid, payload, response=True)
        if not self._capabilities.clock_via_characteristic:
            return None
        await asyncio.sleep(self._query_wait_seconds)
        raw = await self._read_gatt_char(client, CLOCK_CHAR_UUID)
        return parse_clock(raw)

    async def verify_device(self) -> FirmwareVersion:
        """Connect, verify Twinstar GATT layout, read firmware version, and disconnect."""
        async with self._lock:
            self._cancel_idle_timer()
            self._activity_seq += 1
            try:
                client = await self._ensure_connected_locked()
                reply = await self._query_locked(client, QUERY_VERSION)
                firmware = parse_version(reply)
                self._record_firmware(firmware)
                return firmware
            finally:
                await self._disconnect_locked()

    async def poll_state(
        self,
        *,
        include_metadata: bool = False,
        include_schedule_details: bool = False,
        sync_clock_if_needed: bool = False,
        now: datetime | None = None,
    ) -> LightState:
        """Connect, poll read-only state, optionally sync drifting clock, and disconnect."""
        async with self._lock:
            self._cancel_idle_timer()
            self._activity_seq += 1
            try:
                client = await self._ensure_connected_locked()
                attempted = 0
                answered = 0
                newly_unsupported: set[str] = set()

                async def _run_optional(query: str) -> str | None:
                    nonlocal attempted, answered
                    if query in self._unsupported_queries:
                        return None
                    attempted += 1
                    try:
                        reply = await self._query_locked(client, query)
                    except NoReplyError:
                        _LOGGER.debug(
                            "Query %r returned no reply on %s, buffering as unsupported",
                            query,
                            self._name,
                        )
                        newly_unsupported.add(query)
                        return None
                    answered += 1
                    return reply

                firmware: FirmwareVersion | None = self._firmware
                username: str | None = None
                if include_metadata:
                    ver_reply = await _run_optional(QUERY_VERSION)
                    if ver_reply is not None:
                        firmware = parse_version(ver_reply)
                        self._record_firmware(firmware)
                    user_reply = await _run_optional(QUERY_USERNAME)
                    if user_reply is not None:
                        username = parse_username(user_reply)

                caps = self._capabilities

                power: bool | None = None
                power_reply = await _run_optional(QUERY_POWER)
                if power_reply is not None:
                    power = parse_power(power_reply)

                brightness: int | None = None
                bright_reply = await _run_optional(QUERY_BRIGHTNESS)
                if bright_reply is not None:
                    brightness = parse_brightness(bright_reply)

                channels: ColorChannels | None = None
                if caps.has_rgbw:
                    color_reply = await _run_optional(QUERY_COLOR)
                    if color_reply is not None:
                        channels = parse_color_values(color_reply)

                timer1: TimerSchedule | None = None
                if caps.has_timer1:
                    t1_reply = await _run_optional(QUERY_TIMER1)
                    if t1_reply is not None:
                        timer1 = parse_timer1_state(t1_reply)

                timer2: TimerSchedule | None = None
                if caps.has_timer2:
                    t2_reply = await _run_optional(QUERY_TIMER2)
                    if t2_reply is not None:
                        timer2 = parse_timer2_state(t2_reply)

                timer2_color: Timer2Color | None = None
                if caps.has_timer2_color:
                    t2c_reply = await _run_optional(QUERY_TIMER2_COLOR)
                    if t2c_reply is not None:
                        timer2_color = parse_timer2_color(t2c_reply)

                boost1: BoostSchedule | None = None
                if caps.has_boost and caps.boost_slots >= 1:
                    b1_reply = await _run_optional(QUERY_BOOST1)
                    if b1_reply is not None:
                        boost1 = parse_boost1_state(b1_reply)

                boost2: BoostSchedule | None = None
                if caps.has_boost and caps.boost_slots >= 2:
                    b2_reply = await _run_optional(QUERY_BOOST2)
                    if b2_reply is not None:
                        boost2 = parse_boost2_state(b2_reply)

                schedule_enabled: bool | None = None
                sch_reply = await _run_optional(QUERY_SCHEDULE_STATE)
                if sch_reply is not None:
                    schedule_enabled = parse_schedule_state(sch_reply)

                schedule_day: ScheduleDay | None = None
                schedule_list: ScheduleList | None = None
                if include_schedule_details:
                    schday_reply = await _run_optional(QUERY_SCHEDULE_DAY)
                    if schday_reply is not None:
                        schedule_day = parse_schedule_day(schday_reply)
                    schlist_reply = await _run_optional(QUERY_SCHEDULE_LIST)
                    if schlist_reply is not None:
                        schedule_list = parse_schedule_list(schlist_reply)

                live_status: LiveStatus | None = None
                live_reply = await _run_optional(QUERY_LIVE_STATUS)
                if live_reply is not None:
                    live_status = parse_live_status(live_reply)

                if attempted > 0 and answered == 0:
                    raise NoReplyError(
                        f"Controller {self._name} did not answer any poll queries"
                    )
                if newly_unsupported:
                    self._unsupported_queries.update(newly_unsupported)

                clock = await self._read_clock_locked(client)
                if sync_clock_if_needed and caps.clock_via_characteristic and clock is not None:
                    target_now = (now or datetime.now()).replace(tzinfo=None)
                    drift = abs((clock - target_now).total_seconds())
                    if drift > CLOCK_DRIFT_THRESHOLD_SECONDS:
                        _LOGGER.debug(
                            "Clock drift on %s is %.1fs (> %.0fs), syncing clock",
                            self._name,
                            drift,
                            CLOCK_DRIFT_THRESHOLD_SECONDS,
                        )
                        clock = await self._sync_clock_locked(client, target_now)

                boost_active = _derive_boost_active(
                    live_status=live_status,
                    boost1=boost1,
                    boost2=boost2,
                )

                return LightState(
                    power=power,
                    brightness=brightness,
                    channels=channels,
                    timer1=timer1,
                    timer2=timer2,
                    timer2_color=timer2_color,
                    boost1=boost1,
                    boost2=boost2,
                    boost_active=boost_active,
                    schedule_enabled=schedule_enabled,
                    schedule_day=schedule_day,
                    schedule_list=schedule_list,
                    live_status=live_status,
                    firmware=firmware,
                    username=username,
                    clock=clock,
                )
            finally:
                await self._disconnect_locked()

    async def dump_report_queries(self) -> tuple[dict[str, str | None], datetime | None]:
        """Run every read-only query from PROTOCOL.md and read clock, then disconnect.

        Strictly read-only: never sends any set command.
        """
        async with self._lock:
            self._cancel_idle_timer()
            self._activity_seq += 1
            try:
                client = await self._ensure_connected_locked()
                results: dict[str, str | None] = {}
                for query in ALL_READ_ONLY_QUERIES:
                    try:
                        reply = await self._query_locked(client, query)
                    except NoReplyError:
                        results[query] = None
                    else:
                        results[query] = reply
                        if query == QUERY_VERSION:
                            self._record_firmware(parse_version(reply))
                clock = await self._read_clock_locked(client)
                return results, clock
            finally:
                await self._disconnect_locked()

    async def _read_query[T](self, query: str, parser: Callable[[str], T]) -> T:
        """Run one read-only query on the active or on-demand connection and parse it."""
        async with self._lock:
            self._cancel_idle_timer()
            self._activity_seq += 1
            try:
                client = await self._ensure_connected_locked()
                reply = await self._query_locked(client, query)
                parsed = parser(reply)
                self._unsupported_queries.discard(query)
            except BaseException:
                await self._disconnect_locked()
                raise
            self._schedule_idle_disconnect()
            return parsed

    async def get_version(self) -> FirmwareVersion:
        """Query firmware version using the active or on-demand connection."""
        firmware = await self._read_query(QUERY_VERSION, parse_version)
        self._record_firmware(firmware)
        return firmware

    async def get_channels(self) -> ColorChannels:
        """Query current RGBW channel levels from `colorvalues`."""
        if not self._capabilities.has_rgbw:
            raise UnsupportedCommandError(
                f"{self._capabilities.model_name} does not support RGBW channel control"
            )
        return await self._read_query(QUERY_COLOR, parse_color_values)

    async def get_timer(self, slot: Literal[1, 2]) -> TimerSchedule:
        """Query Timer 1 or Timer 2 state from `timerstate` or `timer2state`."""
        if slot == 1:
            if not self._capabilities.has_timer1:
                raise UnsupportedCommandError(
                    f"{self._capabilities.model_name} does not support Timer 1"
                )
            return await self._read_query(QUERY_TIMER1, parse_timer1_state)
        if not self._capabilities.has_timer2:
            raise UnsupportedCommandError(
                f"{self._capabilities.model_name} does not support Timer 2"
            )
        return await self._read_query(QUERY_TIMER2, parse_timer2_state)

    async def get_timer2_color(self) -> Timer2Color:
        """Query Timer 2 custom color mix from `timer2color`."""
        if not self._capabilities.has_timer2_color:
            raise UnsupportedCommandError(
                f"{self._capabilities.model_name} does not support Timer 2 custom color"
            )
        return await self._read_query(QUERY_TIMER2_COLOR, parse_timer2_color)

    async def get_boost_schedule(self, slot: Literal[1, 2]) -> BoostSchedule:
        """Query scheduled Boost slot 1 or 2 state from `booststate` or `boost2state`."""
        if not self._capabilities.has_boost or slot > self._capabilities.boost_slots:
            raise UnsupportedCommandError(
                f"{self._capabilities.model_name} does not support Boost slot {slot}"
            )
        if slot == 1:
            return await self._read_query(QUERY_BOOST1, parse_boost1_state)
        return await self._read_query(QUERY_BOOST2, parse_boost2_state)

    async def read_reply_characteristic(self) -> str:
        """Read `0xfef4` without writing any command."""
        async with self._lock:
            self._cancel_idle_timer()
            self._activity_seq += 1
            try:
                client = await self._ensure_connected_locked()
                raw = await self._read_gatt_char(client, READ_CHAR_UUID)
                self._last_read_bytes = raw
                decoded = decode_reply(raw)
            except BaseException:
                await self._disconnect_locked()
                raise
            self._schedule_idle_disconnect()
            return decoded

    async def read_clock(self) -> datetime:
        """Read and parse the controller clock from `0xfef5`."""
        if not self._capabilities.clock_via_characteristic:
            raise UnsupportedCommandError(
                f"{self._capabilities.model_name} does not expose a readable clock characteristic"
            )
        async with self._lock:
            self._cancel_idle_timer()
            self._activity_seq += 1
            try:
                client = await self._ensure_connected_locked()
                raw = await self._read_gatt_char(client, CLOCK_CHAR_UUID)
                clock = parse_clock(raw)
            except BaseException:
                await self._disconnect_locked()
                raise
            self._schedule_idle_disconnect()
            return clock

    async def set_power(
        self,
        on: bool,
        *,
        brightness: int | None = None,
    ) -> LightState:
        """Turn the light on or off (with optional target brightness) and read back state."""
        if on:
            commands = build_turn_on_sequence(self._capabilities, brightness=brightness)
        else:
            commands = [build_power_command(False, self._capabilities)]

        async with self._lock:
            self._cancel_idle_timer()
            self._activity_seq += 1
            try:
                client = await self._ensure_connected_locked()
                for cmd in commands:
                    await self._write_command_locked(client, cmd)
                    await asyncio.sleep(self._query_wait_seconds)

                power = await self._read_settled_power_locked(client, on)
                # Always read brightness after ON. While the light is off after a
                # timer sunset it reports `brightlevel` 0, then comes back at its
                # remembered level, so the last polled value can be wrong.
                read_brightness: int | None = None
                if on:
                    read_brightness = parse_brightness(
                        await self._query_locked(client, QUERY_BRIGHTNESS)
                    )
            except BaseException:
                await self._disconnect_locked()
                raise
            self._schedule_idle_disconnect()
            return LightState(power=power, brightness=read_brightness)

    async def _read_settled_power_locked(
        self,
        client: BleakClientLike,
        expected: bool,
    ) -> bool:
        """Read `powerstatus` until it matches the requested state or the settle window ends.

        Hardware (Pro v3, firmware 3.0.0_c2) fades out on `OFF` and keeps reporting
        `ON` until the fade finishes. It reported `OFF` within 0.6 s from 2%
        brightness, 1.3 s from 30%, and 2.7 s from 100%. `ON` reports immediately.
        A single early read would leave the light showing on after it was turned off.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._power_settle_seconds
        while True:
            power = parse_power(await self._query_locked(client, QUERY_POWER))
            if power == expected:
                return power
            if loop.time() >= deadline:
                _LOGGER.debug(
                    "%s still reports power=%s after %.1fs (requested %s)",
                    self._name,
                    power,
                    self._power_settle_seconds,
                    expected,
                )
                return power
            await asyncio.sleep(self._power_settle_poll_seconds)

    async def set_brightness(self, level: int) -> int:
        """Set master brightness (`A<0-100>`) and return the read-back brightness."""
        cmd = build_brightness_command(level)
        async with self._lock:
            self._cancel_idle_timer()
            self._activity_seq += 1
            try:
                client = await self._ensure_connected_locked()
                await self._write_command_locked(client, cmd)
                await asyncio.sleep(self._query_wait_seconds)
                read_level = parse_brightness(
                    await self._query_locked(client, QUERY_BRIGHTNESS)
                )
            except BaseException:
                await self._disconnect_locked()
                raise
            self._schedule_idle_disconnect()
            return read_level

    async def set_channels(
        self,
        channels: ColorChannels,
        *,
        brightness: int | None = None,
    ) -> LightState:
        """Set RGBW channels (and optional master brightness) and read back levels."""
        commands = build_levels_commands(
            self._capabilities,
            brightness=brightness,
            channels=channels,
        )
        async with self._lock:
            self._cancel_idle_timer()
            self._activity_seq += 1
            try:
                client = await self._ensure_connected_locked()
                for cmd in commands:
                    await self._write_command_locked(client, cmd)
                    await asyncio.sleep(self._query_wait_seconds)

                read_channels = parse_color_values(
                    await self._query_locked(client, QUERY_COLOR)
                )
                read_brightness: int | None = None
                if brightness is not None:
                    read_brightness = parse_brightness(
                        await self._query_locked(client, QUERY_BRIGHTNESS)
                    )
            except BaseException:
                await self._disconnect_locked()
                raise
            self._schedule_idle_disconnect()
            return LightState(brightness=read_brightness, channels=read_channels)

    async def _write_timer1_with_timer2_guard_locked(
        self,
        client: BleakClientLike,
        command: str,
    ) -> LightState:
        caps = self._capabilities

        prev_timer2: TimerSchedule | None = None
        prev_timer2_color: Timer2Color | None = None
        if caps.has_timer2 and caps.timer1_clears_timer2:
            if QUERY_TIMER2 not in self._unsupported_queries:
                with contextlib.suppress(NoReplyError):
                    prev_timer2 = parse_timer2_state(
                        await self._query_locked(client, QUERY_TIMER2)
                    )
            if (
                prev_timer2 is not None
                and prev_timer2.enabled
                and caps.has_timer2_color
                and QUERY_TIMER2_COLOR not in self._unsupported_queries
            ):
                try:
                    prev_timer2_color = parse_timer2_color(
                        await self._query_locked(client, QUERY_TIMER2_COLOR)
                    )
                except NoReplyError:
                    self._unsupported_queries.add(QUERY_TIMER2_COLOR)

        await self._write_command_locked(client, command)
        await asyncio.sleep(self._query_wait_seconds)
        read_timer1 = parse_timer1_state(
            await self._query_locked(client, QUERY_TIMER1)
        )

        read_timer2: TimerSchedule | None = None
        read_timer2_color: Timer2Color | None = None
        if prev_timer2 is not None and prev_timer2.enabled:
            read_timer2 = parse_timer2_state(
                await self._query_locked(client, QUERY_TIMER2)
            )
            if (
                not read_timer2.enabled
                and prev_timer2.on_time is not None
                and prev_timer2.off_time is not None
            ):
                _LOGGER.debug(
                    "Timer 1 write (%s) cleared Timer 2 on %s, restoring Timer 2",
                    command,
                    self._name,
                )
                restore_t2_cmd = build_timer2_command(
                    prev_timer2.on_time,
                    prev_timer2.off_time,
                    prev_timer2.sunrise_minutes,
                    prev_timer2.sunset_minutes,
                    caps=caps,
                )
                await self._write_command_locked(client, restore_t2_cmd)
                await asyncio.sleep(self._query_wait_seconds)

                if (
                    prev_timer2_color is not None
                    and prev_timer2_color.enabled
                    and prev_timer2_color.channels is not None
                ):
                    restore_t2c_cmd = build_timer2_color_command(
                        prev_timer2_color.channels,
                        caps,
                    )
                    await self._write_command_locked(client, restore_t2c_cmd)
                    await asyncio.sleep(self._query_wait_seconds)

                read_timer2 = parse_timer2_state(
                    await self._query_locked(client, QUERY_TIMER2)
                )
                if (
                    prev_timer2_color is not None
                    and prev_timer2_color.enabled
                    and QUERY_TIMER2_COLOR not in self._unsupported_queries
                ):
                    try:
                        read_timer2_color = parse_timer2_color(
                            await self._query_locked(client, QUERY_TIMER2_COLOR)
                        )
                    except NoReplyError:
                        self._unsupported_queries.add(QUERY_TIMER2_COLOR)

        return LightState(
            timer1=read_timer1,
            timer2=read_timer2,
            timer2_color=read_timer2_color,
        )

    async def set_timer1(
        self,
        on_time: time,
        off_time: time,
        sunrise_minutes: int = 0,
        sunset_minutes: int = 0,
    ) -> LightState:
        """Write Timer 1, automatically restoring Timer 2 (and its color) if wiped."""
        t1_cmd = build_timer1_command(on_time, off_time, sunrise_minutes, sunset_minutes)
        async with self._lock:
            self._cancel_idle_timer()
            self._activity_seq += 1
            try:
                client = await self._ensure_connected_locked()
                result = await self._write_timer1_with_timer2_guard_locked(client, t1_cmd)
            except BaseException:
                await self._disconnect_locked()
                raise
            self._schedule_idle_disconnect()
            return result

    async def disable_timer1(self) -> TimerSchedule:
        """Disable Timer 1, restoring Timer 2 if wiped, and return Timer 1 state."""
        cmd = build_timer1_off_command()
        async with self._lock:
            self._cancel_idle_timer()
            self._activity_seq += 1
            try:
                client = await self._ensure_connected_locked()
                result = await self._write_timer1_with_timer2_guard_locked(client, cmd)
                assert result.timer1 is not None
                state = result.timer1
            except BaseException:
                await self._disconnect_locked()
                raise
            self._schedule_idle_disconnect()
            return state

    async def set_timer2(
        self,
        on_time: time,
        off_time: time,
        sunrise_minutes: int = 0,
        sunset_minutes: int = 0,
    ) -> TimerSchedule:
        """Write Timer 2 and return the read-back Timer 2 state."""
        cmd = build_timer2_command(
            on_time,
            off_time,
            sunrise_minutes,
            sunset_minutes,
            caps=self._capabilities,
        )
        async with self._lock:
            self._cancel_idle_timer()
            self._activity_seq += 1
            try:
                client = await self._ensure_connected_locked()
                await self._write_command_locked(client, cmd)
                await asyncio.sleep(self._query_wait_seconds)
                state = parse_timer2_state(await self._query_locked(client, QUERY_TIMER2))
            except BaseException:
                await self._disconnect_locked()
                raise
            self._schedule_idle_disconnect()
            return state

    async def disable_timer2(self) -> TimerSchedule:
        """Disable Timer 2 and return the read-back Timer 2 state."""
        cmd = build_timer2_off_command(self._capabilities)
        async with self._lock:
            self._cancel_idle_timer()
            self._activity_seq += 1
            try:
                client = await self._ensure_connected_locked()
                await self._write_command_locked(client, cmd)
                await asyncio.sleep(self._query_wait_seconds)
                state = parse_timer2_state(await self._query_locked(client, QUERY_TIMER2))
            except BaseException:
                await self._disconnect_locked()
                raise
            self._schedule_idle_disconnect()
            return state

    async def set_timer2_color(
        self,
        channels: ColorChannels | None,
    ) -> Timer2Color | None:
        """Enable or disable Timer 2 custom color mix and read back if supported."""
        if channels is not None:
            cmd = build_timer2_color_command(channels, self._capabilities)
        else:
            cmd = build_timer2_color_off_command(self._capabilities)

        async with self._lock:
            self._cancel_idle_timer()
            self._activity_seq += 1
            try:
                client = await self._ensure_connected_locked()
                await self._write_command_locked(client, cmd)
                await asyncio.sleep(self._query_wait_seconds)
                read_color: Timer2Color | None = None
                try:
                    read_color = parse_timer2_color(
                        await self._query_locked(client, QUERY_TIMER2_COLOR)
                    )
                    self._unsupported_queries.discard(QUERY_TIMER2_COLOR)
                except NoReplyError:
                    self._unsupported_queries.add(QUERY_TIMER2_COLOR)
            except BaseException:
                await self._disconnect_locked()
                raise
            self._schedule_idle_disconnect()
            return read_color

    async def set_boost_schedule(
        self,
        slot: int,
        start_time: time,
        duration_minutes: int,
    ) -> BoostSchedule:
        """Set scheduled Boost slot 1 or 2 and return the read-back BoostSchedule."""
        cmd = build_boost_schedule_command(
            slot,
            start_time,
            duration_minutes,
            self._capabilities,
        )
        query = QUERY_BOOST1 if slot == 1 else QUERY_BOOST2
        parser = parse_boost1_state if slot == 1 else parse_boost2_state
        async with self._lock:
            self._cancel_idle_timer()
            self._activity_seq += 1
            try:
                client = await self._ensure_connected_locked()
                await self._write_command_locked(client, cmd)
                await asyncio.sleep(self._query_wait_seconds)
                state = parser(await self._query_locked(client, query))
            except BaseException:
                await self._disconnect_locked()
                raise
            self._schedule_idle_disconnect()
            return state

    async def disable_boost_schedule(self, slot: int) -> BoostSchedule:
        """Disable scheduled Boost slot 1 or 2 and return the read-back BoostSchedule."""
        cmd = build_boost_schedule_off_command(slot, self._capabilities)
        query = QUERY_BOOST1 if slot == 1 else QUERY_BOOST2
        parser = parse_boost1_state if slot == 1 else parse_boost2_state
        async with self._lock:
            self._cancel_idle_timer()
            self._activity_seq += 1
            try:
                client = await self._ensure_connected_locked()
                await self._write_command_locked(client, cmd)
                await asyncio.sleep(self._query_wait_seconds)
                state = parser(await self._query_locked(client, query))
            except BaseException:
                await self._disconnect_locked()
                raise
            self._schedule_idle_disconnect()
            return state

    async def sync_clock(self, now: datetime | None = None) -> datetime | None:
        """Write local time to the controller clock and read it back when supported."""
        target = (now or datetime.now()).replace(tzinfo=None)
        async with self._lock:
            self._cancel_idle_timer()
            self._activity_seq += 1
            try:
                client = await self._ensure_connected_locked()
                read_clock = await self._sync_clock_locked(client, target)
            except BaseException:
                await self._disconnect_locked()
                raise
            self._schedule_idle_disconnect()
            return read_clock

    async def send_raw_command(self, command: str) -> str:
        """Validate and send a raw ASCII command, returning the decoded reply from `0xfef4`.

        Refuses `OTA:*`, `PCut*`, `TOffAll`, and `SCH:RESET` before touching BLE.
        """
        validate_safe_command(command)
        normalized = command.strip()
        async with self._lock:
            self._cancel_idle_timer()
            self._activity_seq += 1
            try:
                client = await self._ensure_connected_locked()
                if is_known_query(normalized):
                    reply = await self._query_locked(client, normalized)
                else:
                    await self._write_command_locked(client, normalized)
                    await asyncio.sleep(self._query_wait_seconds)
                    raw = await self._read_gatt_char(client, READ_CHAR_UUID)
                    self._last_read_bytes = raw
                    reply = decode_reply(raw)
            except BaseException:
                await self._disconnect_locked()
                raise
            self._schedule_idle_disconnect()
            return reply
