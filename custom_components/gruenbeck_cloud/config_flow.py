"""Config flow for Grünbeck Cloud integration."""
from __future__ import annotations

import logging
from typing import Any

from aiohttp import ClientError
from marshmallow import ValidationError
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.selector import (
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelectorMode,
    selector,
)

from .api.exceptions import ApiError, AuthenticationError, RequestTimeoutError
from .api.models import Device
from .api_debug import API_LOGGER
from .auth_diagnostics import DiagnosticGruenbeckCloud as PyGruenbeckCloud
from .const import (
    CONF_DEVICE_ID,
    CONF_HTTP_ONLY,
    CONF_POLL_MINUTES,
    DOMAIN,
    MAX_POLL_MINUTES,
    MIN_POLL_MINUTES,
    parse_poll_minutes,
    resolve_poll_minutes,
)

_LOGGER = logging.getLogger(__name__)

DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
    }
)


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Grünbeck Cloud."""

    VERSION = 1
    config_data: dict[str, Any] = {}
    devices: list[Device] = []
    _reauth_entry: config_entries.ConfigEntry | None = None

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Return options for the configured device."""
        return GruenbeckOptionsFlow(config_entry)

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                self.devices = await self.get_devices(user_input)
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except CannotConnectTimeout:
                errors["base"] = "cannot_connect_timeout"
            except NoDevicesFound:
                errors["base"] = "no_devices"
            except Exception as err:  # pylint: disable=broad-except
                _LOGGER.warning(
                    "Unexpected configuration error: %s", type(err).__name__
                )
                errors["base"] = "unknown"
            else:
                self.config_data = user_input
                if len(self.devices) > 1:
                    return await self.async_step_select_device()

                return await self._async_create_device_entry(self.devices[0])

        return self.async_show_form(
            step_id="user", data_schema=DATA_SCHEMA, errors=errors
        )

    async def async_step_select_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the device selection."""
        errors: dict[str, str] = {}
        if user_input is not None:
            device = self.devices[int(user_input[CONF_DEVICE_ID])]
            return await self._async_create_device_entry(device)

        device_options: list[SelectOptionDict] = []
        for i, device in enumerate(self.devices):
            device_options.append(
                SelectOptionDict(
                    value=str(i),
                    label=device.id,
                )
            )

        data_schema = {
            vol.Required(CONF_DEVICE_ID): selector(
                {
                    "select": {
                        "options": device_options,
                        "mode": SelectSelectorMode.DROPDOWN,
                        "sort": True,
                    }
                }
            )
        }

        return self.async_show_form(
            step_id="select_device",
            data_schema=vol.Schema(data_schema),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        """Handle reauthentication."""
        self._reauth_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm reauthentication with new credentials."""
        errors: dict[str, str] = {}

        if user_input is not None and self._reauth_entry is not None:
            data = {
                CONF_USERNAME: user_input[CONF_USERNAME],
                CONF_PASSWORD: user_input[CONF_PASSWORD],
                CONF_DEVICE_ID: self._reauth_entry.data[CONF_DEVICE_ID],
            }
            try:
                devices = await self.get_devices(data)
                if not any(device.id == data[CONF_DEVICE_ID] for device in devices):
                    raise ReauthDeviceNotFound
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except CannotConnectTimeout:
                errors["base"] = "cannot_connect_timeout"
            except (NoDevicesFound, ReauthDeviceNotFound):
                errors["base"] = "reauth_device_not_found"
            except Exception as err:  # pylint: disable=broad-except
                _LOGGER.warning(
                    "Unexpected reauthentication error: %s", type(err).__name__
                )
                errors["base"] = "unknown"
            else:
                entry = self._reauth_entry
                credentials = {
                    CONF_USERNAME: user_input[CONF_USERNAME],
                    CONF_PASSWORD: user_input[CONF_PASSWORD],
                }
                # A changed entry fires its existing reload listener. Do not
                # schedule a second reload; unchanged or unloaded entries still
                # need an explicit reload after successful authentication.
                reload_from_listener = bool(entry.update_listeners) and any(
                    entry.data.get(key) != value for key, value in credentials.items()
                )
                result = self.async_update_and_abort(entry, data_updates=credentials)
                if not reload_from_listener:
                    self.hass.config_entries.async_schedule_reload(entry.entry_id)
                return result

        username = ""
        if self._reauth_entry is not None:
            username = self._reauth_entry.data.get(CONF_USERNAME, "")

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_USERNAME, default=username): str,
                    vol.Required(CONF_PASSWORD): str,
                }
            ),
            errors=errors,
        )

    async def _async_create_device_entry(self, device: Device) -> ConfigFlowResult:
        """Create a config entry for the selected device."""
        await self.async_set_unique_id(device.serial_number)
        self._abort_if_unique_id_configured()

        config_data = {**self.config_data, CONF_DEVICE_ID: device.id}
        series = str(device.series).strip().lower().replace(":", ".")
        if series in {"softliq.se", "softliq.me", "softliq.lb"} and not (
            self.hass.config_entries.async_entries(DOMAIN)
        ):
            return self.async_create_entry(
                title=device.id, data=config_data, options={CONF_HTTP_ONLY: True}
            )
        return self.async_create_entry(title=device.id, data=config_data)

    async def get_devices(self, data: dict[str, Any]) -> list[Device]:
        """Validate the user input if we are able to connect."""
        try:
            api = PyGruenbeckCloud(
                username=data[CONF_USERNAME],
                password=data[CONF_PASSWORD],
            )
            api.logger = API_LOGGER

            completed = False
            try:
                await api.login()

                devices = await api.get_devices()
                _LOGGER.debug("Got %d Devices", len(devices))
                if not devices:
                    msg = "Unable to find devices"
                    raise NoDevicesFound(msg)
                completed = True
                return devices
            finally:
                try:
                    await api.close()
                except Exception as err:  # pylint: disable=broad-except
                    # Preserve the original failure or cancellation. A failed
                    # cleanup after success must not create a config entry.
                    _LOGGER.warning(
                        "Discovery client cleanup failed: %s", type(err).__name__
                    )
                    if completed:
                        raise CannotConnect from None

        except (TimeoutError, RequestTimeoutError) as err:
            _LOGGER.warning("Discovery timed out: %s", type(err).__name__)
            raise CannotConnectTimeout from None
        except AuthenticationError:
            raise InvalidAuth from None
        except (
            ClientError,
            ConnectionError,
            IndexError,
            KeyError,
            ApiError,
            ValidationError,
            ValueError,
        ) as err:
            _LOGGER.warning("Discovery failed: %s", type(err).__name__)
            raise CannotConnect from None


