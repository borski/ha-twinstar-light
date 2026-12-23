"""Constants for the Twinstar LightControl integration."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.const import CONF_ADDRESS, CONF_MODEL, CONF_NAME, Platform

DOMAIN = "twinstar_light"
MANUFACTURER = "Twinstar"

PLATFORMS: tuple[Platform, ...] = (
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SWITCH,
    Platform.TIME,
    Platform.SENSOR,
    Platform.BUTTON,
)

CONF_FIRMWARE = "firmware"
CONF_MODEL_OVERRIDE = "model_override"
CONF_POLL_INTERVAL = "poll_interval"
CONF_IDLE_DISCONNECT = "idle_disconnect"

MODEL_OVERRIDE_AUTO = "auto"

DEFAULT_POLL_INTERVAL = 5
MIN_POLL_INTERVAL = 1
MAX_POLL_INTERVAL = 60

DEFAULT_IDLE_DISCONNECT = 8
MIN_IDLE_DISCONNECT = 2
MAX_IDLE_DISCONNECT = 60

CLOCK_SYNC_DRIFT_SECONDS = 60
METADATA_REFRESH_INTERVAL = timedelta(hours=24)

DISCOVERY_NAME_PREFIXES: tuple[str, ...] = (
    "Twinstar",
    "TWINSTAR",
    "LightControl",
)

SERVICE_SET_TIMER = "set_timer"
SERVICE_SET_BOOST_SCHEDULE = "set_boost_schedule"
SERVICE_SEND_RAW_COMMAND = "send_raw_command"

__all__ = [
    "CLOCK_SYNC_DRIFT_SECONDS",
    "CONF_ADDRESS",
    "CONF_FIRMWARE",
    "CONF_IDLE_DISCONNECT",
    "CONF_MODEL",
    "CONF_MODEL_OVERRIDE",
    "CONF_NAME",
    "CONF_POLL_INTERVAL",
    "DEFAULT_IDLE_DISCONNECT",
    "DEFAULT_POLL_INTERVAL",
    "DISCOVERY_NAME_PREFIXES",
    "DOMAIN",
    "MANUFACTURER",
    "MAX_IDLE_DISCONNECT",
    "MAX_POLL_INTERVAL",
    "METADATA_REFRESH_INTERVAL",
    "MIN_IDLE_DISCONNECT",
    "MIN_POLL_INTERVAL",
    "MODEL_OVERRIDE_AUTO",
    "PLATFORMS",
    "SERVICE_SEND_RAW_COMMAND",
    "SERVICE_SET_BOOST_SCHEDULE",
    "SERVICE_SET_TIMER",
]
