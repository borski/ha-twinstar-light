"""Pure, dialect-aware ASCII command builders and safety validation."""

from __future__ import annotations

from datetime import datetime, time

from .errors import ForbiddenCommandError, UnsupportedCommandError
from .models import CLOCK_CHAR_UUID, WRITE_CHAR_UUID, ModelCapabilities
from .state import ColorChannels

QUERY_VERSION = "version"
QUERY_USERNAME = "username"
QUERY_POWER = "powerstatus"
QUERY_BRIGHTNESS = "brightlevel"
QUERY_COLOR = "colorvalues"
QUERY_TIMER1 = "timerstate"
QUERY_TIMER2 = "timer2state"
QUERY_TIMER2_COLOR = "timer2color"
QUERY_BOOST1 = "booststate"
QUERY_BOOST2 = "boost2state"
QUERY_SCHEDULE_STATE = "schedulestate"
QUERY_SCHEDULE_DAY = "scheduleday"
QUERY_SCHEDULE_LIST = "schedulelist"
QUERY_LIVE_STATUS = "livestatus"

ALL_READ_ONLY_QUERIES: tuple[str, ...] = (
    QUERY_VERSION,
    QUERY_USERNAME,
    QUERY_POWER,
    QUERY_BRIGHTNESS,
    QUERY_COLOR,
    QUERY_TIMER1,
    QUERY_TIMER2,
    QUERY_TIMER2_COLOR,
    QUERY_BOOST1,
    QUERY_BOOST2,
    QUERY_SCHEDULE_STATE,
    QUERY_SCHEDULE_DAY,
    QUERY_SCHEDULE_LIST,
    QUERY_LIVE_STATUS,
)

_FORBIDDEN_PREFIXES: tuple[str, ...] = ("ota:", "pcut")
_FORBIDDEN_EXACT: frozenset[str] = frozenset({"toffall", "sch:reset"})
_VALID_CHANNELS: frozenset[str] = frozenset({"R", "G", "B", "W"})


def _validate_int_range(name: str, value: int, minimum: int, maximum: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int, got {type(value).__name__}")
    if not (minimum <= value <= maximum):
        raise ValueError(f"{name} must be between {minimum} and {maximum}, got {value}")


def _format_hhmm(value: time) -> str:
    return f"{value.hour:02d}{value.minute:02d}"


def validate_safe_command(command: str) -> None:
    """Validate that a command is non-empty printable ASCII and not forbidden.

    Refuses OTA commands (`OTA:*`), `PCut*` commands, and factory reset
    commands (`TOffAll`, `SCH:RESET`) case-insensitively on the whole command
    and on every underscore-chained token, refuses any command containing
    `ota:` or `pcut` anywhere, and blocks attempts obfuscated with
    leading/trailing/embedded NUL or control characters.
    """
    cleaned = command.strip(" \t\r\n\x00")
    if not cleaned:
        raise ValueError("Command must not be empty")

    collapsed = "".join(
        ch for ch in cleaned if ord(ch) >= 0x20 and ord(ch) != 0x7F
    ).strip().lower()

    candidates = [collapsed, *(part.strip() for part in collapsed.split("_") if part.strip())]
    for token in candidates:
        for prefix in _FORBIDDEN_PREFIXES:
            if token.startswith(prefix):
                raise ForbiddenCommandError(
                    f"Command {command!r} is forbidden (blocked prefix {prefix!r})"
                )
        if token in _FORBIDDEN_EXACT or token.startswith("sch:reset:"):
            raise ForbiddenCommandError(
                f"Command {command!r} is forbidden (factory reset command)"
            )

    for forbidden_sub in _FORBIDDEN_PREFIXES:
        if forbidden_sub in collapsed:
            raise ForbiddenCommandError(
                f"Command {command!r} is forbidden (contains {forbidden_sub!r})"
            )

    stripped = command.strip()
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in stripped):
        raise ValueError(
            f"Command must not contain NUL or control characters: {command!r}"
        )

    try:
        stripped.encode("ascii")
    except UnicodeEncodeError as err:
        raise ValueError(f"Command must be ASCII: {command!r}") from err


