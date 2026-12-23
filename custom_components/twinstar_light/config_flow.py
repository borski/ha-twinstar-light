"""Config flow and options flow for Twinstar LightControl."""

from __future__ import annotations

import logging
from typing import Any

import probatio
from bleak.backends.device import BLEDevice
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
    OptionsFlowWithReload,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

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
    DISCOVERY_NAME_PREFIXES,
    DOMAIN,
    MAX_IDLE_DISCONNECT,
    MAX_POLL_INTERVAL,
    MIN_IDLE_DISCONNECT,
    MIN_POLL_INTERVAL,
    MODEL_OVERRIDE_AUTO,
)
from .protocol import (
    DeviceBusyError,
    FirmwareVersion,
    NotTwinstarDeviceError,
    ProductType,
    TwinstarClient,
    TwinstarError,
    detect_product_type_from_name,
    get_capabilities,
    refine_product_type_from_version,
)

_LOGGER = logging.getLogger(__name__)


def _is_twinstar_service_info(info: BluetoothServiceInfoBleak) -> bool:
    """Return True if a Bluetooth advertisement matches a Twinstar controller name."""
    return bool(info.name) and info.name.startswith(DISCOVERY_NAME_PREFIXES)


async def _async_probe_device(
    ble_device: BLEDevice,
    name: str,
) -> tuple[ProductType, FirmwareVersion]:
    """Connect, verify service 0x0180 + 0xdead/0xfef4, read version, and refine model."""
    detected = detect_product_type_from_name(name)
    client = TwinstarClient(
        device_provider=lambda: ble_device,
        capabilities=get_capabilities(detected),
        name=name,
        auto_refine_model=True,
    )
    firmware = await client.verify_device()
    refined = refine_product_type_from_version(detected, firmware)
    return refined, firmware


class TwinstarConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Twinstar LightControl."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the config flow state."""
        self._discovery_info: BluetoothServiceInfoBleak | None = None
        self._discovered_devices: dict[str, BluetoothServiceInfoBleak] = {}
        self._selected_address: str = ""
        self._selected_name: str = ""
        self._detected_model: ProductType = ProductType.PRO_V3
        self._firmware: FirmwareVersion | None = None
        self._probe_error: str | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow handler."""
        return TwinstarOptionsFlow()

    async def async_step_bluetooth(
        self,
        discovery_info: BluetoothServiceInfoBleak,
    ) -> ConfigFlowResult:
        """Handle a Bluetooth discovery."""
        formatted_mac = dr.format_mac(discovery_info.address)
        await self.async_set_unique_id(formatted_mac)
        self._abort_if_unique_id_configured()

        self._discovery_info = discovery_info
        self._selected_address = discovery_info.address.upper()
        self._selected_name = discovery_info.name or f"Twinstar {self._selected_address}"
        self._detected_model = detect_product_type_from_name(self._selected_name)
        self._firmware = None
        self._probe_error = None

        self.context["title_placeholders"] = {"name": self._selected_name}

        try:
            model, firmware = await _async_probe_device(
                discovery_info.device,
                self._selected_name,
            )
        except NotTwinstarDeviceError:
            return self.async_abort(reason="not_twinstar_device")
        except DeviceBusyError:
            self._probe_error = "device_busy"
        except TwinstarError:
            _LOGGER.debug(
                "Error probing discovered Twinstar device %s",
                self._selected_name,
                exc_info=True,
            )
            self._probe_error = "cannot_connect"
        else:
            self._detected_model = model
            self._firmware = firmware

        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Confirm setup of a discovered or user-selected Twinstar controller."""
        errors: dict[str, str] = {}

        if user_input is not None:
            if self._firmware is None:
                ble_device = bluetooth.async_ble_device_from_address(
                    self.hass,
                    self._selected_address,
                    connectable=True,
                )
                if ble_device is None and self._discovery_info is not None:
                    ble_device = self._discovery_info.device
                if ble_device is None:
                    errors["base"] = "device_busy"
                else:
                    try:
                        model, firmware = await _async_probe_device(
                            ble_device,
                            self._selected_name,
                        )
                    except NotTwinstarDeviceError:
                        return self.async_abort(reason="not_twinstar_device")
                    except DeviceBusyError:
                        errors["base"] = "device_busy"
                    except TwinstarError:
                        _LOGGER.debug(
                            "Retry probe failed for %s",
                            self._selected_name,
                            exc_info=True,
                        )
                        errors["base"] = "cannot_connect"
                    else:
                        self._detected_model = model
                        self._firmware = firmware
                        self._probe_error = None

            if not errors and self._firmware is not None:
                return self.async_create_entry(
                    title=self._selected_name,
                    data={
                        CONF_ADDRESS: self._selected_address,
                        CONF_NAME: self._selected_name,
                        CONF_MODEL: self._detected_model.value,
                        CONF_FIRMWARE: self._firmware.raw,
                    },
                )
        elif self._probe_error is not None:
            errors["base"] = self._probe_error

        self._set_confirm_only()
        return self.async_show_form(
            step_id="bluetooth_confirm",
            description_placeholders={
                "name": self._selected_name,
                "address": self._selected_address,
                "model": get_capabilities(self._detected_model).model_name,
                "firmware": self._firmware.raw if self._firmware is not None else "Unknown",
            },
            errors=errors,
        )

    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Handle manual user setup by selecting a discovered Twinstar controller."""
        errors: dict[str, str] = {}

        configured_ids = self._async_current_ids()
        self._discovered_devices = {}
        for info in bluetooth.async_discovered_service_info(
            self.hass,
            connectable=True,
        ):
            if not _is_twinstar_service_info(info):
                continue
            formatted = dr.format_mac(info.address)
            if formatted in configured_ids:
                continue
            self._discovered_devices[info.address.upper()] = info

        if not self._discovered_devices:
            return self.async_abort(
                reason="no_devices_found",
                translation_domain=HOMEASSISTANT_DOMAIN,
            )

        if user_input is not None:
            address = user_input[CONF_ADDRESS].upper()
            info = self._discovered_devices[address]
            formatted_mac = dr.format_mac(info.address)
            await self.async_set_unique_id(formatted_mac, raise_on_progress=False)
            self._abort_if_unique_id_configured()

            name = info.name or f"Twinstar {address}"
            try:
                model, firmware = await _async_probe_device(info.device, name)
            except NotTwinstarDeviceError:
                return self.async_abort(reason="not_twinstar_device")
            except DeviceBusyError:
                errors["base"] = "device_busy"
            except TwinstarError:
                _LOGGER.debug(
                    "Error probing selected Twinstar device %s",
                    name,
                    exc_info=True,
                )
                errors["base"] = "cannot_connect"
            else:
                self._discovery_info = info
                self._selected_address = address
                self._selected_name = name
                self._detected_model = model
                self._firmware = firmware
                self._probe_error = None
                return await self.async_step_bluetooth_confirm()

        options = {
            address: f"{info.name} ({address})"
            for address, info in self._discovered_devices.items()
        }
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {probatio.Required(CONF_ADDRESS): probatio.In(options)}
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Handle reconfiguration to update Bluetooth address or re-probe the device."""
        reconfigure_entry = self._get_reconfigure_entry()
        current_address = str(reconfigure_entry.data[CONF_ADDRESS]).upper()
        errors: dict[str, str] = {}

        if user_input is not None:
            new_address = str(user_input[CONF_ADDRESS]).strip().upper()
            formatted_mac = dr.format_mac(new_address)

            existing = self.hass.config_entries.async_entry_for_domain_unique_id(
                DOMAIN,
                formatted_mac,
            )
            if existing is not None and existing.entry_id != reconfigure_entry.entry_id:
                return self.async_abort(reason="already_configured")

            service_info = bluetooth.async_last_service_info(
                self.hass,
                new_address,
                connectable=True,
            )
            ble_device = (
                service_info.device
                if service_info is not None
                else bluetooth.async_ble_device_from_address(
                    self.hass,
                    new_address,
                    connectable=True,
                )
            )
            if ble_device is None:
                errors["base"] = "device_busy"
            else:
                name = (
                    (service_info.name if service_info is not None else None)
                    or ble_device.name
                    or str(reconfigure_entry.data.get(CONF_NAME, f"Twinstar {new_address}"))
                )
                try:
                    model, firmware = await _async_probe_device(ble_device, name)
                except NotTwinstarDeviceError:
                    return self.async_abort(reason="not_twinstar_device")
                except DeviceBusyError:
                    errors["base"] = "device_busy"
                except TwinstarError:
                    _LOGGER.debug(
                        "Error probing device %s during reconfigure",
                        new_address,
                        exc_info=True,
                    )
                    errors["base"] = "cannot_connect"
                else:
                    return self.async_update_reload_and_abort(
                        reconfigure_entry,
                        unique_id=formatted_mac,
                        title=name,
                        data_updates={
                            CONF_ADDRESS: new_address,
                            CONF_NAME: name,
                            CONF_MODEL: model.value,
                            CONF_FIRMWARE: firmware.raw,
                        },
                    )

        select_options: list[SelectOptionDict] = []
        seen_addresses: set[str] = set()
        for info in bluetooth.async_discovered_service_info(
            self.hass,
            connectable=True,
        ):
            if not _is_twinstar_service_info(info):
                continue
            addr = info.address.upper()
            formatted = dr.format_mac(addr)
            existing = self.hass.config_entries.async_entry_for_domain_unique_id(
                DOMAIN,
                formatted,
            )
            if existing is not None and existing.entry_id != reconfigure_entry.entry_id:
                continue
            seen_addresses.add(addr)
            select_options.append(
                SelectOptionDict(value=addr, label=f"{info.name} ({addr})")
            )

        if current_address not in seen_addresses:
            current_name = str(
                reconfigure_entry.data.get(CONF_NAME, reconfigure_entry.title)
            )
            select_options.insert(
                0,
                SelectOptionDict(
                    value=current_address,
                    label=f"{current_name} ({current_address})",
                ),
            )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_ADDRESS,
                        default=current_address,
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=select_options,
                            custom_value=True,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
            errors=errors,
        )


