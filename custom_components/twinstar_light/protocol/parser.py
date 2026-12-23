"""Typed reply parsers and shape validators for Twinstar BLE protocol replies."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime, time

from .commands import (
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
)
from .errors import MalformedReplyError
from .state import (
    BoostSchedule,
    ColorChannels,
    FirmwareVersion,
    LiveStatus,
    ScheduleDay,
    ScheduleList,
    Timer2Color,
    TimerSchedule,
)

RawReply = str | bytes | bytearray

_SEMVER_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")
_BRIGHT_PREFIX_RE = re.compile(r"^brightlevel:(-?\d+)$", re.IGNORECASE)
_INT_RE = re.compile(r"^\d+$")
_HHMM_RE = re.compile(r"^(\d{2})(\d{2})$")
_CLOCK_RE = re.compile(r"^\d{14}$")


def decode_reply(raw: RawReply) -> str:
    """Decode raw bytes or string from `0xfef4`/`0xfef5`, trimming trailing NULs and whitespace."""
    if isinstance(raw, (bytes, bytearray)):
        try:
            text = bytes(raw).decode("utf-8")
        except UnicodeDecodeError as err:
            raise MalformedReplyError(f"Non-UTF-8 reply bytes: {raw!r}") from err
    else:
        text = raw
    return text.strip().rstrip("\x00").strip()


def _parse_int(value: str, *, field_name: str, minimum: int, maximum: int) -> int:
    if not _INT_RE.match(value):
        raise MalformedReplyError(f"Invalid integer for {field_name}: {value!r}")
    parsed = int(value)
    if not (minimum <= parsed <= maximum):
        raise MalformedReplyError(
            f"{field_name} out of range ({minimum}..{maximum}): {parsed}"
        )
    return parsed


def _parse_hhmm(value: str, *, field_name: str) -> time:
    match = _HHMM_RE.match(value)
    if not match:
        raise MalformedReplyError(f"Invalid HHMM time for {field_name}: {value!r}")
    hour = int(match.group(1))
    minute = int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise MalformedReplyError(f"Out-of-range HHMM time for {field_name}: {value!r}")
    return time(hour=hour, minute=minute)


def parse_version(raw: RawReply) -> FirmwareVersion:
    """Parse a `version` reply (`VER:<x.y.z>_<chip>` or BLINE variants)."""
    text = decode_reply(raw)
    if not text.startswith("VER:"):
        raise MalformedReplyError(f"Invalid version reply: {text!r}")

    body = text[4:].strip()
    if not body:
        raise MalformedReplyError(f"Empty version reply: {text!r}")

    semver_match = _SEMVER_RE.search(body)
    if not semver_match:
        raise MalformedReplyError(f"Missing semantic version in reply: {text!r}")

    major = int(semver_match.group(1))
    minor = int(semver_match.group(2))
    patch = int(semver_match.group(3)) if semver_match.group(3) is not None else 0
    version_str = f"{major}.{minor}.{patch}" if semver_match.group(3) is not None else f"{major}.{minor}"

    tokens = [tok for tok in body.split("_") if tok]
    is_bline = any("bline" in tok.lower() for tok in tokens)

    chip: str | None = None
    for tok in tokens:
        if _SEMVER_RE.fullmatch(tok):
            continue
        if tok.lower() == "bline":
            continue
        chip = tok
        break

    return FirmwareVersion(
        raw=text,
        version=version_str,
        major=major,
        minor=minor,
        patch=patch,
        chip=chip,
        is_bline=is_bline,
    )


def parse_username(raw: RawReply) -> str | None:
    """Parse a `username` reply (`USER:<name>` or `USER:NONE`)."""
    text = decode_reply(raw)
    if not text.startswith("USER:"):
        raise MalformedReplyError(f"Invalid username reply: {text!r}")
    value = text[5:].strip()
    if not value or value.upper() == "NONE":
        return None
    return value


def parse_power(raw: RawReply) -> bool:
    """Parse a `powerstatus` reply (`ON` / `OFF`, case-insensitive)."""
    text = decode_reply(raw)
    upper = text.upper()
    if upper == "ON":
        return True
    if upper == "OFF":
        return False
    raise MalformedReplyError(f"Invalid powerstatus reply: {text!r}")


def parse_brightness(raw: RawReply) -> int:
    """Parse a `brightlevel` reply (bare integer `0..100` or `brightlevel:<n>`)."""
    text = decode_reply(raw)
    match = _BRIGHT_PREFIX_RE.match(text)
    if match:
        num_str = match.group(1)
    elif _INT_RE.match(text):
        num_str = text
    else:
        raise MalformedReplyError(f"Invalid brightlevel reply: {text!r}")

    return _parse_int(num_str, field_name="brightness", minimum=0, maximum=100)


def parse_color_values(raw: RawReply) -> ColorChannels:
    """Parse a `colorvalues` reply (`CL:r,g,b,w`)."""
    text = decode_reply(raw)
    if not text.startswith("CL:"):
        raise MalformedReplyError(f"Invalid colorvalues reply: {text!r}")
    parts = text[3:].split(",")
    if len(parts) != 4:
        raise MalformedReplyError(f"Expected 4 channels in colorvalues reply: {text!r}")
    r = _parse_int(parts[0].strip(), field_name="red", minimum=0, maximum=100)
    g = _parse_int(parts[1].strip(), field_name="green", minimum=0, maximum=100)
    b = _parse_int(parts[2].strip(), field_name="blue", minimum=0, maximum=100)
    w = _parse_int(parts[3].strip(), field_name="white", minimum=0, maximum=100)
    return ColorChannels(red=r, green=g, blue=b, white=w)


def _parse_timer_body(body: str, *, allow_v2_suffix: bool) -> TimerSchedule:
    parts = body.split("_")
    if len(parts) == 4:
        on_time = _parse_hhmm(parts[0], field_name="on_time")
        off_time = _parse_hhmm(parts[1], field_name="off_time")
        sunrise = _parse_int(parts[2], field_name="sunrise_minutes", minimum=0, maximum=60)
        sunset = _parse_int(parts[3], field_name="sunset_minutes", minimum=0, maximum=60)
        return TimerSchedule(
            enabled=True,
            on_time=on_time,
            off_time=off_time,
            sunrise_minutes=sunrise,
            sunset_minutes=sunset,
            brightness=None,
        )

    if allow_v2_suffix and len(parts) == 6:
        on_time = _parse_hhmm(parts[0], field_name="on_time")
        off_time = _parse_hhmm(parts[1], field_name="off_time")
        sunrise = _parse_int(parts[2], field_name="sunrise_minutes", minimum=0, maximum=60)
        sunset = _parse_int(parts[3], field_name="sunset_minutes", minimum=0, maximum=60)
        brightness = _parse_int(parts[4], field_name="brightness", minimum=0, maximum=100)
        # The trailing ON/OFF field is NOT an enabled flag. Hardware (Pro v3,
        # firmware 3.0.0_c2) answered `T1:2051_2053_1_1_100_OFF` for a timer that
        # then fired on schedule, and the official app's timer screen ignores the
        # field. A reply that carries a schedule is an enabled timer. A disabled
        # timer answers `T1:NONE` / `T2:NONE`. The field's meaning is unknown, so
        # it is validated for shape and otherwise ignored.
        if parts[5].upper() not in ("ON", "OFF"):
            raise MalformedReplyError(f"Invalid timer trailing field: {parts[5]!r}")
        return TimerSchedule(
            enabled=True,
            on_time=on_time,
            off_time=off_time,
            sunrise_minutes=sunrise,
            sunset_minutes=sunset,
            brightness=brightness,
        )

    raise MalformedReplyError(f"Unexpected timer field count in {body!r}")


def parse_timer_state(raw: RawReply, *, slot: int = 1) -> TimerSchedule:
    """Parse a `timerstate` (slot=1) or `timer2state` (slot=2) reply."""
    if slot not in (1, 2):
        raise ValueError(f"Timer slot must be 1 or 2, got {slot}")
    text = decode_reply(raw)

    if slot == 1:
        if text == "T1:NONE" or text.upper() == "TOFF":
            return TimerSchedule(enabled=False)
        if text.startswith("T1:"):
            return _parse_timer_body(text[3:], allow_v2_suffix=True)
        if text.startswith("TOn:"):
            return _parse_timer_body(text[4:], allow_v2_suffix=False)
        raise MalformedReplyError(f"Invalid timerstate reply: {text!r}")

    if text == "T2:NONE" or text.upper() == "TOFF2":
        return TimerSchedule(enabled=False)
    if text.startswith("T2:"):
        return _parse_timer_body(text[3:], allow_v2_suffix=True)
    raise MalformedReplyError(f"Invalid timer2state reply: {text!r}")


def parse_timer1_state(raw: RawReply) -> TimerSchedule:
    """Parse a `timerstate` reply."""
    return parse_timer_state(raw, slot=1)


def parse_timer2_state(raw: RawReply) -> TimerSchedule:
    """Parse a `timer2state` reply."""
    return parse_timer_state(raw, slot=2)


def parse_timer2_color(raw: RawReply) -> Timer2Color:
    """Parse a `timer2color` reply (`T2C:ON:rrr:ggg:bbb:www`, `T2C:OFF`, `T2C:OFF:...`)."""
    text = decode_reply(raw)
    if not text.startswith("T2C:"):
        raise MalformedReplyError(f"Invalid timer2color reply: {text!r}")

    parts = text.split(":")
    mode = parts[1].upper()
    if mode == "NONE" and len(parts) == 2:
        return Timer2Color(enabled=False, channels=None)

    if mode == "OFF":
        if len(parts) == 2:
            return Timer2Color(enabled=False, channels=None)
        if len(parts) == 6:
            channels = ColorChannels(
                red=_parse_int(parts[2], field_name="red", minimum=0, maximum=100),
                green=_parse_int(parts[3], field_name="green", minimum=0, maximum=100),
                blue=_parse_int(parts[4], field_name="blue", minimum=0, maximum=100),
                white=_parse_int(parts[5], field_name="white", minimum=0, maximum=100),
            )
            return Timer2Color(enabled=False, channels=channels)
        raise MalformedReplyError(f"Invalid T2C:OFF reply: {text!r}")

    if mode == "ON":
        if len(parts) != 6:
            raise MalformedReplyError(f"Invalid T2C:ON reply: {text!r}")
        channels = ColorChannels(
            red=_parse_int(parts[2], field_name="red", minimum=0, maximum=100),
            green=_parse_int(parts[3], field_name="green", minimum=0, maximum=100),
            blue=_parse_int(parts[4], field_name="blue", minimum=0, maximum=100),
            white=_parse_int(parts[5], field_name="white", minimum=0, maximum=100),
        )
        return Timer2Color(enabled=True, channels=channels)

    raise MalformedReplyError(f"Invalid timer2color mode: {text!r}")


def _parse_boost_body(body: str, *, allow_active_flag: bool) -> BoostSchedule:
    parts = body.split("_")
    if len(parts) == 2:
        start_time = _parse_hhmm(parts[0], field_name="start_time")
        duration = _parse_int(parts[1], field_name="duration_minutes", minimum=0, maximum=1440)
        return BoostSchedule(
            enabled=True,
            start_time=start_time,
            duration_minutes=duration,
            active=None,
        )

    if allow_active_flag and len(parts) == 3:
        start_time = _parse_hhmm(parts[0], field_name="start_time")
        duration = _parse_int(parts[1], field_name="duration_minutes", minimum=0, maximum=1440)
        flag = parts[2].upper()
        if flag in ("YES", "ON"):
            active = True
        elif flag in ("NO", "OFF"):
            active = False
        else:
            raise MalformedReplyError(f"Invalid boost active flag: {parts[2]!r}")
        return BoostSchedule(
            enabled=True,
            start_time=start_time,
            duration_minutes=duration,
            active=active,
        )

    raise MalformedReplyError(f"Unexpected boost field count in {body!r}")


def parse_boost_state(raw: RawReply, *, slot: int = 1) -> BoostSchedule:
    """Parse a `booststate` (slot=1) or `boost2state` (slot=2) reply."""
    if slot not in (1, 2):
        raise ValueError(f"Boost slot must be 1 or 2, got {slot}")
    text = decode_reply(raw)

    if slot == 1:
        if text == "B1:NONE" or text.upper() == "BOOSTOFF":
            return BoostSchedule(enabled=False)
        if text.startswith("B1:"):
            return _parse_boost_body(text[3:], allow_active_flag=True)
        if text.startswith("BoostOn:"):
            return _parse_boost_body(text[8:], allow_active_flag=False)
        raise MalformedReplyError(f"Invalid booststate reply: {text!r}")

    if text == "B2:NONE":
        return BoostSchedule(enabled=False)
    if text.startswith("B2:"):
        return _parse_boost_body(text[3:], allow_active_flag=True)
    raise MalformedReplyError(f"Invalid boost2state reply: {text!r}")


def parse_boost1_state(raw: RawReply) -> BoostSchedule:
    """Parse a `booststate` reply."""
    return parse_boost_state(raw, slot=1)


def parse_boost2_state(raw: RawReply) -> BoostSchedule:
    """Parse a `boost2state` reply."""
    return parse_boost_state(raw, slot=2)


def parse_schedule_state(raw: RawReply) -> bool:
    """Parse a `schedulestate` reply (`SCH:ON` / `SCH:OFF` / `SCH:NONE`)."""
    text = decode_reply(raw)
    if not text.startswith("SCH:"):
        raise MalformedReplyError(f"Invalid schedulestate reply: {text!r}")
    state = text[4:].strip().upper()
    if state == "ON":
        return True
    if state in ("OFF", "NONE"):
        return False
    raise MalformedReplyError(f"Unexpected schedulestate value: {text!r}")


def parse_schedule_day(raw: RawReply) -> ScheduleDay:
    """Parse a `scheduleday` reply (`SCHDAY:<day>/<total>` or `SCHDAY:NONE`)."""
    text = decode_reply(raw)
    if not text.startswith("SCHDAY:"):
        raise MalformedReplyError(f"Invalid scheduleday reply: {text!r}")
    body = text[7:].strip()
    if body.upper() == "NONE":
        return ScheduleDay(enabled=False)
    parts = body.split("/")
    if len(parts) != 2:
        raise MalformedReplyError(f"Invalid scheduleday format: {text!r}")
    day = _parse_int(parts[0].strip(), field_name="day", minimum=0, maximum=366)
    total = _parse_int(parts[1].strip(), field_name="total_days", minimum=1, maximum=366)
    return ScheduleDay(enabled=True, day=day, total_days=total)


def parse_schedule_list(raw: RawReply) -> ScheduleList:
    """Parse a `schedulelist` reply (`SCHLIST:<count>:<n>:<v1,v2,...>` or `SCHLIST:NONE`)."""
    text = decode_reply(raw)
    if not text.startswith("SCHLIST:"):
        raise MalformedReplyError(f"Invalid schedulelist reply: {text!r}")
    body = text[8:].strip()
    if body.upper() == "NONE":
        return ScheduleList(enabled=False)
    parts = body.split(":", 2)
    if len(parts) != 3:
        raise MalformedReplyError(f"Invalid schedulelist format: {text!r}")
    count = _parse_int(parts[0].strip(), field_name="count", minimum=0, maximum=1000)
    page = _parse_int(parts[1].strip(), field_name="page", minimum=0, maximum=1000)
    raw_values = parts[2].strip()
    values: tuple[int, ...]
    if not raw_values:
        values = ()
    else:
        values = tuple(
            _parse_int(item.strip(), field_name="schedule_value", minimum=0, maximum=100)
            for item in raw_values.split(",")
        )
    return ScheduleList(enabled=True, count=count, page=page, values=values)


def parse_live_status(raw: RawReply) -> LiveStatus:
    """Parse a `livestatus` reply (`LIVE:KEY=VAL,...`), tolerating unknown keys."""
    text = decode_reply(raw)
    if not text.startswith("LIVE:"):
        raise MalformedReplyError(f"Invalid livestatus reply: {text!r}")
    body = text[5:].strip()
    if not body:
        raise MalformedReplyError(f"Empty livestatus reply: {text!r}")

    fields: dict[str, str] = {}
    for entry in body.split(","):
        item = entry.strip()
        if not item or "=" not in item:
            raise MalformedReplyError(f"Malformed livestatus entry {item!r} in {text!r}")
        key, value = item.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            raise MalformedReplyError(f"Empty key in livestatus reply: {text!r}")
        fields[key] = value

    power: bool | None = None
    if "PWR" in fields:
        pwr_val = fields["PWR"].upper()
        if pwr_val == "ON":
            power = True
        elif pwr_val == "OFF":
            power = False
        else:
            raise MalformedReplyError(f"Invalid PWR value in livestatus: {fields['PWR']!r}")

    brightness: int | None = None
    if "BRI" in fields:
        brightness = _parse_int(fields["BRI"], field_name="BRI", minimum=0, maximum=100)

    lighting_remaining: int | None = None
    if "LREM" in fields:
        lighting_remaining = _parse_int(
            fields["LREM"],
            field_name="LREM",
            minimum=0,
            maximum=1440 * 30,
        )

    boost_remaining: int | None = None
    if "BREM" in fields:
        boost_remaining = _parse_int(
            fields["BREM"],
            field_name="BREM",
            minimum=0,
            maximum=1440 * 30,
        )

    return LiveStatus(
        raw=text,
        fields=fields,
        power=power,
        brightness=brightness,
        lighting_remaining_minutes=lighting_remaining,
        boost_remaining_minutes=boost_remaining,
    )


def parse_clock(raw: RawReply) -> datetime:
    """Parse a `0xfef5` clock characteristic value (`yyyyMMddHHmmss`)."""
    text = decode_reply(raw)
    if not _CLOCK_RE.match(text):
        raise MalformedReplyError(f"Invalid clock timestamp: {text!r}")
    try:
        return datetime.strptime(text, "%Y%m%d%H%M%S")
    except ValueError as err:
        raise MalformedReplyError(f"Invalid calendar timestamp: {text!r}") from err


_QUERY_PARSERS: dict[str, Callable[[RawReply], object]] = {
    QUERY_VERSION: parse_version,
    QUERY_USERNAME: parse_username,
    QUERY_POWER: parse_power,
    QUERY_BRIGHTNESS: parse_brightness,
    QUERY_COLOR: parse_color_values,
    QUERY_TIMER1: parse_timer1_state,
    QUERY_TIMER2: parse_timer2_state,
    QUERY_TIMER2_COLOR: parse_timer2_color,
    QUERY_BOOST1: parse_boost1_state,
    QUERY_BOOST2: parse_boost2_state,
    QUERY_SCHEDULE_STATE: parse_schedule_state,
    QUERY_SCHEDULE_DAY: parse_schedule_day,
    QUERY_SCHEDULE_LIST: parse_schedule_list,
    QUERY_LIVE_STATUS: parse_live_status,
}


def is_known_query(query: str) -> bool:
    """Return True if `query` has a registered reply parser and shape validator."""
    return query.strip() in _QUERY_PARSERS


def matches_reply_shape(query: str, raw: RawReply) -> bool:
    """Return True if `raw` matches the expected reply shape for `query`."""
    parser = _QUERY_PARSERS.get(query.strip())
    if parser is None:
        return False
    try:
        parser(raw)
    except MalformedReplyError:
        return False
    return True
