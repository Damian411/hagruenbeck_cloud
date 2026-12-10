"""Constants for the Grünbeck Cloud integration."""
from datetime import timedelta
from typing import Final

import voluptuous as vol

DOMAIN: Final = "gruenbeck_cloud"
NAME: Final = "Grünbeck Cloud"
COORDINATOR: Final = "coordinator"
MANUFACTURER: Final = "Grünbeck Wasseraufbereitung GmbH"

# Configuration parameter
CONF_DEVICE_ID: Final = "device_id"
CONF_HTTP_ONLY: Final = "http_only"
CONF_POLL_MINUTES: Final = "poll_minutes"
DEFAULT_HTTP_POLL_MINUTES: Final = 15
POLL_MINUTES: Final = (5, 6, 10, 15, 30, 60)


def resolve_poll_minutes(value: object, *, http_only: bool) -> int:
    """Return a supported interval or the default for the selected mode."""
    if str(value) in {str(minutes) for minutes in POLL_MINUTES}:
        return int(str(value))
    return DEFAULT_HTTP_POLL_MINUTES if http_only else 6


# Polling update interval
UPDATE_INTERVAL: Final = timedelta(seconds=360)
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
        vol.Required(SERVICE_PARAM_VALUE): vol.Any(str, int),
    }
)
SERVICE_GET_SALT_MEASUREMENTS: Final = "get_device_salt_measurements"
SERVICE_GET_WATER_MEASUREMENTS: Final = "get_device_water_measurements"
SERVICE_REGENERATE: Final = "regenerate"

CONF_ALARM_NOTIFICATIONS: Final = "alarm_notifications"
