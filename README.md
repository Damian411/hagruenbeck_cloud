# Grünbeck Cloud for Home Assistant

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)
[![GitHub release](https://img.shields.io/github/release/Damian411/hagruenbeck_cloud)](https://github.com/Damian411/hagruenbeck_cloud/releases)
![License](https://img.shields.io/github/license/Damian411/hagruenbeck_cloud)

Monitor and control Grünbeck water softeners in [Home Assistant](https://www.home-assistant.io/) through the Grünbeck Cloud. This unofficial integration is maintained by [Damian411](https://github.com/Damian411) and based on [p0l0/hagruenbeck_cloud](https://github.com/p0l0/hagruenbeck_cloud).

## Installation

1. In HACS, open **Custom repositories** from the three-dot menu.
2. Add `https://github.com/Damian411/hagruenbeck_cloud` as type **Integration**.
3. Download **Grünbeck Cloud Integration** from the Damian411 repository and restart Home Assistant.
4. Open **Settings → Devices & services → Add integration**, select **Grünbeck Cloud**, sign in and select your device if prompted.

Use the HACS repository's **Update information** option to check for new [releases](https://github.com/Damian411/hagruenbeck_cloud/releases). The API client is bundled; no separate installation of `pygruenbeck_cloud` is required.

## Configuration

Both communication modes are available for all device series:

| Mode | Default for newly configured devices |
| --- | --- |
| HTTP + Realtime | First integration entry, if the device belongs to softliQ.SE, ME or LB |
| HTTP + WebSocket | Other series and additional entries |

Configure the mode and polling interval in the integration options. The default interval is **30 minutes**; supported intervals are **6–1,440 minutes**. Existing settings are retained.

> [!IMPORTANT]
> Polling more frequently than every 30 minutes or simultaneous use of the official Grünbeck app may cause stale cloud data. A longer polling pause may be required to restore fresh measurements.

Live-data availability varies by device and firmware. Recent HTTP + Realtime changes have been field-tested on softliQ:SE21; other models still need validation. Parameters and consumption histories are refreshed separately from live data.

## Features

- Water and salt consumption, lime removed, hardness, flow rates, remaining capacity, regeneration and maintenance information.
- Daily consumption and weekday-specific consumption statistics (mean and standard deviation), where reported by the device.
- Errors, warnings and low-salt alerts; a `device_alert` event entity and `gruenbeck_cloud_device_alert` event report newly detected unresolved alerts.
- Optional persistent Home Assistant notifications via the **Alarm notifications in Home Assistant** switch (off by default). On devices reporting a boolean salt supply status, low-salt notifications remain active after the device warning is acknowledged, until the salt supply is reported sufficient and the Cloud warning is no longer active.
- Device controls for operating mode, hardness, regeneration schedules and other supported settings.
- Optional diagnostic entities and manual API buttons, disabled by default where applicable.

Available entities depend on the device, firmware and reported fields. Enable additional disabled entities on the Home Assistant device page if needed. Entity IDs depend on device name, language and registry settings. Some parameter writes are rejected by the cloud (HTTP 500).

## Actions

All actions use the `gruenbeck_cloud` domain.

| Action | Description |
| --- | --- |
| `regenerate` | Start manual regeneration |
| `activate_boost_mode` | Activate boost mode on SE and ME (physical effect still needs device validation) |
| `change_settings` | Change a reported parameter using its Python name and a valid value |
| `get_device_water_measurements` | Retrieve the full available daily water history |
| `get_device_salt_measurements` | Retrieve the full available daily salt history |

Select one Home Assistant device registry ID (`device_id`, not the serial number or cloud ID). The target may be omitted only if exactly one integration entry is configured. For parameter names, see the [upstream API documentation](https://github.com/p0l0/pygruenbeck_cloud?tab=readme-ov-file#available-configuration-parameter).

## Water and consumption dashboard

Cumulative soft water is reported in m³, salt and lime in kg, remaining capacity in L. Daily water and salt consumption are reported in L and g. Today's history-based sensors are disabled by default because the cloud may not yet provide today's history.

Consumption sensors expose up to 7 daily history entries and, when combined history is available, up to 12 monthly and 12 yearly entries (water in L, salt and lime in g). Use the history actions for full daily water and salt records.

The softened water volume excludes blended-in raw water. To estimate total outlet consumption for the Home Assistant Water Dashboard, use the following template with your own entity IDs. It assumes zero-hardness water from the exchanger and the configured blending ratio.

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

## Contributing and license

See [CONTRIBUTING.md](CONTRIBUTING.md) for development and offline regression tests, and [API provenance](custom_components/gruenbeck_cloud/api/UPSTREAM.md) for the bundled client.

Maintainers: publish a numeric `X.Y.Z` release only after checks pass, and wait for the release workflow to attach `hagruenbeck_cloud.zip` before updating through HACS.

This project is released under the [MIT License](LICENSE). It is not affiliated with, sponsored or endorsed by Grünbeck. Product names and trademarks belong to their respective owners; images are used for identification only.
