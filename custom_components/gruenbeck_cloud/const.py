"""Constants for the Grünbeck Cloud integration."""
from datetime import timedelta
from typing import Final

import voluptuous as vol

DOMAIN: Final = "gruenbeck_cloud"
NAME: Final = "Grünbeck Cloud"
COORDINATOR: Final = "coordinator"
MANUFACTURER: Final = "Grünbeck Wasseraufbereitung GmbH"

WEEKDAYS: Final = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)

# Configuration parameter
CONF_DEVICE_ID: Final = "device_id"
# Retain the stored key for the renamed HTTP + Realtime mode.
CONF_HTTP_ONLY: Final = "http_only"
CONF_POLL_MINUTES: Final = "poll_minutes"
# Legacy option: retained in stored settings, no longer controls cleanup.
CONF_REALTIME_OFF_PROBE: Final = "realtime_off_probe"
DEFAULT_POLL_MINUTES: Final = 30
MIN_POLL_MINUTES: Final = 6
MAX_POLL_MINUTES: Final = 1440


def parse_poll_minutes(value: object) -> int | None:
    """Return a valid whole-minute interval, including legacy string values."""
    if isinstance(value, str):
        try:
            value = int(value)
        except ValueError:
            return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, int) and MIN_POLL_MINUTES <= value <= MAX_POLL_MINUTES:
        return value
    return None


def resolve_poll_minutes(value: object) -> int:
    """Return a supported interval or the 30-minute default."""
    return parse_poll_minutes(value) or DEFAULT_POLL_MINUTES


# Polling update interval
UPDATE_INTERVAL: Final = timedelta(minutes=DEFAULT_POLL_MINUTES)
UPDATE_INTERVAL_RETRY: Final = timedelta(seconds=60)

# Device alerts
ERROR_CODE_SALT_SUPPLY_LOW: Final = 26
EVENT_DEVICE_ALERT: Final = f"{DOMAIN}_device_alert"
EVENT_TYPE_DEVICE_ALERT: Final = "device_alert"

# Custom Unit of Measurement
UNIT_OF_DH: Final = "°dH"
UNIT_OF_MA_MIN: Final = "mAmin"
UNIT_OF_L_IMP: Final = "l/Imp"
UNIT_OF_M3_X_DH: Final = "m³x°dH"
UNIT_OF_L_HOUR: Final = "l/h"

# Services
SERVICE_UPDATE_DEVICE_PARAMETERS: Final = "change_settings"
SERVICE_PARAM_PARAMETER: Final = "parameter"
SERVICE_PARAM_VALUE: Final = "value"
SERVICE_UPDATE_DEVICE_PARAMETERS_SCHEMA = vol.Schema(
    {
        vol.Required(SERVICE_PARAM_PARAMETER): str,
        vol.Required(SERVICE_PARAM_VALUE): vol.Any(str, bool, int, float),
    }
)
SERVICE_GET_SALT_MEASUREMENTS: Final = "get_device_salt_measurements"
SERVICE_GET_WATER_MEASUREMENTS: Final = "get_device_water_measurements"
SERVICE_REGENERATE: Final = "regenerate"
SERVICE_ACTIVATE_BOOST_MODE: Final = "activate_boost_mode"

CONF_ALARM_NOTIFICATIONS: Final = "alarm_notifications"
