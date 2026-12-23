"""Diagnostics support for Twinstar LightControl."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, time
from typing import Any

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_ADDRESS, CONF_MODEL_OVERRIDE, MODEL_OVERRIDE_AUTO
from .coordinator import TwinstarConfigEntry

TO_REDACT: set[str] = {
    CONF_ADDRESS,
    "unique_id",
    "mac",
    "formatted_mac",
    "ble_address",
    "source",
}


def _json_safe(value: Any) -> Any:
    """Convert dataclasses, bytes, and datetime/time values to JSON-safe primitives."""
    if isinstance(value, (datetime, time)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_safe(item) for item in value]
    return value


def _scrub_mac_substrings(value: Any, needles: tuple[str, ...]) -> Any:
    """Replace any accidental raw MAC substrings in nested strings with REDACTED."""
    if isinstance(value, str):
        lower = value.lower()
        for needle in needles:
            if needle and needle in lower:
                return REDACTED
        return value
    if isinstance(value, dict):
        return {k: _scrub_mac_substrings(v, needles) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_mac_substrings(item, needles) for item in value]
    return value


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: TwinstarConfigEntry,
) -> dict[str, Any]:
    """Return diagnostics for a Twinstar LightControl config entry."""
    coordinator = entry.runtime_data
    service_info = coordinator.last_service_info
    state = coordinator.data

    bluetooth_summary: dict[str, Any] | None = None
    if service_info is not None:
        bluetooth_summary = {
            "address": service_info.address,
            "name": service_info.name,
            "rssi": service_info.rssi,
            "connectable": service_info.connectable,
            "service_uuids": list(service_info.service_uuids),
            "source": service_info.source,
            "time": service_info.time,
        }

    raw_payload: dict[str, Any] = {
        "config_entry": {
            "entry_id": entry.entry_id,
            "version": entry.version,
            "domain": entry.domain,
            "title": entry.title,
            "unique_id": entry.unique_id,
            "data": dict(entry.data),
            "options": dict(entry.options),
        },
        "capabilities": {
            "detected_model": coordinator.detected_product_type.value,
            "effective_model": coordinator.capabilities.product_type.value,
            "model_override": entry.options.get(
                CONF_MODEL_OVERRIDE,
                MODEL_OVERRIDE_AUTO,
            ),
            "flags": _json_safe(asdict(coordinator.capabilities)),
        },
        "device": {
            "address": coordinator.address,
            "formatted_mac": coordinator.formatted_mac,
            "device_name": coordinator.device_name,
            "available": coordinator.device_available,
            "connected": coordinator.client.is_connected,
            "rssi": coordinator.rssi,
            "last_poll_busy": coordinator.last_poll_busy,
            "unsupported_queries": sorted(coordinator.client.unsupported_queries),
        },
        "bluetooth": bluetooth_summary,
        "state": _json_safe(asdict(state)) if state is not None else None,
    }

    redacted = async_redact_data(raw_payload, TO_REDACT)
    mac_needles = (
        coordinator.address.lower(),
        coordinator.formatted_mac.lower(),
        coordinator.formatted_mac.lower().replace(":", ""),
    )
    result: dict[str, Any] = _scrub_mac_substrings(redacted, mac_needles)
    return result
