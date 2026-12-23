"""Reusable Bleak-compatible fake Twinstar LightControl BLE device state machine.

Implements the GATT layout, reply formats, dialect differences, and hardware quirks
documented in PROTOCOL.md for all 9 controller profiles without touching real BLE.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from bleak.exc import BleakError

SERVICE_UUID = "00000180-0000-1000-8000-00805f9b34fb"
WRITE_CHAR_UUID = "0000dead-0000-1000-8000-00805f9b34fb"
READ_CHAR_UUID = "0000fef4-0000-1000-8000-00805f9b34fb"
CLOCK_CHAR_UUID = "0000fef5-0000-1000-8000-00805f9b34fb"
OTA_CHAR_UUID = "0000feed-0000-1000-8000-00805f9b34fb"
CCCD_DESCRIPTOR_UUID = "00002902-0000-1000-8000-00805f9b34fb"

GENERIC_ACCESS_SERVICE_UUID = "00001800-0000-1000-8000-00805f9b34fb"
DEVICE_NAME_CHAR_UUID = "00002a00-0000-1000-8000-00805f9b34fb"

WrongDeviceMode = Literal[
    False,
    True,
    "missing_service",
    "missing_dead",
    "missing_fef4",
    "missing_fef5",
]

_FORBIDDEN_PREFIXES = ("ota:", "pcut")
_FORBIDDEN_EXACT = frozenset({"toffall", "sch:reset"})

_LEVEL_TOKEN_RE = re.compile(r"^([ARGBW])(\d{1,3})$")
_TIMER_PAYLOAD_RE = re.compile(r"^(\d{4})_(\d{4})_(\d{1,2})_(\d{1,2})(?:_(\d{1,3})(?:_ON)?)?$")
_TIMER2_COLOR_RE = re.compile(r"^T2C:ON:(\d{1,3}):(\d{1,3}):(\d{1,3}):(\d{1,3})$")
_BOOST_TIME_RE = re.compile(r"^BoostTime(2?):(\d{4})_(\d{1,3})$")
_CLOCK_RE = re.compile(r"^\d{14}$")


def normalize_uuid(specifier: str | UUID) -> str:
    """Normalize a 16-bit hex alias (e.g. '0xdead', 'dead') or 128-bit UUID to lowercase."""
    raw = str(specifier).strip().lower()
    if raw.startswith("0x"):
        raw = raw[2:]
    if len(raw) == 4 and all(c in "0123456789abcdef" for c in raw):
        return f"0000{raw}-0000-1000-8000-00805f9b34fb"
    if len(raw) == 8 and all(c in "0123456789abcdef" for c in raw):
        return f"{raw}-0000-1000-8000-00805f9b34fb"
    return raw


def _validate_not_forbidden(char_uuid: str, payload: bytes) -> None:
    """Enforce hard safety rules: never write 0xfeed or send OTA/PCut/factory reset commands."""
    if char_uuid == OTA_CHAR_UUID:
        raise AssertionError("FORBIDDEN: Attempted write to OTA characteristic 0xfeed")
    text = payload.rstrip(b"\x00").decode("ascii", errors="replace").strip()
    lower = text.lower()
    if any(lower.startswith(prefix) for prefix in _FORBIDDEN_PREFIXES) or lower in _FORBIDDEN_EXACT:
        raise AssertionError(f"FORBIDDEN: Attempted to send forbidden command {text!r}")


@dataclass(frozen=True)
class FakeProfile:
    """Dialect and capability definition for a simulated Twinstar controller."""

    key: str
    default_name: str
    default_firmware: str
    protocol_version: int
    is_pro: bool
    has_rgbw: bool
    has_boost: bool
    boost_slots: int
    has_timer2: bool
    has_timer2_color: bool
    plant_start_days: int
    uppercase_power: bool
    clock_via_characteristic: bool
    combined_level_write: bool
    supports_livestatus: bool = True
    accept_null_terminator: bool = False
    default_unanswered_queries: frozenset[str] = field(default_factory=frozenset)


FAKE_PROFILES: dict[str, FakeProfile] = {
    "standard_v1": FakeProfile(
        key="standard_v1",
        default_name="Twinstar Light",
        default_firmware="VER:1.0.0_c2",
        protocol_version=1,
        is_pro=False,
        has_rgbw=False,
        has_boost=False,
        boost_slots=0,
        has_timer2=False,
        has_timer2_color=False,
        plant_start_days=25,
        uppercase_power=False,
        clock_via_characteristic=False,
        combined_level_write=False,
        supports_livestatus=False,
        accept_null_terminator=True,
        default_unanswered_queries=frozenset(
            {"colorvalues", "timer2state", "timer2color", "booststate", "boost2state", "livestatus"}
        ),
    ),
    "standard_v2": FakeProfile(
        key="standard_v2",
        default_name="Twinstar Standard v2",
        default_firmware="VER:2.0.0_c2",
        protocol_version=2,
        is_pro=False,
        has_rgbw=False,
        has_boost=False,
        boost_slots=0,
        has_timer2=True,
        has_timer2_color=True,
        plant_start_days=60,
        uppercase_power=False,
        clock_via_characteristic=True,
        combined_level_write=True,
        default_unanswered_queries=frozenset({"colorvalues", "booststate", "boost2state"}),
    ),
    "standard_v3": FakeProfile(
        key="standard_v3",
        default_name="Twinstar Standard v3",
        default_firmware="VER:3.0.0_c2",
        protocol_version=3,
        is_pro=False,
        has_rgbw=False,
        has_boost=False,
        boost_slots=0,
        has_timer2=True,
        has_timer2_color=True,
        plant_start_days=60,
        uppercase_power=True,
        clock_via_characteristic=True,
        combined_level_write=True,
        default_unanswered_queries=frozenset({"colorvalues", "booststate", "boost2state"}),
    ),
    "standard_v4": FakeProfile(
        key="standard_v4",
        default_name="Twinstar Standard v4",
        default_firmware="VER:4.0.0_c3",
        protocol_version=4,
        is_pro=False,
        has_rgbw=False,
        has_boost=False,
        boost_slots=0,
        has_timer2=True,
        has_timer2_color=True,
        plant_start_days=60,
        uppercase_power=True,
        clock_via_characteristic=True,
        combined_level_write=True,
        default_unanswered_queries=frozenset({"colorvalues", "booststate", "boost2state"}),
    ),
    "pro_v1": FakeProfile(
        key="pro_v1",
        default_name="Twinstar Light Pro",
        default_firmware="VER:1.0.0_c2",
        protocol_version=1,
        is_pro=True,
        has_rgbw=True,
        has_boost=True,
        boost_slots=1,
        has_timer2=False,
        has_timer2_color=False,
        plant_start_days=25,
        uppercase_power=False,
        clock_via_characteristic=False,
        combined_level_write=False,
        supports_livestatus=False,
        accept_null_terminator=True,
        default_unanswered_queries=frozenset(
            {"timer2state", "timer2color", "boost2state", "livestatus"}
        ),
    ),
    "pro_v2": FakeProfile(
        key="pro_v2",
        default_name="Twinstar Pro v2",
        default_firmware="VER:2.0.0_c2",
        protocol_version=2,
        is_pro=True,
        has_rgbw=True,
        has_boost=True,
        boost_slots=2,
        has_timer2=True,
        has_timer2_color=True,
        plant_start_days=60,
        uppercase_power=False,
        clock_via_characteristic=True,
        combined_level_write=True,
    ),
    "pro_v3": FakeProfile(
        key="pro_v3",
        default_name="Twinstar Pro v3",
        default_firmware="VER:3.0.0_c2",
        protocol_version=3,
        is_pro=True,
        has_rgbw=True,
        has_boost=True,
        boost_slots=2,
        has_timer2=True,
        has_timer2_color=True,
        plant_start_days=60,
        uppercase_power=True,
        clock_via_characteristic=True,
        combined_level_write=True,
        default_unanswered_queries=frozenset({"timer2color"}),
    ),
    "pro_v4": FakeProfile(
        key="pro_v4",
        default_name="Twinstar Pro v4",
        default_firmware="VER:4.0.0_c3",
        protocol_version=4,
        is_pro=True,
        has_rgbw=True,
        has_boost=True,
        boost_slots=2,
        has_timer2=True,
        has_timer2_color=True,
        plant_start_days=60,
        uppercase_power=True,
        clock_via_characteristic=True,
        combined_level_write=True,
    ),
    "pro_b_plus": FakeProfile(
        key="pro_b_plus",
        default_name="Twinstar Pro B+",
        default_firmware="VER:3.0.0_BLINE_c2",
        protocol_version=3,
        is_pro=True,
        has_rgbw=True,
        has_boost=False,
        boost_slots=0,
        has_timer2=True,
        has_timer2_color=True,
        plant_start_days=60,
        uppercase_power=True,
        clock_via_characteristic=True,
        combined_level_write=True,
        default_unanswered_queries=frozenset({"booststate", "boost2state"}),
    ),
}


@dataclass
class FakeGATTDescriptor:
    """Bleak-compatible fake GATT descriptor."""

    uuid: str
    handle: int
    characteristic_uuid: str
    characteristic_handle: int
    description: str = "Client Characteristic Configuration"


@dataclass
class FakeGATTCharacteristic:
    """Bleak-compatible fake GATT characteristic."""

    uuid: str
    handle: int
    properties: list[str]
    service_uuid: str
    service_handle: int
    description: str = ""
    descriptors: list[FakeGATTDescriptor] = field(default_factory=list)
    max_write_without_response_size: int = 509

    def get_descriptor(self, specifier: int | str | UUID) -> FakeGATTDescriptor | None:
        if isinstance(specifier, int):
            for desc in self.descriptors:
                if desc.handle == specifier:
                    return desc
            return None
        target = normalize_uuid(specifier)
        for desc in self.descriptors:
            if desc.uuid == target:
                return desc
        return None


@dataclass
class FakeGATTService:
    """Bleak-compatible fake GATT service."""

    uuid: str
    handle: int
    description: str = "Unknown"
    characteristics: list[FakeGATTCharacteristic] = field(default_factory=list)

    def get_characteristic(
        self, specifier: int | str | UUID
    ) -> FakeGATTCharacteristic | None:
        if isinstance(specifier, int):
            for char in self.characteristics:
                if char.handle == specifier:
                    return char
            return None
        target = normalize_uuid(specifier)
        for char in self.characteristics:
            if char.uuid == target:
                return char
        return None


class FakeGATTServiceCollection:
    """BleakGATTServiceCollection-compatible container for fake services."""

    def __init__(self, services: list[FakeGATTService]) -> None:
        self._services: dict[int, FakeGATTService] = {}
        self._characteristics: dict[int, FakeGATTCharacteristic] = {}
        self._descriptors: dict[int, FakeGATTDescriptor] = {}
        for service in services:
            self._services[service.handle] = service
            for char in service.characteristics:
                self._characteristics[char.handle] = char
                for desc in char.descriptors:
                    self._descriptors[desc.handle] = desc

    def __iter__(self) -> Iterator[FakeGATTService]:
        return iter(self._services.values())

    def __getitem__(
        self, item: int | str | UUID
    ) -> FakeGATTService | FakeGATTCharacteristic | FakeGATTDescriptor | None:
        return (
            self.get_service(item)
            or self.get_characteristic(item)
            or (self.get_descriptor(item) if isinstance(item, int) else None)
        )

    @property
    def services(self) -> dict[int, FakeGATTService]:
        return self._services

    @property
    def characteristics(self) -> dict[int, FakeGATTCharacteristic]:
        return self._characteristics

    @property
    def descriptors(self) -> dict[int, FakeGATTDescriptor]:
        return self._descriptors

    def get_service(self, specifier: int | str | UUID) -> FakeGATTService | None:
        if isinstance(specifier, int):
            return self._services.get(specifier)
        target = normalize_uuid(specifier)
        for service in self._services.values():
            if service.uuid == target:
                return service
        return None

    def get_characteristic(
        self, specifier: int | str | UUID | FakeGATTCharacteristic
    ) -> FakeGATTCharacteristic | None:
        if isinstance(specifier, FakeGATTCharacteristic):
            return self._characteristics.get(specifier.handle)
        if isinstance(specifier, int):
            return self._characteristics.get(specifier)
        target = normalize_uuid(specifier)
        for char in self._characteristics.values():
            if char.uuid == target:
                return char
        return None

    def get_descriptor(self, handle: int) -> FakeGATTDescriptor | None:
        return self._descriptors.get(handle)


@dataclass
class FakeTimerState:
    """Mutable timer slot state inside the fake controller."""

    enabled: bool = False
    on_hhmm: str = "0800"
    off_hhmm: str = "1600"
    sunrise: int = 10
    sunset: int = 10
    brightness: int = 100


@dataclass
class FakeTimer2ColorState:
    """Mutable Timer 2 RGBW color state."""

    enabled: bool = False
    r: int = 100
    g: int = 100
    b: int = 100
    w: int = 100


@dataclass
class FakeBoostSlotState:
    """Mutable scheduled boost slot state."""

    enabled: bool = False
    start_hhmm: str = "1200"
    duration_minutes: int = 30


@dataclass(frozen=True)
class GattWriteRecord:
    """Audit record of a single GATT characteristic write."""

    char_uuid: str
    data: bytes
    response: bool | None
    decoded: str


def _build_services(wrong_device: WrongDeviceMode) -> FakeGATTServiceCollection:
    """Construct the GATT service tree for normal or negative wrong_device testing."""
    if wrong_device is True or wrong_device == "missing_service":
        generic_service = FakeGATTService(
            uuid=GENERIC_ACCESS_SERVICE_UUID,
            handle=1,
            description="Generic Access Profile",
            characteristics=[
                FakeGATTCharacteristic(
                    uuid=DEVICE_NAME_CHAR_UUID,
                    handle=2,
                    properties=["read"],
                    service_uuid=GENERIC_ACCESS_SERVICE_UUID,
                    service_handle=1,
                    description="Device Name",
                )
            ],
        )
        return FakeGATTServiceCollection([generic_service])

    chars: list[FakeGATTCharacteristic] = []
    if wrong_device != "missing_dead":
        chars.append(
            FakeGATTCharacteristic(
                uuid=WRITE_CHAR_UUID,
                handle=10,
                properties=["write"],
                service_uuid=SERVICE_UUID,
                service_handle=9,
                description="Twinstar Command Write",
            )
        )
    if wrong_device != "missing_fef4":
        chars.append(
            FakeGATTCharacteristic(
                uuid=READ_CHAR_UUID,
                handle=12,
                properties=["read"],
                service_uuid=SERVICE_UUID,
                service_handle=9,
                description="Twinstar Reply Read",
            )
        )
    if wrong_device != "missing_fef5":
        chars.append(
            FakeGATTCharacteristic(
                uuid=CLOCK_CHAR_UUID,
                handle=14,
                properties=["read", "write", "notify"],
                service_uuid=SERVICE_UUID,
                service_handle=9,
                description="Twinstar Clock",
                descriptors=[
                    FakeGATTDescriptor(
                        uuid=CCCD_DESCRIPTOR_UUID,
                        handle=15,
                        characteristic_uuid=CLOCK_CHAR_UUID,
                        characteristic_handle=14,
                    )
                ],
            )
        )
    chars.append(
        FakeGATTCharacteristic(
            uuid=OTA_CHAR_UUID,
            handle=16,
            properties=["write"],
            service_uuid=SERVICE_UUID,
            service_handle=9,
            description="Twinstar OTA Data (DO NOT TOUCH)",
        )
    )

    twinstar_service = FakeGATTService(
        uuid=SERVICE_UUID,
        handle=9,
        description="Twinstar LightControl Service",
        characteristics=chars,
    )
    return FakeGATTServiceCollection([twinstar_service])


class FakeTwinstarDevice:
    """Bleak-compatible fake Twinstar LightControl GATT peripheral state machine."""

    def __init__(
        self,
        profile: str = "pro_v3",
        *,
        address: str = "AA:BB:CC:DD:EE:01",
        name: str | None = None,
        firmware_version: str | None = None,
        mtu_size: int = 512,
        initial_reply: bytes = b"T2:NONE",
        clock: datetime | None = None,
        wrong_device: WrongDeviceMode = False,
        occupied_by_other_client: bool = False,
        unanswered_queries: set[str] | None = None,
        answer_timer2color_when_set: bool = False,
        stale_reads_before_update: int = 0,
        brightlevel_prefix: bool = False,
        strict_dialect: bool = True,
        timer1_clears_timer2: bool = True,
        toff_clears_timer2: bool = False,
        set_command_ack_reply: bytes | None = None,
        power_off_lag_reads: int = 0,
    ) -> None:
        profile_key = str(profile).strip().lower()
        if profile_key not in FAKE_PROFILES:
            valid = ", ".join(sorted(FAKE_PROFILES))
            raise ValueError(f"Unknown Twinstar profile {profile!r}. Valid profiles: {valid}")

        self.profile: FakeProfile = FAKE_PROFILES[profile_key]
        self.address: str = address
        self.name: str = name if name is not None else self.profile.default_name
        self.firmware_version: str = (
            firmware_version if firmware_version is not None else self.profile.default_firmware
        )
        self.mtu_size: int = mtu_size
        self.wrong_device: WrongDeviceMode = wrong_device
        self.occupied_by_other_client: bool = occupied_by_other_client
        self.answer_timer2color_when_set: bool = answer_timer2color_when_set
        self.stale_reads_before_update: int = stale_reads_before_update
        self.stale_reads_per_query: dict[str, int] = {}
        self.brightlevel_prefix: bool = brightlevel_prefix
        self.strict_dialect: bool = strict_dialect
        self.timer1_clears_timer2: bool = timer1_clears_timer2
        self.toff_clears_timer2: bool = toff_clears_timer2
        self.set_command_ack_reply: bytes | None = set_command_ack_reply
        # Hardware keeps reporting ON while it fades out after `OFF`. This many
        # `powerstatus` / `livestatus` reads after an OFF still report ON.
        self.power_off_lag_reads: int = power_off_lag_reads
        self._power_off_lag_remaining: int = 0
        self.unanswered_queries: set[str] = (
            set(self.profile.default_unanswered_queries)
            if unanswered_queries is None
            else set(unanswered_queries)
        )
        self.reply_overrides: dict[str, bytes | None] = {}
        self.clock_reply_override: bytes | None = None
        self.connect_error: Exception | None = None
        self.read_error: Exception | None = None
        self.write_error: Exception | None = None

        # Core device state (matches Pro v3 factory hardware results byte for byte)
        self.username: str | None = None
        self.power: bool = False
        self.brightness: int = 100
        self.red: int = 100
        self.green: int = 100
        self.blue: int = 100
        self.white: int = 100
        self.timer1: FakeTimerState = FakeTimerState()
        self.timer2: FakeTimerState = FakeTimerState()
        self.timer2_color: FakeTimer2ColorState = FakeTimer2ColorState()
        self.boost1: FakeBoostSlotState = FakeBoostSlotState()
        self.boost2: FakeBoostSlotState = FakeBoostSlotState()
        self.schedule_enabled: bool = False
        self.schedule_day: str = "NONE"
        self.schedule_list: str = "NONE"
        self.live_prev: str = "OFF:0"
        self.live_ramp: str = "IDLE:0:0"
        self.lighting_remaining_minutes: int = 0
        self.boost_remaining_minutes: int = 0
        self.live_wavg: int = 100
        self.live_mavg: int = 100
        self.live_muse: int = 2
        self.live_days: int = 1
        self.clock: datetime = clock if clock is not None else datetime(2026, 12, 22, 12, 0, 0)

        # GATT and connection bookkeeping
        self._services: FakeGATTServiceCollection = _build_services(wrong_device)
        self._is_connected: bool = False
        self._reply_buffer: bytearray = bytearray(initial_reply)
        self._pending_reply: bytes | None = None
        self._pending_stale_reads: int = 0
        self._disconnected_callbacks: list[Callable[[FakeTwinstarDevice], None]] = []

        self.connection_count: int = 0
        self.disconnection_count: int = 0
        self.command_log: list[GattWriteRecord] = []

    @property
    def is_connected(self) -> bool:
        return self._is_connected

    @property
    def is_advertising(self) -> bool:
        """Single-connection constraint: stops advertising while any client is connected."""
        return not self._is_connected and not self.occupied_by_other_client

    @property
    def services(self) -> FakeGATTServiceCollection:
        return self._services

    @property
    def written_commands(self) -> list[str]:
        """Decoded commands written to 0xdead in chronological order."""
        return [rec.decoded for rec in self.command_log if rec.char_uuid == WRITE_CHAR_UUID]

    def seed_reply_buffer(self, data: bytes) -> None:
        """Set the raw bytes currently held in 0xfef4."""
        self._reply_buffer = bytearray(data)
        self._pending_reply = None
        self._pending_stale_reads = 0

    def reset_logs(self) -> None:
        """Clear command_log without altering device state."""
        self.command_log.clear()

    def make_ble_device(self) -> BLEDevice:
        """Build a Bleak BLEDevice representation of this fake peripheral."""
        return BLEDevice(address=self.address, name=self.name, details={"fake": True})

    def make_advertisement_data(self, *, rssi: int = -60) -> AdvertisementData:
        """Build an AdvertisementData payload matching hardware (no service UUIDs or mfr data)."""
        return AdvertisementData(
            local_name=self.name,
            manufacturer_data={},
            service_data={},
            service_uuids=[],
            tx_power=None,
            rssi=rssi,
            platform_data=(),
        )

    def device_provider(self) -> BLEDevice | None:
        """Return BLEDevice when advertising, or None when busy/not advertising."""
        if not self.is_advertising:
            return None
        return self.make_ble_device()

    def register_disconnected_callback(
        self, callback: Callable[[FakeTwinstarDevice], None] | None
    ) -> None:
        if callback is not None and callback not in self._disconnected_callbacks:
            self._disconnected_callbacks.append(callback)

    async def __aenter__(self) -> FakeTwinstarDevice:
        await self.connect()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: Any,
    ) -> None:
        await self.disconnect()

    async def connect(self, **kwargs: Any) -> None:
        """Connect to the fake BLE device, enforcing single-connection semantics."""
        if self.connect_error is not None:
            raise self.connect_error
        if self.occupied_by_other_client:
            raise BleakError(
                f"Device {self.address} is busy and not advertising (occupied by another client)"
            )
        if self._is_connected:
            raise BleakError(f"Device {self.address} is already connected")
        self._is_connected = True
        self.connection_count += 1

    async def disconnect(self) -> None:
        """Disconnect from the fake BLE device while retaining 0xfef4 buffer contents."""
        was_connected = self._is_connected
        self._is_connected = False
        if was_connected:
            self.disconnection_count += 1
            callbacks = list(self._disconnected_callbacks)
            self._disconnected_callbacks.clear()
            for cb in callbacks:
                cb(self)

    def _resolve_char(
        self, char_specifier: FakeGATTCharacteristic | int | str | UUID
    ) -> FakeGATTCharacteristic:
        char = self._services.get_characteristic(char_specifier)
        if char is None:
            raise BleakError(f"Characteristic {char_specifier!r} not found")
        return char

    async def read_gatt_descriptor(self, handle: int, **kwargs: Any) -> bytearray:
        """Read a GATT descriptor value (used by dump tools)."""
        if not self._is_connected:
            raise BleakError("Not connected")
        desc = self._services.get_descriptor(handle)
        if desc is None:
            raise BleakError(f"Descriptor handle {handle} not found")
        return bytearray(b"\x00\x00")

    async def read_gatt_char(
        self,
        char_specifier: FakeGATTCharacteristic | int | str | UUID,
        *,
        use_cached: bool = False,
        **kwargs: Any,
    ) -> bytearray:
        """Read a GATT characteristic (0xfef4 reply buffer, 0xfef5 clock, or device name)."""
        if not self._is_connected:
            raise BleakError("Not connected")
        if self.read_error is not None:
            raise self.read_error

        char = self._resolve_char(char_specifier)
        if "read" not in char.properties:
            raise BleakError(f"Characteristic {char.uuid} is not readable")

        if char.uuid == READ_CHAR_UUID:
            if self._pending_reply is not None:
                if self._pending_stale_reads > 0:
                    self._pending_stale_reads -= 1
                    return bytearray(self._reply_buffer)
                self._reply_buffer = bytearray(self._pending_reply)
                self._pending_reply = None
            return bytearray(self._reply_buffer)

        if char.uuid == CLOCK_CHAR_UUID:
            if self.clock_reply_override is not None:
                return bytearray(self.clock_reply_override)
            return bytearray(self.clock.strftime("%Y%m%d%H%M%S").encode("ascii"))

        if char.uuid == DEVICE_NAME_CHAR_UUID:
            return bytearray(self.name.encode("utf-8"))

        raise BleakError(f"Unsupported read on characteristic {char.uuid}")

    async def write_gatt_char(
        self,
        char_specifier: FakeGATTCharacteristic | int | str | UUID,
        data: bytes | bytearray | memoryview,
        response: bool | None = None,
    ) -> None:
        """Write a GATT characteristic (0xdead command or 0xfef5 clock)."""
        payload = bytes(data)

        # Hard safety check runs BEFORE connection/GATT checks so forbidden ops always fail loudly.
        spec_uuid = (
            char_specifier.uuid
            if isinstance(char_specifier, FakeGATTCharacteristic)
            else normalize_uuid(char_specifier)
            if isinstance(char_specifier, (str, UUID))
            else ""
        )
        if isinstance(char_specifier, int):
            existing = self._services.get_characteristic(char_specifier)
            spec_uuid = existing.uuid if existing is not None else ""
        _validate_not_forbidden(spec_uuid, payload)

        if not self._is_connected:
            raise BleakError("Not connected")
        if self.write_error is not None:
            raise self.write_error

        char = self._resolve_char(char_specifier)
        _validate_not_forbidden(char.uuid, payload)
        if "write" not in char.properties:
            raise BleakError(f"Characteristic {char.uuid} is not writable")

        decoded = payload.rstrip(b"\x00").decode("ascii", errors="replace")
        self.command_log.append(
            GattWriteRecord(
                char_uuid=char.uuid,
                data=payload,
                response=response,
                decoded=decoded,
            )
        )

        if char.uuid == CLOCK_CHAR_UUID:
            self._handle_clock_write(decoded)
            return

        if char.uuid == WRITE_CHAR_UUID:
            self._handle_command_write(payload)
            return

        raise BleakError(f"Unsupported write on characteristic {char.uuid}")

    def _queue_reply(self, query: str, reply: bytes | None) -> None:
        """Update 0xfef4 immediately or after configured stale reads. None leaves 0xfef4 intact."""
        if reply is None:
            # Unanswered query: 0xfef4 retains whatever was there previously.
            self._pending_reply = None
            self._pending_stale_reads = 0
            return

        stale_count = self.stale_reads_per_query.get(query, self.stale_reads_before_update)
        if stale_count > 0:
            self._pending_reply = reply
            self._pending_stale_reads = stale_count
        else:
            self._reply_buffer = bytearray(reply)
            self._pending_reply = None
            self._pending_stale_reads = 0

    def _handle_clock_write(self, text: str) -> None:
        if not _CLOCK_RE.match(text):
            raise BleakError(f"Invalid clock payload {text!r}, expected yyyyMMddHHmmss")
        self.clock = datetime.strptime(text, "%Y%m%d%H%M%S")

    def _handle_command_write(self, payload: bytes) -> None:
        has_null = payload.endswith(b"\x00")
        if has_null and self.strict_dialect and not self.profile.accept_null_terminator:
            # Non-v1 dialects send bare ASCII without trailing null; still strip if lenient.
            return
        cmd = payload[:-1].decode("ascii") if has_null else payload.decode("ascii")

        # 1. Explicit test override takes precedence for queries.
        if cmd in self.reply_overrides:
            self._queue_reply(cmd, self.reply_overrides[cmd])
            return

        # 2. Read-only queries.
        if self._try_handle_query(cmd):
            return

        # 3. Set commands.
        self._handle_set_command(cmd)
        if self.set_command_ack_reply is not None:
            self._queue_reply(cmd, self.set_command_ack_reply)

    def _try_handle_query(self, cmd: str) -> bool:
        """Handle read-only queries. Returns True if cmd is a recognized query."""
        known_queries = {
            "version",
            "username",
            "powerstatus",
            "brightlevel",
            "colorvalues",
            "timerstate",
            "timer2state",
            "timer2color",
            "booststate",
            "boost2state",
            "schedulestate",
            "scheduleday",
            "schedulelist",
            "livestatus",
        }
        if cmd not in known_queries:
            return False

        if cmd == "timer2color":
            if (
                "timer2color" in self.unanswered_queries
                and not (self.answer_timer2color_when_set and self.timer2.enabled)
            ):
                self._queue_reply(cmd, None)
                return True
            if not self.profile.has_timer2_color:
                self._queue_reply(cmd, None)
                return True
            if self.timer2_color.enabled:
                c = self.timer2_color
                reply = f"T2C:ON:{c.r:03d}:{c.g:03d}:{c.b:03d}:{c.w:03d}".encode("ascii")
            else:
                reply = b"T2C:OFF"
            self._queue_reply(cmd, reply)
            return True

        if cmd in self.unanswered_queries:
            self._queue_reply(cmd, None)
            return True

        if cmd == "version":
            self._queue_reply(cmd, self.firmware_version.encode("ascii"))
        elif cmd == "username":
            text = "USER:NONE" if self.username is None else f"USER:{self.username}"
            self._queue_reply(cmd, text.encode("ascii"))
        elif cmd == "powerstatus":
            self._queue_reply(cmd, b"ON" if self._reported_power() else b"OFF")
        elif cmd == "brightlevel":
            text = (
                f"brightlevel:{self.brightness}"
                if self.brightlevel_prefix
                else str(self.brightness)
            )
            self._queue_reply(cmd, text.encode("ascii"))
        elif cmd == "colorvalues":
            if not self.profile.has_rgbw:
                self._queue_reply(cmd, None)
            else:
                text = f"CL:{self.red},{self.green},{self.blue},{self.white}"
                self._queue_reply(cmd, text.encode("ascii"))
        elif cmd == "timerstate":
            self._queue_reply(cmd, self._format_timer_reply(slot=1))
        elif cmd == "timer2state":
            if not self.profile.has_timer2:
                self._queue_reply(cmd, None)
            else:
                self._queue_reply(cmd, self._format_timer_reply(slot=2))
        elif cmd == "booststate":
            if not self.profile.has_boost:
                self._queue_reply(cmd, None)
            else:
                self._queue_reply(cmd, self._format_boost_reply(slot=1))
        elif cmd == "boost2state":
            if self.profile.boost_slots < 2:
                self._queue_reply(cmd, None)
            else:
                self._queue_reply(cmd, self._format_boost_reply(slot=2))
        elif cmd == "schedulestate":
            self._queue_reply(cmd, b"SCH:ON" if self.schedule_enabled else b"SCH:OFF")
        elif cmd == "scheduleday":
            self._queue_reply(cmd, f"SCHDAY:{self.schedule_day}".encode("ascii"))
        elif cmd == "schedulelist":
            self._queue_reply(cmd, f"SCHLIST:{self.schedule_list}".encode("ascii"))
        elif cmd == "livestatus":
            if not self.profile.supports_livestatus:
                self._queue_reply(cmd, None)
            else:
                pwr = "ON" if self._reported_power() else "OFF"
                text = (
                    f"LIVE:PWR={pwr},BRI={self.brightness},PREV={self.live_prev},"
                    f"RAMP={self.live_ramp},LREM={self.lighting_remaining_minutes},"
                    f"BREM={self.boost_remaining_minutes},WAVG={self.live_wavg},"
                    f"MAVG={self.live_mavg},MUSE={self.live_muse},DAYS={self.live_days}"
                )
                self._queue_reply(cmd, text.encode("ascii"))
        return True

    def _reported_power(self) -> bool:
        """Power as the controller reports it, including the fade-out lag after OFF."""
        if not self.power and self._power_off_lag_remaining > 0:
            self._power_off_lag_remaining -= 1
            return True
        return self.power

    def _format_timer_reply(self, *, slot: int) -> bytes:
        timer = self.timer1 if slot == 1 else self.timer2
        if self.profile.protocol_version == 1:
            if not timer.enabled:
                return b"TOff"
            return (
                f"TOn:{timer.on_hhmm}_{timer.off_hhmm}_{timer.sunrise}_{timer.sunset}".encode(
                    "ascii"
                )
            )
        prefix = "T1" if slot == 1 else "T2"
        if not timer.enabled:
            return f"{prefix}:NONE".encode("ascii")
        return (
            f"{prefix}:{timer.on_hhmm}_{timer.off_hhmm}_"
            # Hardware answers a trailing `OFF` for an armed timer (Pro v3, 3.0.0_c2).
            f"{timer.sunrise}_{timer.sunset}_{timer.brightness}_OFF"
        ).encode("ascii")

    def _format_boost_reply(self, *, slot: int) -> bytes:
        boost = self.boost1 if slot == 1 else self.boost2
        if self.profile.protocol_version == 1:
            if not boost.enabled:
                return b"BoostOff"
            return f"BoostOn:{boost.start_hhmm}_{boost.duration_minutes}".encode("ascii")
        prefix = "B1" if slot == 1 else "B2"
        if not boost.enabled:
            return f"{prefix}:NONE".encode("ascii")
        return f"{prefix}:{boost.start_hhmm}_{boost.duration_minutes}_YES".encode("ascii")

    def _handle_set_command(self, cmd: str) -> None:
        # Power commands (dialect-sensitive case when strict_dialect=True)
        if cmd in ("ON", "OFF", "on", "off"):
            expected_upper = self.profile.uppercase_power
            is_upper = cmd.isupper()
            if self.strict_dialect and is_upper != expected_upper:
                return
            turning_on = cmd.upper() == "ON"
            if self.power and not turning_on:
                self._power_off_lag_remaining = self.power_off_lag_reads
            elif turning_on:
                self._power_off_lag_remaining = 0
            self.power = turning_on
            return

        # Clock write via 0xdead on v1 (14-digit yyyyMMddHHmmss)
        if _CLOCK_RE.match(cmd):
            if not self.profile.clock_via_characteristic or not self.strict_dialect:
                self._handle_clock_write(cmd)
            return

        # Device rename: USER:<name>
        if cmd.startswith("USER:"):
            name_val = cmd[5:]
            self.username = None if name_val in ("", "NONE") else name_val[:15]
            return

        # Single or underscore-combined level writes: A.. / R.. / G.. / B.. / W..
        if self._try_handle_levels(cmd):
            return

        # Timer 1
        if cmd == "TOff":
            self.timer1.enabled = False
            if self.profile.has_timer2 and self.toff_clears_timer2:
                self.timer2.enabled = False
                self.timer2_color.enabled = False
            return
        if cmd.startswith("TOn:"):
            parsed = self._parse_timer_payload(cmd[4:])
            if parsed is not None:
                on_hhmm, off_hhmm, sunrise, sunset, bri = parsed
                self.timer1 = FakeTimerState(
                    enabled=True,
                    on_hhmm=on_hhmm,
                    off_hhmm=off_hhmm,
                    sunrise=sunrise,
                    sunset=sunset,
                    brightness=bri if bri is not None else self.brightness,
                )
                # Spec section 7 quirk: writing Timer 1 wipes Timer 2 and Timer 2 color.
                if self.profile.has_timer2 and self.timer1_clears_timer2:
                    self.timer2.enabled = False
                    self.timer2_color.enabled = False
            return

        # Timer 2
        if cmd == "TOff2":
            if self.profile.has_timer2:
                self.timer2.enabled = False
            return
        if cmd.startswith("TOn2:"):
            if self.profile.has_timer2:
                parsed = self._parse_timer_payload(cmd[5:])
                if parsed is not None:
                    on_hhmm, off_hhmm, sunrise, sunset, bri = parsed
                    self.timer2 = FakeTimerState(
                        enabled=True,
                        on_hhmm=on_hhmm,
                        off_hhmm=off_hhmm,
                        sunrise=sunrise,
                        sunset=sunset,
                        brightness=bri if bri is not None else self.brightness,
                    )
            return

        # Timer 2 color
        if cmd == "T2C:OFF":
            if self.profile.has_timer2_color:
                self.timer2_color.enabled = False
            return
        color_match = _TIMER2_COLOR_RE.match(cmd)
        if color_match is not None:
            if self.profile.has_timer2_color:
                r, g, b, w = (int(color_match.group(i)) for i in range(1, 5))
                if all(0 <= v <= 100 for v in (r, g, b, w)):
                    self.timer2_color = FakeTimer2ColorState(enabled=True, r=r, g=g, b=b, w=w)
            return

        # `BoostOn` / `BoostOff`: the official app never sends these. Pro v3
        # hardware accepts them, blinks once, and changes nothing in any status
        # reply, so the fake accepts them as no-ops.
        if cmd in ("BoostOn", "BoostOff"):
            return

        # Scheduled boost disable (v2+)
        if cmd == "BoostOff1":
            if self.profile.has_boost and self.profile.protocol_version >= 2:
                self.boost1.enabled = False
            return
        if cmd == "BoostOff2":
            if self.profile.boost_slots >= 2:
                self.boost2.enabled = False
            return

        # Scheduled boost set (BoostTime:HHMM_<min> or BoostTime2:HHMM_<min>)
        boost_match = _BOOST_TIME_RE.match(cmd)
        if boost_match is not None and self.profile.has_boost:
            slot_suffix, start_hhmm, minutes_str = boost_match.groups()
            minutes = int(minutes_str)
            if slot_suffix == "":
                # v1 disables boost via BoostTime:0000_001
                if self.profile.protocol_version == 1 and start_hhmm == "0000" and minutes == 1:
                    self.boost1.enabled = False
                else:
                    self.boost1 = FakeBoostSlotState(
                        enabled=True,
                        start_hhmm=start_hhmm,
                        duration_minutes=minutes,
                    )
            elif slot_suffix == "2" and self.profile.boost_slots >= 2:
                self.boost2 = FakeBoostSlotState(
                    enabled=True,
                    start_hhmm=start_hhmm,
                    duration_minutes=minutes,
                )
            return

    def _try_handle_levels(self, cmd: str) -> bool:
        parts = cmd.split("_")
        updates: list[tuple[str, int]] = []
        for token in parts:
            match = _LEVEL_TOKEN_RE.match(token)
            if match is None:
                return False
            ch, val_str = match.groups()
            val = int(val_str)
            if not (0 <= val <= 100):
                return False
            updates.append((ch, val))

        if len(parts) > 1 and self.strict_dialect and not self.profile.combined_level_write:
            # v1 does not support underscore-combined level writes in strict mode.
            return True

        for ch, val in updates:
            if ch == "A":
                self.brightness = val
            elif self.profile.has_rgbw:
                if ch == "R":
                    self.red = val
                elif ch == "G":
                    self.green = val
                elif ch == "B":
                    self.blue = val
                elif ch == "W":
                    self.white = val
        return True

    @staticmethod
    def _parse_timer_payload(payload: str) -> tuple[str, str, int, int, int | None] | None:
        match = _TIMER_PAYLOAD_RE.match(payload)
        if match is None:
            return None
        on_hhmm, off_hhmm, sunrise_s, sunset_s, bri_s = match.groups()
        sunrise = int(sunrise_s)
        sunset = int(sunset_s)
        bri = int(bri_s) if bri_s is not None else None
        if not (0 <= sunrise <= 60 and 0 <= sunset <= 60):
            return None
        return on_hhmm, off_hhmm, sunrise, sunset, bri


def make_connector(
    fake_device: FakeTwinstarDevice,
) -> Callable[..., Awaitable[FakeTwinstarDevice]]:
    """Build an async connect_fn compatible with TwinstarClient and bleak-retry-connector.

    Accepts any positional/keyword arguments used by either `establish_connection`
    or custom client connectors, connects `fake_device`, hooks `disconnected_callback`
    if provided, and returns `fake_device`.
    """

    async def _connect(*args: Any, **kwargs: Any) -> FakeTwinstarDevice:
        disconnected_callback = kwargs.get("disconnected_callback")
        if disconnected_callback is None and len(args) >= 4 and callable(args[3]):
            disconnected_callback = args[3]
        await fake_device.connect()
        if callable(disconnected_callback):
            fake_device.register_disconnected_callback(disconnected_callback)
        return fake_device

    return _connect
