"""Preserve wire aliases, optional defaults and regeneration time codecs."""

from dataclasses import fields
from datetime import time
from typing import cast, get_args, get_type_hints

from dataclasses_json import DataClassJsonMixin
from marshmallow import fields as mm_fields
import pytest

from custom_components.gruenbeck_cloud.api.models import (
    DeviceParameters,
    DeviceRealtimeInfo,
)
from custom_components.gruenbeck_cloud.api.parameter_writes import (
    prepare_parameter_write,
)

# Frozen reference for the existing wire names of the simplified fields.
_PARAMETER_ALIASES = {
    "dlst": "pdlstauto",
    "buzzer": "pbuzzer",
    "push_notification": "pallowpushnotification",
    "email_notification": "pallowemail",
    "raw_water_hardness": "prawhard",
    "soft_water_hardness": "psetsoft",
    "maintenance_interval": "pmaintint",
    "installer_name": "pname",
    "installer_phone": "ptelnr",
    "installer_email": "pmailadress",
    "ntp_sync": "pntpsync",
    "fault_signal_contact": "pcfcontact",
    "knx": "pknx",
    "nominal_flow_monitoring": "pmonflow",
    "disinfection_monitoring": "pmondisinf",
    "led_ring_flash_on_signal": "pledatsaltpre",
    "led_ring_brightness": "pledbright",
    "residual_capacity_limit": "prescaplimit",
    "current_setpoint": "pcurrent",
    "charge": "pload",
    "interval_forced_regeneration": "pforcedregdist",
    "end_frequency_regeneration_valve": "pfreqregvalve",
    "end_frequency_regeneration_valve_2": "pfreqregvalve2",
    "end_frequency_blending_valve": "pfreqblendvalve",
    "treatment_volume": "pvolume",
    "soft_water_meter_pulse_rate": "ppratesoftwater",
    "blending_water_meter_pulse_rate": "pprateblending",
    "regeneration_water_meter_pulse_rate": "pprateregwater",
    "capacity_figure_monday": "psetcapmo",
    "capacity_figure_tuesday": "psetcaptu",
    "capacity_figure_wednesday": "psetcapwe",
    "capacity_figure_thursday": "psetcapth",
    "capacity_figure_friday": "psetcapfr",
    "capacity_figure_saturday": "psetcapsa",
    "capacity_figure_sunday": "psetcapsu",
    "nominal_flow_rate": "pnomflow",
    "regeneration_monitoring_time": "pmonregmeter",
    "salting_monitoring_time": "pmonsalting",
    "slow_rinse": "prinsing",
    "backwash": "pbackwash",
    "washing_out": "pwashingout",
    "minimum_filling_volume_smallest_cap": "pminvolmincap",
    "maximum_filling_volume_smallest_cap": "pmaxvolmincap",
    "minimum_filling_volume_largest_cap": "pminvolmaxcap",
    "maximum_filling_volume_largest_cap": "pmaxvolmaxcap",
    "longest_switch_on_time_chlorine_cell": "pmaxdurdisinfect",
    "maximum_remaining_time_regeneration": "pmaxresdurreg",
    "programmable_output_function": "pprogout",
    "programmable_input_function": "pprogin",
    "reaction_to_power_failure": "ppowerfail",
    "chlorine_cell_mode": "pmodedesinf",
    "blending_monitoring": "pmonblend",
    "system_overloaded": "poverload",
    "ppressurereg": "ppressurereg",
}

_REALTIME_ALIASES = {
    "soft_water_quantity": "mcountwater1",
    "soft_water_quantity_2": "mcountwater2",
    "regeneration_counter": "mcountreg",
    "current_flow_rate": "mflow1",
    "current_flow_rate_2": "mflow2",
    "remaining_capacity_volume": "mrescapa1",
    "remaining_capacity_volume_2": "mrescapa2",
    "remaining_capacity_percentage": "mresidcap1",
    "remaining_capacity_percentage_2": "mresidcap2",
    "salt_range": "msaltrange",
    "salt_consumption": "msaltusage",
    "next_service": "mmaint",
    "regeneration_remaining_time": "mremregstep",
    "regeneration_step": "mregstatus",
    "make_up_water_volume": "mcountwatertank",
    "exhausted_percentage": "mlifeadsorb",
    "actual_value_soft_water_hardness": "mhardsoftw",
    "capacity_figure": "mcapacity",
    "flow_rate_peak_value": "mflowmax",
    "exchanger_peak_value": "mflowmax1reg2",
    "exchanger_peak_value_2": "mflowmax2reg1",
    "last_regeneration_exchanger": "mendreg1",
    "last_regeneration_exchanger_2": "mendreg2",
    "regeneration_flow_rate_exchanger": "mflowreg1",
    "regeneration_flow_rate_exchanger_2": "mflowreg2",
    "blending_flow_rate": "mflowblend",
    "step_indication_regeneration_valve": "mstep1",
    "step_indication_regeneration_valve_2": "mstep2",
    "current_chlorine": "mcurrent",
    "remaining_amount_of_water": "mreswatadmod",
}


