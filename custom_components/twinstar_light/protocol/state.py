"""Typed state models and Home Assistant value-mapping helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time


def _validate_int_range(name: str, value: int, minimum: int, maximum: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int, got {type(value).__name__}")
    if not (minimum <= value <= maximum):
        raise ValueError(f"{name} must be between {minimum} and {maximum}, got {value}")


@dataclass(frozen=True, slots=True)
class FirmwareVersion:
    """Parsed firmware version reported by the `version` query."""

    raw: str
    version: str
    major: int
    minor: int
    patch: int
    chip: str | None = None
    is_bline: bool = False

    @property
    def display_version(self) -> str:
        """Return a clean human-readable firmware string without the `VER:` prefix."""
        if self.raw.upper().startswith("VER:"):
            return self.raw[4:]
        return self.raw


@dataclass(frozen=True, slots=True)
class ColorChannels:
    """Four-channel RGBW percentages (0..100) for Pro controllers."""

    red: int
    green: int
    blue: int
    white: int

    def __post_init__(self) -> None:
        _validate_int_range("red", self.red, 0, 100)
        _validate_int_range("green", self.green, 0, 100)
        _validate_int_range("blue", self.blue, 0, 100)
        _validate_int_range("white", self.white, 0, 100)

    def as_tuple(self) -> tuple[int, int, int, int]:
        """Return channels as a `(red, green, blue, white)` tuple."""
        return (self.red, self.green, self.blue, self.white)


@dataclass(frozen=True, slots=True)
class TimerSchedule:
    """Parsed Timer 1 or Timer 2 schedule."""

    enabled: bool
    on_time: time | None = None
    off_time: time | None = None
    sunrise_minutes: int = 0
    sunset_minutes: int = 0
    brightness: int | None = None

    def __post_init__(self) -> None:
        _validate_int_range("sunrise_minutes", self.sunrise_minutes, 0, 60)
        _validate_int_range("sunset_minutes", self.sunset_minutes, 0, 60)
        if self.brightness is not None:
            _validate_int_range("brightness", self.brightness, 0, 100)
        if self.enabled and (self.on_time is None or self.off_time is None):
            raise ValueError("Enabled timer must define both on_time and off_time")


@dataclass(frozen=True, slots=True)
class Timer2Color:
    """Parsed Timer 2 custom color mix."""

    enabled: bool
    channels: ColorChannels | None = None

    def __post_init__(self) -> None:
        if self.enabled and self.channels is None:
            raise ValueError("Enabled Timer2Color must include channels")


@dataclass(frozen=True, slots=True)
class BoostSchedule:
    """Parsed scheduled Boost slot (slot 1 or slot 2)."""

    enabled: bool
    start_time: time | None = None
    duration_minutes: int = 0
    active: bool | None = None

    def __post_init__(self) -> None:
        _validate_int_range("duration_minutes", self.duration_minutes, 0, 1440)
        if self.enabled and self.start_time is None:
            raise ValueError("Enabled boost schedule must define start_time")


@dataclass(frozen=True, slots=True)
class LiveStatus:
    """Parsed `livestatus` snapshot, preserving unknown key/value pairs."""

    raw: str
    fields: dict[str, str] = field(default_factory=dict)
    power: bool | None = None
    brightness: int | None = None
    lighting_remaining_minutes: int | None = None
    boost_remaining_minutes: int | None = None


@dataclass(frozen=True, slots=True)
class ScheduleDay:
    """Parsed Plant Start `scheduleday` reply."""

    enabled: bool
    day: int | None = None
    total_days: int | None = None


@dataclass(frozen=True, slots=True)
class ScheduleList:
    """Parsed Plant Start `schedulelist` reply."""

    enabled: bool
    count: int = 0
    page: int | None = None
    values: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class LightState:
    """Typed readback snapshot of a Twinstar LightControl controller."""

    power: bool | None = None
    brightness: int | None = None
    channels: ColorChannels | None = None
    timer1: TimerSchedule | None = None
    timer2: TimerSchedule | None = None
    timer2_color: Timer2Color | None = None
    boost1: BoostSchedule | None = None
    boost2: BoostSchedule | None = None
    boost_manual_active: bool | None = None
    schedule_enabled: bool | None = None
    schedule_day: ScheduleDay | None = None
    schedule_list: ScheduleList | None = None
    live_status: LiveStatus | None = None
    firmware: FirmwareVersion | None = None
    username: str | None = None
    clock: datetime | None = None


def ha_brightness_to_device(brightness_255: int) -> int:
    """Map Home Assistant brightness (1..255) to controller level (1..100).

    Turning the light off must use the power command, never `A0`.
    """
    _validate_int_range("brightness_255", brightness_255, 1, 255)
    return max(1, min(100, round(brightness_255 * 100 / 255)))


def device_brightness_to_ha(level: int) -> int:
    """Map controller brightness level (0..100) to Home Assistant brightness (0..255)."""
    _validate_int_range("level", level, 0, 100)
    return round(level * 255 / 100)


def ha_rgbw_to_channels(rgbw: tuple[int, int, int, int]) -> ColorChannels:
    """Map Home Assistant RGBW (0..255 per channel) to controller RGBW (0..100).

    Single-place mapping so hardware assumptions can be updated in one spot.
    """
    if len(rgbw) != 4:
        raise ValueError(f"Expected 4 RGBW values, got {len(rgbw)}")
    scaled = []
    for name, value in zip(("red", "green", "blue", "white"), rgbw, strict=True):
        _validate_int_range(name, value, 0, 255)
        scaled.append(round(value * 100 / 255))
    return ColorChannels(
        red=scaled[0],
        green=scaled[1],
        blue=scaled[2],
        white=scaled[3],
    )


def channels_to_ha_rgbw(channels: ColorChannels) -> tuple[int, int, int, int]:
    """Map controller RGBW percentages (0..100) to Home Assistant RGBW (0..255).

    Single-place mapping so hardware assumptions can be updated in one spot.
    """
    return (
        round(channels.red * 255 / 100),
        round(channels.green * 255 / 100),
        round(channels.blue * 255 / 100),
        round(channels.white * 255 / 100),
    )
