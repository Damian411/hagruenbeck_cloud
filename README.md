# Grünbeck Cloud for Home Assistant

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)
[![GitHub release](https://img.shields.io/github/release/Damian411/hagruenbeck_cloud)](https://github.com/Damian411/hagruenbeck_cloud/releases)
![License](https://img.shields.io/github/license/Damian411/hagruenbeck_cloud)


Custom integration for Grünbeck Cloud water softeners in [Home Assistant](https://www.home-assistant.io/). This fork is maintained by [Damian411](https://github.com/Damian411) and is based on [p0l0/hagruenbeck_cloud](https://github.com/p0l0/hagruenbeck_cloud). See the [fork releases](https://github.com/Damian411/hagruenbeck_cloud/releases) for installable versions.

**This integration will set up the following entities.**

**Breaking change:** The scheduled regeneration sensor replaces the former `next_regeneration` entity with a new unique ID. Update automations, templates and dashboards that reference the previous entity; there is no automatic migration.

| Platform                                                    | Description                                                                                                                                                  | Enabled by default |
|-------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------------------------------------------------|--------------------|
| __Binary sensor__                                           |                                                                                                                                                              ||
| `binary_sensor.<device_name>_has_error`                     | Binary sensor showing if we have an error or not<br /><br />The `errors` attribute contains error history                                                    | :white_check_mark: |
| `binary_sensor.<device_name>_has_warning` | On while there is an unresolved warning. The `warnings` attribute lists open warnings. | :white_check_mark: |
| `binary_sensor.<device_name>_salt_supply_low` | On while the device reports an unresolved low-salt alert (error code `26`). | :white_check_mark: |
| __Event__ | | |
| `event.<device_name>_device_alert` | Timestamp and details of the latest newly detected unresolved alert. | :white_check_mark: |
| __Sensor__                                                  |                                                                                                                                                              ||
| `sensor.<device_name>_scheduled_regeneration` | Scheduled regeneration timestamp; may be in the past. | :white_check_mark: |
| `sensor.<device_name>_next_service`                         | Sensor showing how many days left until next service                                                                                                         | :no_entry_sign: |
| `sensor.<device_name>_raw_water`                            | Sensor showing configured raw water value                                                                                                                    | :white_check_mark: |
| `sensor.<device_name>_regeneration_counter`                 | Sensor showing current regeneration counter                                                                                                                  | :white_check_mark: |
| `sensor.<device_name>_current_flow_rate` | Current flow in m³/h. Supports long-term statistics when enabled. | :no_entry_sign: |
| `sensor.<device_name>_current_flow_rate_2` | Current flow for exchanger 2 in m³/h. Supports long-term statistics when enabled. | :no_entry_sign: |
| `sensor.<device_name>_last_service`                         | Sensor showing when last service was                                                                                                                         | :white_check_mark: |
| `sensor.<device_name>_regeneration_remaining_time`          | Sensor showing the remaining amount / time of current regeneration step”                                                                                     | :no_entry_sign: |
| `sensor.<device_name>_regeneration_step`                    | Sensor showing the current regeneration step                                                                                                                 | :white_check_mark: |
| `sensor.<device_name>_remaining_capacity_percentage`        | Sensor showing remaining salt capacity in %                                                                                                                  | :white_check_mark: |
| `sensor.<device_name>_remaining_capacity_percentage_2`      | Sensor showing remaining salt capacity for Exchanger 2 in %                                                                                                  | :no_entry_sign:    |
| `sensor.<device_name>_remaining_capacity_volume` | Remaining capacity of exchanger 1 in L. | :white_check_mark: |
| `sensor.<device_name>_remaining_capacity_volume_2` | Remaining capacity of exchanger 2 in L. | :no_entry_sign: |
| `sensor.<device_name>_salt_consumption` | Cumulative salt consumption in kg. The `daily_usage` attribute contains up to seven most recent reported days of salt usage in g. | :white_check_mark: |
| `sensor.<device_name>_salt_consumption_today` | Salt used today in grams. | :white_check_mark: |
| `sensor.<device_name>_salt_consumption_yesterday` | Salt used yesterday in grams. | :white_check_mark: |
| `sensor.<device_name>_soft_water_quantity_today` | Soft water usage today in litres. | :white_check_mark: |
| `sensor.<device_name>_soft_water_quantity_yesterday` | Soft water usage yesterday in litres. | :white_check_mark: |
| `sensor.<device_name>_salt_range` | Estimated days until salt is empty. Some models return a placeholder or a boolean. | :no_entry_sign: |
| `sensor.<device_name>_soft_water`                           | Sensor showing the configured soft water value                                                                                                               | :white_check_mark: |
| `sensor.<device_name>_soft_water_quantity` | Cumulative soft water consumption in m³. The `daily_usage` attribute contains up to seven most recent reported days of water usage in L. | :white_check_mark: |
| `sensor.<device_name>_soft_water_quantity_2` | Cumulative soft water consumption of exchanger 2 in m³. | :no_entry_sign: |
| `sensor.<device_name>_startup`                              | Sensor showing start-up date                                                                                                                                 | :white_check_mark: |
| `sensor.<device_name>_actual_value_soft_water_hardness`     | Sensor showing the actual value for soft water hardness                                                                                                      | :no_entry_sign:    |
| `sensor.<device_name>_blending_flow_rate`                   | Sensor showing the blending flow rate                                                                                                                        | :no_entry_sign:    |
| `sensor.<device_name>_capacity_figure`                      | Sensor showing the capacity figure                                                                                                                           | :no_entry_sign:    |
| `sensor.<device_name>_current_chlorine`                     | Sensor showing the current chlorine                                                                                                                          | :no_entry_sign:    |
| `sensor.<device_name>_exchanger_peak_value`                 | Sensor showing the Exchanger peak value                                                                                                                      | :no_entry_sign:    |
| `sensor.<device_name>_exchanger_peak_value_2`               | Sensor showing the peak value for Exchanger 2                                                                                                                | :no_entry_sign:    |
| `sensor.<device_name>_exhausted_percentage`                 | Sensor showing the adsorber exhaustion in %                                                                                                                  | :no_entry_sign:    |
| `sensor.<device_name>_flow_rate_peak_value`                 | Sensor showing the flow rate peak value                                                                                                                      | :no_entry_sign:    |
| `sensor.<device_name>_last_regeneration_exchanger`          | Sensor showing the time of last regeneration for the Exchanger                                                                                               | :no_entry_sign:    |
| `sensor.<device_name>_last_regeneration_exchanger_2`        | Sensor showing the time of last regeneration for the Exchanger 2                                                                                             | :no_entry_sign:    |
| `sensor.<device_name>_make_up_water_volume`                 | Sensor showing the make-up water volume                                                                                                                      | :no_entry_sign:    |
| `sensor.<device_name>_regeneration_flow_rate_exchanger`     | Sensor showing the regeneration flow rate for Exchanger                                                                                                      | :no_entry_sign:    |
| `sensor.<device_name>_regeneration_flow_rate_exchanger_2`   | Sensor showing the regeneration flow rate for Exchanger 2                                                                                                    | :no_entry_sign:    |
| `sensor.<device_name>_remaining_amount_of_water`            | Sensor showing the adsorber remaining amount of water                                                                                                        | :no_entry_sign:    |
| `sensor.<device_name>_step_indication_regeneration_valve`   | Sensor showing the step indication regeneration for valve 1                                                                                                  | :no_entry_sign:    |
| `sensor.<device_name>_step_indication_regeneration_valve_2` | Sensor showing the step indication regeneration for valve 2                                                                                                  | :no_entry_sign:    |
| __Switch__                                                  |                                                                                                                                                              ||
| `switch.<device_name>_buzzer`                               | Activate/Deactivate audio signal on error                                                                                                                    | :white_check_mark: |
| `switch.<device_name>_dlst`                                 | Activate/Deactivate daylight saving time                                                                                                                     | :white_check_mark: |
| `switch.<device_name>_email_notification`                   | Activate/Deactivate Email Notifications                                                                                                                      | :white_check_mark: |
| `switch.<device_name>_push_notification`                    | Activate/Deactivate Push Notifications                                                                                                                       | :white_check_mark: |
| `switch.<device_name>_alarm_notifications` | Enables local persistent alarm notifications in Home Assistant. The switch is available by default and starts off. | :white_check_mark: |
| `switch.<device_name>_disinfection_monitoring`              | Activate/Deactivate disinfection monitoring<br /><br />__API returns an 500 error when trying to change__                                                    | :no_entry_sign:    |
| `switch.<device_name>_fault_signal_contact`                 | Activate/Deactivate function fault signal contact<br /><br />__API returns an 500 error when trying to change__                                              | :no_entry_sign:    |
| `switch.<device_name>_knx`                                  | Activate/Deactivate KNX connection<br /><br />__API returns an 500 error when trying to change__                                                             | :no_entry_sign:    |
| `switch.<device_name>_led_ring_flash_on_signal`             | Activate/Deactivate illuminated LED ring flashes for pre-alarm salt supply                                                                                   | :no_entry_sign:    |
| `switch.<device_name>_nominal_flow_monitoring`              | Activate/Deactivate monitoring of nominal flow<br /><br />__API returns an 500 error when trying to change__                                                 | :no_entry_sign:    |
| `switch.<device_name>_ntp_sync`                             | Activate/Deactivate getting date/time automatically (NTP)<br /><br />__API returns an 500 error when trying to change__                                      | :no_entry_sign:    |
| __Text__                                                    |                                                                                                                                                              ||
| `text.<device_name>_installer_email`                        | Set the Installer Email<br /><br />__API returns an 500 error when trying to change__                                                                        | :no_entry_sign:    |
| `text.<device_name>_installer_name`                         | Set the Installer Name<br /><br />__API returns an 500 error when trying to change__                                                                         | :no_entry_sign:    |
| `text.<device_name>_installer_phone`                        | Set the Installer Phone<br /><br />__API returns an 500 error when trying to change__                                                                        | :no_entry_sign:    |
| __Time__                                                    |                                                                                                                                                              ||
| `time.<device_name>_regeneration_time_monday_1`             | Set Regeneration Time Monday slot #1                                                                                                                         | :white_check_mark: |
| `time.<device_name>_regeneration_time_monday_2`             | Set Regeneration Time Monday slot #2                                                                                                                         | :white_check_mark: |
| `time.<device_name>_regeneration_time_monday_3`             | Set Regeneration Time Monday slot #3                                                                                                                         | :white_check_mark: |
| `time.<device_name>_regeneration_time_tuesday_1`            | Set Regeneration Time Tuesday slot #1                                                                                                                        | :white_check_mark: |
| `time.<device_name>_regeneration_time_tuesday_2`            | Set Regeneration Time Tuesday slot #2                                                                                                                        | :white_check_mark: |
| `time.<device_name>_regeneration_time_tuesday_3`            | Set Regeneration Time Tuesday slot #3                                                                                                                        | :white_check_mark: |
| `time.<device_name>_regeneration_time_wednesday_1`          | Set Regeneration Time Wednesday slot #1                                                                                                                      | :white_check_mark: |
| `time.<device_name>_regeneration_time_wednesday_2`          | Set Regeneration Time Wednesday slot #2                                                                                                                      | :white_check_mark: |
| `time.<device_name>_regeneration_time_wednesday_3`          | Set Regeneration Time Wednesday slot #3                                                                                                                      | :white_check_mark: |
| `time.<device_name>_regeneration_time_thursday_1`           | Set Regeneration Time Thursday slot #1                                                                                                                       | :white_check_mark: |
| `time.<device_name>_regeneration_time_thursday_2`           | Set Regeneration Time Thursday slot #2                                                                                                                       | :white_check_mark: |
| `time.<device_name>_regeneration_time_thursday_3`           | Set Regeneration Time Thursday slot #3                                                                                                                       | :white_check_mark: |
| `time.<device_name>_regeneration_time_friday_1`             | Set regeneration Time Friday slot #1                                                                                                                         | :white_check_mark: |
| `time.<device_name>_regeneration_time_friday_2`             | Set Regeneration Time Friday slot #2                                                                                                                         | :white_check_mark: |
| `time.<device_name>_regeneration_time_friday_3`             | Set Regeneration Time Friday slot #3                                                                                                                         | :white_check_mark: |
| `time.<device_name>_regeneration_time_saturday_1`           | Set Regeneration Time Saturday slot #1                                                                                                                       | :white_check_mark: |
| `time.<device_name>_regeneration_time_saturday_2`           | Set Regeneration Time Saturday slot #2                                                                                                                       | :white_check_mark: |
| `time.<device_name>_regeneration_time_saturday_3`           | Set Regeneration Time Saturday slot #3                                                                                                                       | :white_check_mark: |
| `time.<device_name>_regeneration_time_sunday_1`             | Set Regeneration Time Sunday slot #1                                                                                                                         | :white_check_mark: |
| `time.<device_name>_regeneration_time_sunday_2`             | Set Regeneration Time Sunday slot #2                                                                                                                         | :white_check_mark: |
| `time.<device_name>_regeneration_time_sunday_3`             | Set Regeneration Time Sunday slot #3                                                                                                                         | :white_check_mark: |
| __Number__                                                  |                                                                                                                                                              ||
| `number.<device_name>_raw_water_hardness`                   | Set the raw water hardness in °dH                                                                                                                            | :white_check_mark: |
| `number.<device_name>_soft_water_hardness`                  | Set the soft water hardness in °dH                                                                                                                           | :white_check_mark: |
| `number.<device_name>_backwash`                             | Set the backwash value in liter<br /><br />__API returns an 500 error when trying to change__                                                                | :no_entry_sign:    |
| `number.<device_name>_blending_water_meter_pulse_rate`      | Set the blending water meter pulse rate in l/Imp<br /><br />__API returns an 500 error when trying to change__                                               | :no_entry_sign:    |
| `number.<device_name>_capacity_figure_monday`               | Set the capacity figure value for Monday in m³x°dH<br /><br />__API returns an 500 error when trying to change__                                             | :no_entry_sign:    |
| `number.<device_name>_capacity_figure_tuesday`              | Set the capacity figure value for Tuesday in m³x°dH<br /><br />__API returns an 500 error when trying to change__                                            | :no_entry_sign:    |
| `number.<device_name>_capacity_figure_wednesday`            | Set the capacity figure value for Wednesday in m³x°dH<br /><br />__API returns an 500 error when trying to change__                                          | :no_entry_sign:    |
| `number.<device_name>_capacity_figure_thursday`             | Set the capacity figure value for Thursday in m³x°dH<br /><br />__API returns an 500 error when trying to change__                                           | :no_entry_sign:    |
| `number.<device_name>_capacity_figure_friday`               | Set the capacity figure value for Friday in m³x°dH<br /><br />__API returns an 500 error when trying to change__                                             | :no_entry_sign:    |
| `number.<device_name>_capacity_figure_saturday`             | Set the capacity figure value for Saturday in m³x°dH<br /><br />__API returns an 500 error when trying to change__                                           | :no_entry_sign:    |
| `number.<device_name>_capacity_figure_sunday`               | Set the capacity figure value for Sunday in m³x°dH<br /><br />__API returns an 500 error when trying to change__                                             | :no_entry_sign:    |
| `number.<device_name>_charge`                               | Set the charge value in mAmin<br /><br />__API returns an 500 error when trying to change__                                                                  | :no_entry_sign:    |
| `number.<device_name>_current_setpoint`                     | Set the current setpoint value in mA<br /><br />__API returns an 500 error when trying to change__                                                           | :no_entry_sign:    |
| `number.<device_name>_end_frequency_blending_valve`         | Set the end frequency blending valve value in Hz<br /><br />__API returns an 500 error when trying to change__                                               | :no_entry_sign:    |
| `number.<device_name>_end_frequency_regeneration_valve`     | Set the end frequency regeneration valve value in Hz<br /><br />__API returns an 500 error when trying to change__                                           | :no_entry_sign:    |
| `number.<device_name>_end_frequency_regeneration_valve_2`   | Set the end frequency regeneration value for valve 2 in Hz<br /><br />__API returns an 500 error when trying to change__                                     | :no_entry_sign:    |
| `number.<device_name>_interval_forced_regeneration`         | Set the interval of forced regeneration in days<br /><br />__API returns an 500 error when trying to change__                                                | :no_entry_sign:    |
| `number.<device_name>_led_ring_brightness`                  | Set the LED ring Brightness in %                                                                                                                             | :no_entry_sign:    |
| `number.<device_name>_longest_switch_on_time_chlorine_cell` | Set the longest switch-on time chlorine cell value in minutes<br /><br />__API returns an 500 error when trying to change__                                  | :no_entry_sign:    |
| `number.<device_name>_maintenance_interval`                 | Set the maintenance interval in days<br /><br />__API returns an 500 error when trying to change__                                                           | :no_entry_sign:    |
| `number.<device_name>_minimum_filling_volume_largest_cap`   | Set the minimum filling volume for largest cap in liter<br /><br />__API returns an 500 error when trying to change__                                        | :no_entry_sign:    |
| `number.<device_name>_maximum_filling_volume_largest_cap`   | Set the maximum filling volume for largest cap in liter<br /><br />__API returns an 500 error when trying to change__                                        | :no_entry_sign:    |
| `number.<device_name>_minimum_filling_volume_smallest_cap`  | Set the minimum filling volume for smallest cap in liter<br /><br />__API returns an 500 error when trying to change__                                       | :no_entry_sign:    |
| `number.<device_name>_maximum_filling_volume_smallest_cap`  | Set the maximum filling volume for smallest cap in liter<br /><br />__API returns an 500 error when trying to change__                                       | :no_entry_sign:    |
| `number.<device_name>_maximum_remaining_time_regeneration`  | Set the maximum remaining time regeneration in minutes<br /><br />__API returns an 500 error when trying to change__                                         | :no_entry_sign:    |
| `number.<device_name>_nominal_flow_rate`                    | Set the nominal flow rate value in m³/h<br /><br />__API returns an 500 error when trying to change__                                                        | :no_entry_sign:    |
| `number.<device_name>_regeneration_monitoring_time`         | Set the regeneration monitoring time in minutes<br /><br />__API returns an 500 error when trying to change__                                                | :no_entry_sign:    |
| `number.<device_name>_regeneration_water_meter_pulse_rate`  | Set the regeneration water meter pulse rate in l/Imp<br /><br />__API returns an 500 error when trying to change__                                           | :no_entry_sign:    |
| `number.<device_name>_residual_capacity_limit`              | Set the residual capacity limit value in %<br /><br />__API returns an 500 error when trying to change__                                                     | :no_entry_sign:    |
| `number.<device_name>_salting_monitoring_time`              | Set the salting monitoring time in minutes<br /><br />__API returns an 500 error when trying to change__                                                     | :no_entry_sign:    |
| `number.<device_name>_slow_rinse`                           | Set the slow rinse value in minutes<br /><br />__API returns an 500 error when trying to change__                                                            | :no_entry_sign:    |
| `number.<device_name>_soft_water_meter_pulse_rate`          | Set the soft water meter pulse rate in l/Imp<br /><br />__API returns an 500 error when trying to change__                                                   | :no_entry_sign:    |
| `number.<device_name>_treatment_volume`                     | Set the treatment volume in m³<br /><br />__API returns an 500 error when trying to change__                                                                 | :no_entry_sign:    |
| `number.<device_name>_washing_out`                          | Set the washing out value in liter<br /><br />__API returns an 500 error when trying to change__                                                             | :no_entry_sign:    |
| __Select__                                                  |                                                                                                                                                              ||
| `select.<device_name>_mode`                                 | Select sensor to change the operation mode                                                                                                                   | :white_check_mark: |
| `select.<device_name>_regeneration_mode`                    | Select sensor to change the regeneration mode                                                                                                                | :white_check_mark: |
| `select.<device_name>_water_hardness_unit`                  | Select sensor to change the water hardness unit                                                                                                              | :white_check_mark: |
| `select.<device_name>_language`                             | Select sensor to change the interface language<br /><br />__API returns an 500 error when trying to change__                                                 | :no_entry_sign:    |
| `select.<device_name>_led_ring_mode`                        | Select sensor to change the LED Ring Mode                                                                                                                    | :no_entry_sign:    |
| `select.<device_name>_mode_individual_monday`               | Select sensor to change the individual operation mode for Monday                                                                                             | :no_entry_sign:    |
| `select.<device_name>_mode_individual_tuesday`              | Select sensor to change the individual operation mode for Tuesday                                                                                            | :no_entry_sign:    |
| `select.<device_name>_mode_individual_wednesday`            | Select sensor to change the individual operation mode for Wednesday                                                                                          | :no_entry_sign:    |
| `select.<device_name>_mode_individual_thursday`             | Select sensor to change the individual operation mode for Thursday                                                                                           | :no_entry_sign:    |
| `select.<device_name>_mode_individual_friday`               | Select sensor to change the individual operation mode for Friday                                                                                             | :no_entry_sign:    |
| `select.<device_name>_mode_individual_saturday`             | Select sensor to change the individual operation mode for Saturday                                                                                           | :no_entry_sign:    |
| `select.<device_name>_mode_individual_sunday`               | Select sensor to change the individual operation mode for Sunday                                                                                             | :no_entry_sign:    |

 > [!NOTE]
 > The entity IDs in the table are examples. Actual IDs depend on the device name, language and entity registry. The defaults apply to newly created entities.
 
 > [!CAUTION]
 > Unfortunately some parameters can not be changed via API, it always returns an HTTP Error 500 with the error of type ‘unexpectedException’

**This integration provides following services.**

| Service                       | Description                                                           | Fields                                                                                                                                                                                                                      |
|-------------------------------|-----------------------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| change_settings               | Changes the setting for the water softener.                           | `parameter`: The name of the parameter, check [pygruenbeck_cloud](https://github.com/p0l0/pygruenbeck_cloud?tab=readme-ov-file#available-configuration-parameter) for available parameter.<br/>`value`: New value to be set<br/>`device_id`: Optional device ID |
| get_device_salt_measurements  | Returns a list with the salt measurement for each day, since startup  | `device_id`: Optional device ID                                                                                                                                                                                                                        |
| get_device_water_measurements | Returns a list with the water measurement for each day, since startup | `device_id`: Optional device ID                                                                                                                                                                                                                        |
| regenerate                    | Starts a manual regeneration                                          | `device_id`: Optional device ID                                                                                                                                                                                                                        |
| activate_boost_mode           | Activates boost mode on softliQ:SE and ME devices                      | `device_id`: Optional device ID |

All five services accept an optional Home Assistant device registry ID
(`device_id`, not the serial number or cloud ID). Select the Grünbeck device
in the action editor or pass its ID under `data` in YAML. For example:

```yaml
action: gruenbeck_cloud.regenerate
data:
  device_id: "<Home Assistant device registry ID>"
```

The boost action sends one explicit cloud command without starting a poll.
Support for SE and ME is based on the app; the physical effect requires device validation.

With exactly one configured Grünbeck entry, omitting `device_id` remains
supported. If multiple entries are configured (even if some are disabled,
unloaded or temporarily unavailable), select exactly one device explicitly.
Multiple, unknown, disabled, unavailable or ambiguous targets are rejected
before any cloud request. Entity, area, floor and label targets are not
supported. History actions still return the same response format for the
selected device.

For `change_settings`, use the Python parameter name (for example `buzzer`).
Boolean settings accept native booleans, 0/1, or the strings
`true/false`, `on/off`, `yes/no` and `1/0` (case-insensitive).
Integer settings require whole numbers, decimal settings require finite
numbers, and time settings use `HH:MM`. Use `--:--` to clear a reported
regeneration time slot. Unknown or unreported parameters and values outside
known limits are rejected before contacting the cloud. Reported settings may
still be rejected by the cloud on individual devices.

# Installation

## HACS

1. Open HACS and choose **Custom repositories** from the three-dot menu.
2. Add `https://github.com/Damian411/hagruenbeck_cloud` as type **Integration**.
3. Open **Grünbeck Cloud Integration** in HACS and check that its repository points to **Damian411/hagruenbeck_cloud**.
4. Download the integration and restart Home Assistant.

To check the fork for a new release, use **Update information** in the HACS repository menu.

## Creating a release (maintainers)

1. Merge the reviewed changes into `main` and ensure Lint and Validate pass.
2. Create and publish a GitHub release manually with an unused numeric `X.Y.Z` tag (e.g. `1.1.1`), targeting the checked commit.
3. Wait for the Release workflow to attach `hagruenbeck_cloud.zip` before installing or updating through HACS.

The workflow sets the manifest version in the ZIP to the release tag without changing the repository source. HACS installs released versions from this ZIP; the default branch remains a source installation. Older releases need a matching ZIP asset if HACS selects ZIP installation. Keep existing tags and assets intact. If the upload fails, inspect the workflow before installing the release. Do not enable immutable releases with this post-publication upload process.

# Configuration

1. Open **Settings → Devices & services → Add integration** in Home Assistant.
2. Select **Grünbeck Cloud** and enter your Grünbeck Cloud credentials.
3. If the account contains multiple devices, select the device to add. A single device is selected automatically.

If Home Assistant requests reauthentication, enter the new credentials in the repair prompt. The selected device must be accessible with those credentials.

Initial setup and reauthentication close their temporary cloud client after device discovery, including failed or cancelled attempts. Connection and response failures use the existing connection error messages; unexpected errors log only the exception type. Successful reauthentication reloads the configured entry once, without changing its device or existing options.

## Alerts and persistent notifications

The `device_alert` entity and the `gruenbeck_cloud_device_alert` event report newly detected unresolved warnings and errors. The event entity is unknown until it receives an alert. Alerts already open at startup are recorded as the initial state, so they do not fire a new event on every reload.

Enable **Alarm notifications in Home Assistant** on the device page to show one persistent Home Assistant notification with all current open warnings and errors. The next successful device refresh can also show alerts that were already open when the switch was turned on. The notification is updated as the alert list changes and dismissed when the last alert clears or the switch is turned off. A failed device read leaves the existing notification visible.

### API debug logging

Enable debug logging for the integration in Home Assistant to capture sanitized device API responses in both communication modes. The `API diagnostics [HTTP ...]` records include the existing device listing, device details, `/update`, parameters, water and salt histories, realtime HTTP calls and regeneration responses whenever those calls occur. The `API diagnostics [WebSocket]` records include decoded SignalR frames only when WebSocket is already enabled. No additional requests, connections or retries are made. Parameter and history records appear on their existing schedules.

The integration uses its own bundled copy of `pygruenbeck_cloud` 1.3.3; installing the external package is no longer required. See [upstream provenance and license](custom_components/gruenbeck_cloud/api/UPSTREAM.md). The integration still depends on the Grünbeck Cloud service and general-purpose Python dependencies. Existing configuration entries and entities require no migration.

The integration captures the payload records emitted by the vendored API client before device-model decoding. It preserves nested objects, lists, unknown numeric fields, booleans, nulls and validated technical strings such as dates, times, versions and known series labels. Sensitive fields are masked recursively; unknown nonempty strings, free-text messages, suspected identifier keys and non-JSON bodies are not emitted verbatim. Login and negotiation bodies, request headers and full URLs are never included in these records. The library's raw log messages are suppressed for the integration-owned API clients; known warning text and HTTP error status codes are retained safely. The capture points should be rechecked whenever the vendored API client changes.

The redaction is deliberately conservative, not a guarantee of anonymity. Future API fields may contain personal data under unfamiliar keys, and consumption histories themselves can be private. Other Home Assistant logs, exception traces and diagnostic downloads are outside this filter. Always review logs before sharing. Enable DEBUG only for the required diagnostic interval because histories and WebSocket traffic can produce large logs.

The downloadable Home Assistant diagnostics are separate from debug logging. The export redacts known device identifiers from the configuration, cached API responses and registry data even when the registry device is missing. It uses only locally available identifiers and does not make additional cloud requests. This is not a guarantee of anonymity; review the diagnostic file before sharing.

Runtime diagnostics add the loaded Home Assistant and integration versions, vendored library version and source, explicit model requirements, Python version, device metadata and time zone on the first successful debug snapshot. Poll-plan and poll-result records report the configured intervals, parameter/history decisions, date changes, elapsed time and time since the previous coordinator return. These are scheduling observations, not proof that the cloud supplied fresh measurements. Device HTTP timing uses existing library request and response log points; no timing is invented for requests with no observed response.

The runtime snapshots show decoded realtime and parameter fields with their library aliases, evaluated native sensor values and declared units/classes/default enablement, alarm decisions, and the dates and values used for daily consumption. Native sensor snapshots describe the integration's calculations, not user-overridden display units, registry enablement or the final Home Assistant state machine. WebSocket observations distinguish protocol pings from received device-data frames; counters cover frames seen while DEBUG is enabled and do not imply successful decoding or publication. Connection attempts, resets, retry intervals and closed sessions are also logged. Diagnostic-only evaluation and payload-filter failures are isolated from the regular update path.

For an alarm mismatch, leave the existing communication mode and interval unchanged. Capture two ordinary polling cycles while the warning is active and further cycles after it clears during normal operation. Compare the HTTP device details and `/update` records before and after the change. Alarm evaluation and entities remain unchanged.

## Data updates

Device details are polled every 30 minutes by default in both communication modes. Device parameters are loaded at startup and refreshed on regular polls when their hourly refresh is due. History is loaded at startup and on the first poll after the date changes in Home Assistant's time zone. Legacy water and salt history also refreshes on regular polls when its hourly refresh is due. Daily sensors display an unknown state when the cloud has not reported a value for the requested date.

Realtime measurements are collected in short WebSocket sessions during polling. Each session starts with enter/refresh and ends with leave, including after errors or timeouts. One 10-second budget covers connection setup, enter, both refresh requests and message collection. Receiving both `Current` and `CurrSlow` ends collection early. If the sample is still incomplete five seconds after the first refresh completes and the socket remains open, the integration sends one more refresh on the same connection without another enter. The listener keeps valid partial data across both requests. Debug logs mark completion of the first refresh and the start of the second with elapsed seconds since session start. Leave and any HTTP fallback run outside the collection budget. A failed leave closes the connection without starting another session in that poll. When no WebSocket data is received, the integration attempts HTTP /update and keeps successful status/history data usable. The socket is reused between polls and renewed on the first poll after 55 minutes or when disconnected. Some live sensors may remain unknown. An empty commissioning date is shown as unknown for all device series.

On a new WebSocket, a single listener starts immediately after the SignalR handshake request. It must receive the empty JSON handshake response before the integration sends HTTP `enter` and the first `refresh`. The handshake shares the existing 10-second session deadline. A failed or missing acknowledgement discards the connection without entering realtime or sending `leave`. The configured HTTP fallback still applies. Reused sockets keep their reader and skip the handshake. The debug message `SignalR handshake confirmed before enter` reports the elapsed time since listener startup. It does not confirm delivery of device measurements.

During an active WebSocket session, the integration responds to the first SignalR type 6 ping with a single type 6 message. This experiment adapts the [ping handling in ironbiff/ha-gruenbeck-softliq](https://github.com/ironbiff/ha-gruenbeck-softliq/blob/76571d7bdd9d35ef00187201ae179a89a79b02b4/custom_components/gruenbeck_softliq/api.py#L542-L546) with a limit of one send attempt per session. Idle connections send no SignalR replies. The WebSocket transport heartbeat, HTTP polling and 10-second collection deadline stay unchanged. The debug message `SignalR ping sent` confirms a local send only. Check `received_types` and `received_data` separately for actual device measurements.

### Communication options (all device series)

For the first device configured in Home Assistant, **HTTP + Realtime (SE, ME & LB series)** is preselected for softliQ.SE, softliQ.ME and softliQ.LB. Other series and additional entries default to HTTP + WebSocket. Both modes remain selectable. Existing settings are preserved. Field testing covers SE21 only. Choose any whole-minute interval from 6 to 1,440 minutes (default: 30), independently of the communication mode. The selected interval controls regular device polling in both modes. Explicitly saved intervals are retained; missing or invalid values use 30 minutes. In both modes, parameters are loaded on startup and on the first regular poll when their hourly refresh is due. History is loaded on startup and after local midnight; legacy history also refreshes on regular polls when its hourly refresh is due. Longer polling intervals can delay these updates and history retries until the next regular poll. An empty WebSocket session closes the socket. Reconnection waits until the next poll. Short sessions are inspired by upstream [PR #287](https://github.com/p0l0/hagruenbeck_cloud/pull/287), which reported reduced controller load on softliQ.MD. Do not select unnecessarily frequent polling. Alarm detection can be delayed by up to one polling interval (up to 24 hours at the maximum setting) under normal conditions.

Polling intervals below 30 minutes or simultaneous use of the integration and the Grünbeck app may cause the Grünbeck Cloud to return outdated measurement data. Measurements are only updated again after a sufficiently long pause in polling.

**HTTP + Realtime:** Each normal poll sends a bodyless refresh. If its response is empty, the poll waits five seconds and sends a second refresh. If that response is also empty, it waits three seconds and sends a third refresh, provided the update deadline has not been reached. The poll reads `/update` once, ten seconds after the first refresh response, then waits one second and sends one `/realtime/leave`. The configured polling interval is measured from the start of one full poll to the next, rather than from completion; missed slots are skipped without overlapping polls. Retry requests are bounded by the remaining update budget. The update and captured refresh fields are decoded together. The HTTP poll still skips enter and off. Manual diagnostics and WebSocket sessions are unchanged. Each request has a ten-second deadline. A recoverable refresh failure still allows one read; a recoverable leave failure does not invalidate the sample. A successful response does not guarantee fresh measurements. Verify readings against the device before relying on this experimental sequence.

**Additional refresh measurements:** In both modes, the integration supplements `/update` with allowlisted fields from the same poll's `realtime/refresh` responses. Explicit `/update` values take precedence, including invalid or null values; a failed `/update` clears the regular realtime measurements but preserves available refresh diagnostics. The integration discards refresh samples at the end of each poll. Explicit invalid values appear as unknown. Omitted slow readings and same-day consumption totals retain their last valid value without advancing the entity reporting timestamp. Reported zeros are preserved.

In HTTP + WebSocket, the 16 supported refresh fields come from the current poll only. Accepted WebSocket fields take priority even if the second HTTP refresh arrives later. Without a device message, the existing HTTP fallback uses `/update` first. If that read fails, available refresh fields from this poll remain usable. A second refresh replaces only fields it includes. An empty poll cannot restore older live readings; the same retention rules for slow readings and same-day consumption totals apply. This adds no requests and leaves the session timeout unchanged.

**Refresh diagnostics.** The integration displays six existing sensors with units based on the field observations in [#55](https://github.com/Damian411/hagruenbeck_cloud/issues/55) and [#134](https://github.com/Damian411/hagruenbeck_cloud/issues/134). All six use the values reported by the cloud directly. They remain separate from the history-based daily sensors and have no statistics class.

| API field | Existing entity key | Interpretation |
| --- | --- | --- |
| `hwaterusage0` | `refresh_hwaterusage0` | Water softened today before blending, in litres (L). The outlet volume also includes blended-in raw water. |
| `hlime0` | `refresh_hlime0` | Lime removed today, in grams (g) of calcium carbonate equivalent. |
| `hsaltusage0` | `refresh_hsaltusage0` | Salt consumed today, in grams (g), from the realtime sample. |
| `minspect` | `refresh_minspect` | Days until inspection. This does not substitute for the separate maintenance countdown (`mmaint`). |
| `maverage` | `refresh_maverage` | Historical mean daily volume before blending, in litres (L). |
| `mstddev` | `refresh_mstddev` | Standard deviation of historical daily volume before blending, in litres (L). |

On a softliQ:SE21 configured for 20 °dH inlet and 7 °dH outlet hardness, the independent meter rose by about 59 L while `hwaterusage0` rose by 38. Ideal blending with a zero-hardness exchanger outlet predicts 59 × (20 − 7) / 20 = 38.35 L through the exchanger. On 16 December 2026 at 16:29 CET, the meter showed 474 L for the day and the refresh reported 327 L and 118 g. At 20 °dH, 327 × 20 × 0.017848 gives about 116.7 g of calcium carbonate equivalent. These checks support the interpretation. The exact reset time and behavior on other models still need verification. The integration does not estimate missing readings or calculate blended consumption.

The SE21 observations in #134 closely match the last four completed daily volumes for a weekday with a three-day offset. The purpose of that offset and the exact standard-deviation rounding remain unverified. Both statistics use litres for all device series when reported; other series still require field validation. No conversion or local calculation is performed. The two remaining refresh diagnostics (`mcountregservice` and `mregpercent1`) retain raw values without units or statistics classes. The `mcountregservice` and `mregpercent1` sensors are disabled by default for newly registered entities and can be enabled manually. Existing registry choices are preserved. Identifier-like metadata and the default IoT timestamp are excluded.

## Corrected sensor units (all device series)

Cumulative soft water (`mcountwater1/2`) is now reported in m³, cumulative salt (`msaltusage`) in kg and remaining capacity (`mrescapa1/2`) in L. The API numbers themselves are not multiplied or divided. Daily water and salt histories remain L and g respectively. The water/capacity units were cross-checked on softliQ.SE; the same mapping is now used across all models. Please report model-specific discrepancies. The new lime sensor (`mlime`, kg) and installation date (`installedOn`) are available when the API supplies those fields. Boolean variants of `msaltrange` and `mstep1/2` are retained separately from numeric measurements, not treated as days or valve positions. Missing fields remain unknown. No new cloud calls are made.

**Display defaults:** Both cumulative soft water sensors suggest m³, both remaining capacity sensors suggest L, and the lime retained sensor suggests zero decimal places. Home Assistant may retain the existing entity's display unit or a user-selected precision. If necessary, choose the desired unit and precision in the entity settings. Existing entity IDs and user preferences are not overwritten.

**Daily usage:** Today's history-based water and salt sensors are disabled by default because the cloud histories may end on the previous day, as observed on softliQ.SE. They can still be enabled manually if the device provides today's data. Existing enabled entities are not disabled automatically. Yesterday's sensors keep their existing entity IDs and units.

**History attributes:** To avoid exceeding Home Assistant's recorder attribute size limit, `daily_usage` on cumulative water and salt sensors contains at most seven reported entries, sorted newest first. The complete cloud history remains accessible on demand and is returned by `gruenbeck_cloud.get_device_water_measurements` and `gruenbeck_cloud.get_device_salt_measurements`. Daily sensors and native units remain unchanged. Dashboards reading the daily attribute directly receive only these recent entries. This limitation applies to all device series and both communication modes.

**Combined history (P11):** In HTTP + Realtime, regardless of the selected device series, automatic history polling uses one `GET /measurements/history-values` instead of the two legacy history requests. It runs on startup and the first regular poll after local midnight. If yesterday is not available yet, the integration checks again at the next regular poll until it is available. Transient request failures retain cached data and retry at the next configured poll. An unsupported endpoint (HTTP 404, 405 or 501) or incompatible payload falls back to the existing hourly water/salt history requests for the remainder of the local day. Authentication and connection failures retain the existing poll error handling. HTTP + WebSocket keeps its previous history scheduling. The combined endpoint was field-tested on SE21; ME and LB still require device verification.

The existing cumulative water, salt and lime-retained sensors expose cloud-reported `daily_usage` (up to 7), `monthly_usage` (up to 12) and `yearly_usage` (up to 12) attributes when combined history is available. Entries are newest first with `date` and `value`; water is in litres and salt and lime in grams, independent of the cumulative sensor units. Monthly and yearly values are taken directly from the cloud, not calculated from the seven daily entries. These periods may be incomplete while in progress. The combined endpoint does not backfill longer daily histories; the two existing services still request the full respective legacy histories. Manual P11 remains a read-only diagnostic.

**Additional diagnostics:** Seven read-only diagnostic entities expose `mregpercent2`, Boolean `msaltrange`, `estatus`, `calcRegMo1`, `pinspect`, `phdist` and `iregtrig` from existing requests and realtime updates. The Boolean `msaltrange` diagnostic is named Salt supply sufficient: on means sufficient salt, off means low salt, and missing values remain unknown. This interpretation is based on softliQ:SE21 observations; the independent salt warning and numeric salt range sensors are unchanged. Existing recognized default salt flag entity IDs are migrated to the new name and the unique ID changes from `<serial_number>_salt_range_flag` to `<serial_number>_salt_supply_sufficient`. Customized IDs or IDs whose replacement is already in use are retained. Review automations, templates and dashboards referencing the old ID.

The regeneration percentage 2 (`mregpercent2`) sensor is disabled by default for new registrations; existing enablement choices are preserved. The regeneration trigger retains its existing raw codes and state translations; the calculated clock time is not a dated regeneration appointment. The configured inspection interval (`pinspect`) is reported in days, distinct from the remaining days until inspection (`minspect`), based on softliQ:SE21 field confirmation in [#55](https://github.com/Damian411/hagruenbeck_cloud/issues/55). The mapping still needs validation on other device series. Units for `mregpercent2` and `phdist` are not yet confirmed, so those values are exposed without units. Missing fields are unknown. No new cloud calls or long-term statistic classes are added.

**Existing installations:** The corrected native units and state classes take effect immediately. Historical statistics collected with incorrect units are not migrated or automatically deleted. If the old statistics are no longer needed, remove the affected series in Home Assistant rather than converting the incorrect historical numbers. Review entity unit overrides and dependent templates, utility meters and dashboards when upgrading.

## Energy/Water Dashboard

To get the real water consumption (at least for most people in Germany), you need to create a template sensor with following calculation (you need to change the sensors with your entity names):

```yaml
template:
  - sensor:
      - name: "Total Water Usage"
        unit_of_measurement: L
        icon: mdi:water-pump
        state_class: total_increasing
        device_class: water
        state: >
          {%- set soft_water = states('sensor.<device_name>_soft_water') | float(none) -%}
          {%- set raw_water = states('sensor.<device_name>_raw_water') | float(none) -%}
          {%- set quantity = states('sensor.<device_name>_soft_water_quantity') | float(none) -%}
          {%- set unit = state_attr('sensor.<device_name>_soft_water_quantity', 'unit_of_measurement') -%}
          {%- set factor = {'L': 1, 'm³': 1000, 'gal': 3.785411784, 'ft³': 28.316846592}.get(unit) -%}
          {%- if quantity is not none and factor is not none and raw_water is not none and soft_water is not none and raw_water > soft_water >= 0 and quantity >= 0 -%}
            {{ (quantity * factor * raw_water / (raw_water - soft_water)) | round(4) }}
          {%- else -%}
            {{ none }}
          {%- endif -%}
```

The cumulative soft water sensor may update less often than live values. Use the cumulative reading for the template above. The today and yesterday sensors represent individual days.

If you get an error about missing statistics, it's because the entity needs to collect some data, it will be gone after a while.

# LED Ring

The optional **P10 – Turn off LED ring** button on the device page sends one bodyless `POST /realtime/off` when pressed, in either communication mode. It does not open a realtime session, request new measurements, modify device parameters or change polling. A successful response confirms the request, not the physical LED state. Support outside the investigated softliQ:SE series still needs verification. Manual off may also affect an active official app session. Use it for troubleshooting and avoid repeated rapid presses.

**Manual HTTP diagnostics (all supported device series):** Eleven disabled-by-default buttons send an individual authenticated request without starting a coordinator poll or changing the automatic polling cadence. Enable the required buttons through the Home Assistant entity settings. Existing entity IDs, enablement and explicit user visibility settings are preserved. Legacy integration-managed hiding and debug ownership markers are removed on setup.

| Button | HTTP request |
| --- | --- |
| P01 – Get device list | `GET /devices` |
| P02 – Get device information | `GET /devices/{id}` |
| P03 – Get device parameters | `GET /parameters` |
| P04 – Send realtime enter | `POST /realtime/enter` |
| P05 – Send realtime refresh | `POST /realtime/refresh` |
| P06 – Read realtime update | `GET /update` |
| P07 – Get water history | `GET /measurements/water` |
| P08 – Get salt history | `GET /measurements/salt` |
| P09 – Send realtime leave | `POST /realtime/leave` |
| P10 – Turn off LED ring | `POST /realtime/off` |
| P11 – Get history values | `GET /measurements/history-values` |

The numbered labels follow the HTTP-only polling order where applicable; WebSocket polling retrieves histories before entering the realtime session. Each button has a 10-second deadline and records the result in the sanitized debug log; authenticated transport may renew an expired token. The read-only diagnostics intentionally do not publish or merge sensor data. Some endpoints or control commands may not be supported by all device series. Use P11 to investigate whether the combined history includes a current-day entry.

For controlled testing, close the official app and work between scheduled polls, after any pending delayed off at +55 s has completed. Establish an LED-off baseline independently before each test. Test D: Enter, wait about 5 seconds, then Off and Leave, with no Refresh. Test E: Refresh without Enter, wait about 3 seconds, then Update; compare the logged measurements with a known device change to distinguish fresh readings from cached values, then Off and Leave. Record the LED state after every step. Automatic polling remains enabled and can interfere with a manual experiment; if it overlaps, discard that run. Avoid rapid repeated requests.

If you have a Grünbeck model with LED Ring, the communication between integration and Grünbeck cloud is considered as "operation by user". You should change the configuration of the ring, to only be active _in case of failure_, to avoid permanent light on.

# Known Issues

The former water temperature sensor has been removed because some devices report implausible values. Its dedicated API request is no longer made. On setup, the integration removes the old entity registration for the configured device, including renamed or disabled entries. Remove or replace references to that entity in dashboards and automations. The integration does not explicitly purge recorder history.

Some SE21 units report a boolean salt-range value. The salt-range sensor is disabled by default. The separate low-salt binary sensor uses the device's alert list.

If you change the operation mode and nothing changes, check if the App shows the message _"The mode of operation will be changed after next regeneration"_ when you try to change the operation mode there. I currently was not able to find out how to identify this state.

Water hardness unit is currently hardcoded to be shown in HA as °dH, but it's only a suffix nothing is being recalculated if you have a different unit in your installation. 

# Automated regression tests

GitHub Actions runs the complete `tests/` suite on pull requests targeting `main`, pushes to `main` and manual workflow runs. The dedicated workflow uses Python 3.14.10, Home Assistant 2026.12.2 and the library version declared in the integration manifest. The tests use simulated cloud responses, do not require credentials and run with network access blocked. Line and branch coverage are reported in the CI log without a minimum coverage threshold. These tests complement, but do not replace, validation on real devices.

For local execution and the separate test dependencies, see [Contributing](CONTRIBUTING.md#automated-regression-tests).

# Legal notice
This is a personal project and isn't in any way affiliated with, sponsored or endorsed by [Grünbeck](https://www.gruenbeck.com/).

All product names, trademarks and registered trademarks in (the images in) this repository, are property of their respective owners. All images in this repository are used by the project for identification purposes only.
