"""Platform entity services for Twinstar LightControl."""

from __future__ import annotations

from datetime import time

import probatio
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
    UnknownUser,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import service
from homeassistant.helpers.typing import VolDictType

from .const import (
    DOMAIN,
    SERVICE_SEND_RAW_COMMAND,
    SERVICE_SET_BOOST_SCHEDULE,
    SERVICE_SET_TIMER,
)
from .light import TwinstarLightEntity
from .protocol import ColorChannels, ForbiddenCommandError, validate_safe_command

ATTR_TIMER = "timer"
ATTR_ON_TIME = "on_time"
ATTR_OFF_TIME = "off_time"
ATTR_SUNRISE_MINUTES = "sunrise_minutes"
ATTR_SUNSET_MINUTES = "sunset_minutes"
ATTR_COLOR_RED = "color_red"
ATTR_COLOR_GREEN = "color_green"
ATTR_COLOR_BLUE = "color_blue"
ATTR_COLOR_WHITE = "color_white"
ATTR_DISABLE_TIMER2_COLOR = "disable_timer2_color"

ATTR_SLOT = "slot"
ATTR_ENABLED = "enabled"
ATTR_START_TIME = "start_time"
ATTR_DURATION_MINUTES = "duration_minutes"

ATTR_COMMAND = "command"

_PERCENT_VALIDATOR = probatio.All(probatio.Coerce(int), probatio.Range(min=0, max=100))

SET_TIMER_SCHEMA: VolDictType = {
    probatio.Required(ATTR_TIMER): probatio.All(
        probatio.Coerce(int), probatio.Range(min=1, max=2)
    ),
    probatio.Required(ATTR_ON_TIME): cv.time,
    probatio.Required(ATTR_OFF_TIME): cv.time,
    probatio.Optional(ATTR_SUNRISE_MINUTES, default=0): probatio.All(
        probatio.Coerce(int), probatio.Range(min=0, max=60)
    ),
    probatio.Optional(ATTR_SUNSET_MINUTES, default=0): probatio.All(
        probatio.Coerce(int), probatio.Range(min=0, max=60)
    ),
    probatio.Optional(ATTR_COLOR_RED): _PERCENT_VALIDATOR,
    probatio.Optional(ATTR_COLOR_GREEN): _PERCENT_VALIDATOR,
    probatio.Optional(ATTR_COLOR_BLUE): _PERCENT_VALIDATOR,
    probatio.Optional(ATTR_COLOR_WHITE): _PERCENT_VALIDATOR,
    probatio.Optional(ATTR_DISABLE_TIMER2_COLOR, default=False): cv.boolean,
}

SET_BOOST_SCHEDULE_SCHEMA: VolDictType = {
    probatio.Required(ATTR_SLOT): probatio.All(
        probatio.Coerce(int), probatio.Range(min=1, max=2)
    ),
    probatio.Optional(ATTR_ENABLED, default=True): cv.boolean,
    probatio.Optional(ATTR_START_TIME): cv.time,
    probatio.Optional(ATTR_DURATION_MINUTES): probatio.All(
        probatio.Coerce(int), probatio.Range(min=0, max=1440)
    ),
}

SEND_RAW_COMMAND_SCHEMA: VolDictType = {
    probatio.Required(ATTR_COMMAND): cv.string,
}