class GruenbeckOptionsFlow(config_entries.OptionsFlow):
    """Configure polling for any device series without replacing existing options."""

    def __init__(self, entry: config_entries.ConfigEntry) -> None:
        """Keep the entry without assigning the HA config_entry property."""
        self._entry = entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Expose communication options for every configured device."""
        errors: dict[str, str] = {}
        if user_input is not None:
            minutes = parse_poll_minutes(user_input.get(CONF_POLL_MINUTES))
            if minutes is not None:
                options = {**self._entry.options, **user_input}
                options[CONF_POLL_MINUTES] = minutes
                options[CONF_HTTP_ONLY] = (
                    options.pop("communication_mode") == "http_only"
                )
                return self.async_create_entry(title="", data=options)
            errors[CONF_POLL_MINUTES] = "invalid_poll_minutes"
        selected = resolve_poll_minutes(self._entry.options.get(CONF_POLL_MINUTES))
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "communication_mode",
                        default=(
                            "http_only"
                            if self._entry.options.get(CONF_HTTP_ONLY, False)
                            else "websocket"
                        ),
                    ): selector(
                        {
                            "select": {
                                "options": ["websocket", "http_only"],
                                "mode": SelectSelectorMode.LIST,
                                "translation_key": "communication_mode",
                            }
                        }
                    ),
                    vol.Required(
                        CONF_POLL_MINUTES,
                        default=selected,
                    ): selector(
                        {
                            "number": {
                                "min": MIN_POLL_MINUTES,
                                "max": MAX_POLL_MINUTES,
                                "step": 1,
                                "mode": NumberSelectorMode.BOX,
                                "unit_of_measurement": "min",
                            }
                        }
                    ),
                }
            ),
            errors=errors,
        )


class CannotConnect(HomeAssistantError):
    """Error to indicate we cannot connect."""


class CannotConnectTimeout(HomeAssistantError):
    """Error to indicate we cannot connect due to timeout."""


class InvalidAuth(HomeAssistantError):
    """Error to indicate invalid authentication."""


class NoDevicesFound(HomeAssistantError):
    """Error when no devices where found."""


class ReauthDeviceNotFound(HomeAssistantError):
    """The configured device is missing from the account."""