def encode_command(command: str, caps: ModelCapabilities) -> bytes:
    """Validate, strip surrounding whitespace, and encode a command for `0xdead`."""
    validate_safe_command(command)
    return command.strip().encode("ascii") + caps.command_terminator


def build_power_command(on: bool, caps: ModelCapabilities) -> str:
    """Build the dialect-appropriate power on/off command."""
    if caps.uppercase_power:
        return "ON" if on else "OFF"
    return "on" if on else "off"


def build_brightness_command(level: int) -> str:
    """Build a master brightness command (`A<0-100>`)."""
    _validate_int_range("level", level, 0, 100)
    return f"A{level}"


def build_turn_on_sequence(
    caps: ModelCapabilities,
    *,
    brightness: int | None = None,
) -> list[str]:
    """Build the command sequence to turn on the light, handling model quirks.

    On controllers with `low_brightness_turn_on_quirk` (Pro v3), turning on at
    brightness 2 or below sends `A3`, `ON`, `A<level>`.
    """
    power_on = build_power_command(True, caps)
    if brightness is None:
        return [power_on]

    _validate_int_range("brightness", brightness, 1, 100)
    if caps.low_brightness_turn_on_quirk and brightness <= 2:
        return ["A3", power_on, f"A{brightness}"]
    return [power_on, f"A{brightness}"]


def build_channel_command(channel: str, level: int, caps: ModelCapabilities) -> str:
    """Build a single RGBW channel command (`R`, `G`, `B`, or `W` 0..100)."""
    if not caps.has_rgbw:
        raise UnsupportedCommandError(
            f"{caps.model_name} does not support individual RGBW channels"
        )
    normalized = channel.upper()
    if normalized not in _VALID_CHANNELS:
        raise ValueError(f"Invalid channel {channel!r}, expected one of R, G, B, W")
    _validate_int_range("level", level, 0, 100)
    return f"{normalized}{level}"


def build_levels_commands(
    caps: ModelCapabilities,
    *,
    brightness: int | None = None,
    channels: ColorChannels | None = None,
) -> list[str]:
    """Build level write command(s), combined on v2+ or separate on v1."""
    if brightness is None and channels is None:
        raise ValueError("At least one of brightness or channels must be provided")
    if channels is not None and not caps.has_rgbw:
        raise UnsupportedCommandError(
            f"{caps.model_name} does not support RGBW color channels"
        )

    parts: list[str] = []
    if brightness is not None:
        parts.append(build_brightness_command(brightness))
    if channels is not None:
        parts.extend(
            [
                f"R{channels.red}",
                f"G{channels.green}",
                f"B{channels.blue}",
                f"W{channels.white}",
            ]
        )

    if caps.combined_level_write and len(parts) > 1:
        return ["_".join(parts)]
    return parts


def build_timer1_command(
    on_time: time,
    off_time: time,
    sunrise_minutes: int = 0,
    sunset_minutes: int = 0,
) -> str:
    """Build a Timer 1 schedule write command (`TOn:HHMM_HHMM_sun_set`)."""
    _validate_int_range("sunrise_minutes", sunrise_minutes, 0, 60)
    _validate_int_range("sunset_minutes", sunset_minutes, 0, 60)
    return (
        f"TOn:{_format_hhmm(on_time)}_{_format_hhmm(off_time)}_"
        f"{sunrise_minutes}_{sunset_minutes}"
    )


def build_timer1_off_command() -> str:
    """Build the command to disable Timer 1."""
    return "TOff"