async def _async_handle_set_timer(
    entity: TwinstarLightEntity,
    call: ServiceCall,
) -> None:
    """Configure Timer 1 or Timer 2 (and optional Timer 2 color mix)."""
    coordinator = entity.coordinator
    timer_slot: int = call.data[ATTR_TIMER]
    raw_on: time = call.data[ATTR_ON_TIME]
    raw_off: time = call.data[ATTR_OFF_TIME]
    on_time = time(raw_on.hour, raw_on.minute)
    off_time = time(raw_off.hour, raw_off.minute)
    sunrise_minutes: int = call.data[ATTR_SUNRISE_MINUTES]
    sunset_minutes: int = call.data[ATTR_SUNSET_MINUTES]

    color_keys = (ATTR_COLOR_RED, ATTR_COLOR_GREEN, ATTR_COLOR_BLUE, ATTR_COLOR_WHITE)
    has_color_channels = any(key in call.data for key in color_keys)
    disable_t2_color: bool = call.data[ATTR_DISABLE_TIMER2_COLOR]

    if timer_slot == 1:
        if has_color_channels or disable_t2_color:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="timer2_color_requires_timer2",
            )
        await coordinator.async_set_timer1(
            on_time,
            off_time,
            sunrise_minutes,
            sunset_minutes,
        )
        return

    if not coordinator.capabilities.has_timer2:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="unsupported_command",
        )
    if (has_color_channels or disable_t2_color) and not coordinator.capabilities.has_timer2_color:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="unsupported_command",
        )

    timer2_channels: ColorChannels | None = None
    if has_color_channels and not disable_t2_color:
        if all(key in call.data for key in color_keys):
            timer2_channels = ColorChannels(
                red=call.data[ATTR_COLOR_RED],
                green=call.data[ATTR_COLOR_GREEN],
                blue=call.data[ATTR_COLOR_BLUE],
                white=call.data[ATTR_COLOR_WHITE],
            )
        else:
            base_channels = await coordinator.async_resolve_timer2_color_base()
            timer2_channels = ColorChannels(
                red=call.data.get(ATTR_COLOR_RED, base_channels.red),
                green=call.data.get(ATTR_COLOR_GREEN, base_channels.green),
                blue=call.data.get(ATTR_COLOR_BLUE, base_channels.blue),
                white=call.data.get(ATTR_COLOR_WHITE, base_channels.white),
            )

    await coordinator.async_set_timer2(
        on_time,
        off_time,
        sunrise_minutes,
        sunset_minutes,
    )

    if disable_t2_color:
        await coordinator.async_set_timer2_color(None)
    elif timer2_channels is not None:
        await coordinator.async_set_timer2_color(timer2_channels)


async def _async_handle_set_boost_schedule(
    entity: TwinstarLightEntity,
    call: ServiceCall,
) -> None:
    """Configure or disable scheduled Boost slot 1 or 2."""
    coordinator = entity.coordinator
    slot: int = call.data[ATTR_SLOT]
    enabled: bool = call.data[ATTR_ENABLED]
    duration: int | None = call.data.get(ATTR_DURATION_MINUTES)

    if not enabled or duration == 0:
        await coordinator.async_disable_boost_schedule(slot)
        return

    raw_start: time | None = call.data.get(ATTR_START_TIME)
    if raw_start is None or duration is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="boost_schedule_missing_fields",
        )

    start_time = time(raw_start.hour, raw_start.minute)
    await coordinator.async_set_boost_schedule(slot, start_time, duration)


async def _async_handle_send_raw_command(
    entity: TwinstarLightEntity,
    call: ServiceCall,
) -> ServiceResponse:
    """Require admin permissions, validate safety rules, and send a raw ASCII command."""
    if call.context.user_id is not None:
        user = await entity.hass.auth.async_get_user(call.context.user_id)
        if user is None:
            raise UnknownUser(context=call.context)
        if not user.is_admin:
            raise Unauthorized(context=call.context)

    command: str = call.data[ATTR_COMMAND]
    try:
        validate_safe_command(command)
    except ForbiddenCommandError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="forbidden_command",
        ) from err
    except ValueError as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_raw_command",
            translation_placeholders={"error": str(err)},
        ) from err

    reply = await entity.coordinator.async_send_raw_command(command)
    return {"reply": reply}


@callback
def async_register_services(hass: HomeAssistant) -> None:
    """Register Twinstar LightControl platform entity services in async_setup."""
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_SET_TIMER,
        entity_domain=LIGHT_DOMAIN,
        schema=SET_TIMER_SCHEMA,
        func=_async_handle_set_timer,
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_SET_BOOST_SCHEDULE,
        entity_domain=LIGHT_DOMAIN,
        schema=SET_BOOST_SCHEDULE_SCHEMA,
        func=_async_handle_set_boost_schedule,
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_SEND_RAW_COMMAND,
        entity_domain=LIGHT_DOMAIN,
        schema=SEND_RAW_COMMAND_SCHEMA,
        func=_async_handle_send_raw_command,
        supports_response=SupportsResponse.OPTIONAL,
    )