class TwinstarOptionsFlow(OptionsFlowWithReload):
    """Handle Twinstar LightControl options with automatic entry reload."""

    async def async_step_init(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Manage model override, polling interval, and idle disconnect timeout."""
        if user_input is not None:
            return self.async_create_entry(
                data={
                    CONF_MODEL_OVERRIDE: str(user_input[CONF_MODEL_OVERRIDE]),
                    CONF_POLL_INTERVAL: int(user_input[CONF_POLL_INTERVAL]),
                    CONF_IDLE_DISCONNECT: int(user_input[CONF_IDLE_DISCONNECT]),
                }
            )

        model_options = [MODEL_OVERRIDE_AUTO, *(pt.value for pt in ProductType)]
        current_model_override = self.config_entry.options.get(
            CONF_MODEL_OVERRIDE,
            MODEL_OVERRIDE_AUTO,
        )
        current_poll_interval = int(
            self.config_entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)
        )
        current_idle_disconnect = int(
            self.config_entry.options.get(
                CONF_IDLE_DISCONNECT,
                DEFAULT_IDLE_DISCONNECT,
            )
        )

        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_MODEL_OVERRIDE,
                        default=current_model_override,
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=model_options,
                            mode=SelectSelectorMode.DROPDOWN,
                            translation_key="model_override",
                        )
                    ),
                    probatio.Required(
                        CONF_POLL_INTERVAL,
                        default=current_poll_interval,
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_POLL_INTERVAL,
                            max=MAX_POLL_INTERVAL,
                            step=1,
                            mode=NumberSelectorMode.BOX,
                            unit_of_measurement="min",
                        )
                    ),
                    probatio.Required(
                        CONF_IDLE_DISCONNECT,
                        default=current_idle_disconnect,
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_IDLE_DISCONNECT,
                            max=MAX_IDLE_DISCONNECT,
                            step=1,
                            mode=NumberSelectorMode.BOX,
                            unit_of_measurement="s",
                        )
                    ),
                }
            ),
        )