def build_timer2_command(
    on_time: time,
    off_time: time,
    sunrise_minutes: int = 0,
    sunset_minutes: int = 0,
    *,
    caps: ModelCapabilities,
) -> str:
    """Build a Timer 2 schedule write command (`TOn2:HHMM_HHMM_sun_set`)."""
    if not caps.has_timer2:
        raise UnsupportedCommandError(f"{caps.model_name} does not support Timer 2")
    _validate_int_range("sunrise_minutes", sunrise_minutes, 0, 60)
    _validate_int_range("sunset_minutes", sunset_minutes, 0, 60)
    return (
        f"TOn2:{_format_hhmm(on_time)}_{_format_hhmm(off_time)}_"
        f"{sunrise_minutes}_{sunset_minutes}"
    )


def build_timer2_off_command(caps: ModelCapabilities) -> str:
    """Build the command to disable Timer 2."""
    if not caps.has_timer2:
        raise UnsupportedCommandError(f"{caps.model_name} does not support Timer 2")
    return "TOff2"


def build_timer2_color_command(
    channels: ColorChannels,
    caps: ModelCapabilities,
) -> str:
    """Build the Timer 2 color mix command (`T2C:ON:rrr:ggg:bbb:www`)."""
    if not caps.has_timer2_color:
        raise UnsupportedCommandError(
            f"{caps.model_name} does not support Timer 2 color mix"
        )
    return (
        f"T2C:ON:{channels.red:03d}:{channels.green:03d}:"
        f"{channels.blue:03d}:{channels.white:03d}"
    )


def build_timer2_color_off_command(caps: ModelCapabilities) -> str:
    """Build the command to disable Timer 2 custom color mix."""
    if not caps.has_timer2_color:
        raise UnsupportedCommandError(
            f"{caps.model_name} does not support Timer 2 color mix"
        )
    return "T2C:OFF"


def build_boost_manual_command(on: bool, caps: ModelCapabilities) -> str:
    """Build the manual Boost on/off command (`BoostOn` / `BoostOff`)."""
    if not caps.has_boost or not caps.supports_manual_boost:
        raise UnsupportedCommandError(
            f"{caps.model_name} does not support manual Boost"
        )
    return "BoostOn" if on else "BoostOff"


def build_boost_schedule_command(
    slot: int,
    start_time: time,
    duration_minutes: int,
    caps: ModelCapabilities,
) -> str:
    """Build a scheduled Boost slot command (`BoostTime` or `BoostTime2`)."""
    if not caps.has_boost or slot < 1 or slot > caps.boost_slots:
        raise UnsupportedCommandError(
            f"{caps.model_name} does not support Boost slot {slot}"
        )
    _validate_int_range("duration_minutes", duration_minutes, 1, 1440)
    prefix = "BoostTime" if slot == 1 else "BoostTime2"
    return f"{prefix}:{_format_hhmm(start_time)}_{duration_minutes}"


def build_boost_schedule_off_command(slot: int, caps: ModelCapabilities) -> str:
    """Build the command to disable a scheduled Boost slot.

    v1 controllers disable slot 1 using `BoostTime:0000_001`. v2+ use `BoostOff1`/`BoostOff2`.
    """
    if not caps.has_boost or slot < 1 or slot > caps.boost_slots:
        raise UnsupportedCommandError(
            f"{caps.model_name} does not support Boost slot {slot}"
        )
    if caps.boost_off_uses_zero_time:
        return "BoostTime:0000_001"
    return f"BoostOff{slot}"


def clock_target_uuid(caps: ModelCapabilities) -> str:
    """Return the GATT characteristic UUID used to write the controller clock."""
    return CLOCK_CHAR_UUID if caps.clock_via_characteristic else WRITE_CHAR_UUID


def build_clock_payload(
    dt: datetime,
    caps: ModelCapabilities | None = None,
) -> bytes:
    """Build the `yyyyMMddHHmmss` clock payload bytes."""
    payload = dt.strftime("%Y%m%d%H%M%S").encode("ascii")
    if caps is not None and not caps.clock_via_characteristic:
        return payload + caps.command_terminator
    return payload