@pytest.mark.parametrize(
    ("model", "aliases"),
    [
        (DeviceParameters, _PARAMETER_ALIASES),
        (DeviceRealtimeInfo, _REALTIME_ALIASES),
    ],
)
def test_simple_field_aliases(model: type, aliases: dict[str, str]) -> None:
    """Retain each original wire name, optional default and ordinary decoder."""
    by_name = {item.name: item for item in fields(model)}
    instance = model()
    codec = cast(type[DataClassJsonMixin], model)
    for name, alias in aliases.items():
        item = by_name[name]
        assert item.default is None
        assert getattr(instance, name) is None
        metadata = item.metadata["dataclasses_json"]
        assert metadata["letter_case"](name) == alias
        assert "encoder" not in metadata
        assert "decoder" not in metadata
        assert "mm_field" not in metadata
    assert instance.to_dict() == codec.from_dict(instance.to_dict()).to_dict()

    hints = get_type_hints(model)
    payload = {}
    for index, (name, alias) in enumerate(aliases.items(), start=1):
        field_type = next(arg for arg in get_args(hints[name]) if arg is not type(None))
        samples = {
            bool: bool(index % 2),
            int: index,
            float: index + 0.25,
            str: f"test-{index}",
            time: time(6, index % 60),
        }
        payload[alias] = samples[field_type]

    decoded = codec.from_dict(payload)
    encoded = decoded.to_dict()
    for name, alias in aliases.items():
        assert getattr(decoded, name) == payload[alias]
        expected_type = type(payload[alias])
        assert type(getattr(decoded, name)) is expected_type
        assert encoded[alias] == payload[alias]


# Independent reference for the original weekday codes.
_DAYS = (
    ("monday", "mo"),
    ("tuesday", "tu"),
    ("wednesday", "we"),
    ("thursday", "th"),
    ("friday", "fr"),
    ("saturday", "sa"),
    ("sunday", "su"),
)


@pytest.mark.parametrize(("day", "suffix"), _DAYS)
@pytest.mark.parametrize("slot", (1, 2, 3))
def test_regeneration_time_codec(day: str, suffix: str, slot: int) -> None:
    """Preserve decoding, encoding, no-op writes and clearing of each slot."""
    name = f"regeneration_time_{day}_{slot}"
    alias = f"preg{suffix}{slot}"
    item = next(item for item in fields(DeviceParameters) if item.name == name)
    metadata = item.metadata["dataclasses_json"]

    assert item.default is None
    assert metadata["letter_case"](name) == alias
    assert isinstance(metadata["mm_field"], mm_fields.Date)
    assert metadata["mm_field"].format == "%H:%M"
    assert metadata["encoder"](time(6, 30)) == "06:30"
    assert metadata["encoder"](None) is None
    assert metadata["encoder"]("--:--") is None
    assert metadata["decoder"]("06:30") == time(6, 30)
    assert metadata["decoder"](None) is None
    assert metadata["decoder"]("--:--") is None
    with pytest.raises(ValueError):
        metadata["decoder"]("invalid")

    assert getattr(DeviceParameters(), name) is None
    parameters = DeviceParameters.from_dict({alias: "06:30"})  # type: ignore[attr-defined]
    assert getattr(parameters, name) == time(6, 30)
    assert parameters.to_dict()[alias] == "06:30"
    assert (
        prepare_parameter_write(parameters, {name: time(6, 30)}, frozenset({alias}))
        == {}
    )
    assert prepare_parameter_write(parameters, {name: "--:--"}, frozenset({alias})) == {
        alias: None
    }
    for empty in (None, "--:--"):
        decoded = DeviceParameters.from_dict({alias: empty})  # type: ignore[attr-defined]
        assert getattr(decoded, name) is None
        assert decoded.to_dict()[alias] is None
