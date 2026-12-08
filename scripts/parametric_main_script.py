"""
==================================
Parametric uncertainty simulations
==================================

Module description
------------------
Parametric simulation tool for uncertainty analyses; requires parametric_utils.py

This script operates on the current model. The script generates a list of unique
simulations based on combinations of one variable taken from each of the lists of
independent model changes. If you want the current model state to be included as a
baseline include it in the lists at index[0].

Large numbers of simulations can be generated. Plan each analysis; consider a series of
considered analyses rather one big one with every possible variable e.g. geometry or
shades or systems etc. Decide which output metric(s) will be used to define 'best'.

The lists of independent model changes are defined by the user; these are of
two types: numeric or by-reference. Examples are given in the script. Take care not to
define independent model changes that have no value e.g. changing glazing % and shade
size independently or changing asp files & ap systems.

The script can be used for compliance actual/proposed etc models.

The script outputs a csv file containing the scenario run #, model changes and multiple
output metrics; this is saved after each iteration so that the results are safe should
a simulation error occur. The csv can be viewed & processed in Excel e.g. using sort.
The csv can be edited e.g. deleting the control row or output metric columns that are
not wanted then parallel coordinate charted using parallel_chart.py,
TM_54_uncertainty_chart.py and TM_54_range_of_outcomes_chart.py.

Notes
-----
Metric units only

Setup a model with templates, constructions, air exchanges, gains, ApSys or ApHVAC
systems, local shades, parametric or freestanding PV panels etc. Set inner volumes
representation (this affects returned floor area; UK Part L = OFF). Create new items
(constructions, gains, air exchanges, asp / ap systems etc.) in the VE to reference
from the parametric change lists. If you are changing shades name them appropriately
in Model-iT so that they will work with the function (north, south, east, west
(lower case matters)).

Set apache simulation options; unless overwritten by the script (asp file) these are
used by all the sims so set HVAC, Suncast, RadianceIES & Macroflo options and make sure
your setpoints for multiple parameter options are set so that clashes do not occur. For
UK Compliance sim options are set within UK Compliance view not in Apache.

We advise using a 6 min simulation step to avoid thermal instability issues. Try running
some check simulations before running parametric simulations; ensure that the model works
before committing to mass simulations. For UK Compliance the TER will be visible in
compliance view following sims.

In the main loop section:
- Define the output metrics required
- Define the parametric input lists ; comment-out input lines to be excluded
- Set the simulation route
- Set if you want room & system sizing runs
- Set the model to edit (normally the real model)
- Remember to set the options on the Apachesim dialog!

Decide if you do not want to delete each aps/asp file after each iteration; comment-out.
If you do not delete each aps/asp file before you repeat a parametric simulation on the
same project you must manually delete the previous parametric aps/asp (Vista folder)
files.

The script will archive the model before making any changes.

"""

import iesve
import importlib
import utils_parametric as utils_parametric
import utils_model_mod
import csv
import os
import time
import calendar
import numpy as np
from datetime import datetime
from pathlib import Path

# Reload pu to pick up any edits in the current session
importlib.reload(utils_model_mod)
importlib.reload(utils_parametric)


BUILDING_VARS = [
    ("ApHVAC distr fans energy", "e"),
    ("Equip electricity", "e"),
    ("ApHVAC distr pumps energy", "e"),
    ("ApHVAC heat rej fans/pumps energy", "e"),
    ("Chillers energy", "e"),
    ("Lights electricity", "e"),
    ("Total electricity", "e"),
    ("Chillers load", "l"),
]

ROOM_VARS = [
    ("ApHVAC air supply", "z"),
    ("Infiltration lat gain", "z"),
    ("Solar gain", "z"),
    ("Infiltration gain", "z"),
    ("People latent gain", "z"),
    ("Conduction gain - external walls", "z"),
    ("Conduction gain - ground/exposed floors", "z"),
    ("Conduction gain - external windows", "z"),
    ("Conduction gain - roofs", "z"),
    ("People gain", "z"),
]


def find_variable(variables, name, level):
    for variable in variables:
        if variable["display_name"] == name and variable["model_level"] == level:
            return variable
    return None


def _normalise_room_list(room_list):
    rooms = []
    for index, record in enumerate(room_list):
        values = list(record) if isinstance(record, (list, tuple)) else [record]
        room_name = values[0] if len(values) >= 1 else f"room_{index}"
        room_id = values[1] if len(values) >= 2 else values[0]
        rooms.append((room_id, str(room_name)))
    return rooms


def _wait_for_readable_file(path_obj, timeout_seconds=300):
    start = time.time()
    while True:
        try:
            with open(path_obj, "rb"):
                return
        except PermissionError:
            if time.time() - start > timeout_seconds:
                raise TimeoutError(f"APS remained locked too long: {path_obj}")
            time.sleep(1)


def _format_float(value):
    return format(float(value), ".17g")


def _format_vista_time(index, results_per_day):
    month_names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                   "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    steps_per_hour = float(results_per_day) / 24.0
    hour_float = (index % results_per_day) / steps_per_hour
    hour = int(hour_float)
    minute = int(round((hour_float - hour) * 60.0))
    if minute >= 60:
        hour += 1
        minute -= 60
    if hour >= 24:
        hour -= 24

    day_of_year = int(index // results_per_day)
    remaining = day_of_year
    month = 1
    for days in [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]:
        if remaining < days:
            day = remaining + 1
            break
        remaining -= days
        month += 1
    else:
        month = 12
        day = 31

    return f"{hour:02d}:{minute:02d},{day:02d}/{month_names[month - 1]}"


def _day_of_year_to_month_day(day_of_year):
    remaining = int(day_of_year)
    month = 1
    for days in [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]:
        if remaining < days:
            return month, remaining + 1
        remaining -= days
        month += 1
    return 12, 31


def _weekday_name_for_day(day_of_year):
    month, day = _day_of_year_to_month_day(day_of_year)
    # Simulation weather years are treated as a non-leap calendar year.
    # 2025 is used only to classify weekdays for month/day positions.
    weekday_index = datetime(2025, month, day).weekday()
    return calendar.day_name[weekday_index]


def _adjust_weekend_day(day_of_year):
    weekday_index = datetime(2025, *_day_of_year_to_month_day(day_of_year)).weekday()
    if weekday_index == 5:
        return max(0, day_of_year - 1), "Saturday -> previous day"
    if weekday_index == 6:
        return min(364, day_of_year + 1), "Sunday -> next day"
    return day_of_year, "Weekday"


def _day_bounds_for_index(index, results_per_day, series_length):
    day_start = int(index // results_per_day) * int(results_per_day)
    day_end = min(day_start + int(results_per_day), int(series_length))
    return day_start, day_end


def _find_weather_dry_bulb_variable(variables):
    candidates = []
    for variable in variables:
        display_name = str(variable.get("display_name", "")).lower()
        model_level = str(variable.get("model_level", "")).lower()
        aps_varname = str(variable.get("aps_varname", "")).lower()
        searchable = " ".join([display_name, model_level, aps_varname])
        if "dry" in searchable and "bulb" in searchable:
            candidates.append(variable)
    for variable in candidates:
        if str(variable.get("model_level", "")).lower() in {"w", "weather"}:
            return variable
    return candidates[0] if candidates else None


def _get_reader_results(reader, variable):
    return reader.get_results(
        variable["aps_varname"],
        variable["display_name"],
        variable["model_level"],
    )


def _write_weather_variable_debug(variables, debug_csv):
    rows = []
    for variable in variables:
        display_name = str(variable.get("display_name", ""))
        model_level = str(variable.get("model_level", ""))
        aps_varname = str(variable.get("aps_varname", ""))
        searchable = " ".join([display_name, model_level, aps_varname]).lower()
        if (
            model_level.lower() in {"w", "weather"}
            or "weather" in searchable
            or "dry" in searchable
            or "bulb" in searchable
        ):
            rows.append(variable)

    if not rows:
        rows = variables

    fieldnames = sorted({key for row in rows for key in row.keys()})
    with open(debug_csv, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _try_results_reader_weather(reader, variables):
    attempts = []
    dry_bulb_var = _find_weather_dry_bulb_variable(variables)
    if dry_bulb_var:
        attempts.append((
            "get_weather_results(variable match)",
            dry_bulb_var,
            lambda: reader.get_weather_results(
                dry_bulb_var["aps_varname"],
                dry_bulb_var["display_name"],
            ),
        ))
        attempts.append((
            "get_results(variable match)",
            dry_bulb_var,
            lambda: reader.get_results(
                dry_bulb_var["aps_varname"],
                dry_bulb_var["display_name"],
                dry_bulb_var["model_level"],
            ),
        ))

    aps_names = [
        "Weather",
        "Weather data",
        "External conditions",
        "Dry-bulb temperature",
        "Dry bulb temperature",
        "Dry-bulb temp",
        "Dry bulb temp",
    ]
    vista_names = [
        "Dry-bulb temperature",
        "Dry bulb temperature",
        "Dry-bulb temp",
        "Dry bulb temp",
        "Dry-bulb te",
    ]
    for aps_var in aps_names:
        for vista_var in vista_names:
            variable = {
                "aps_varname": aps_var,
                "display_name": vista_var,
                "model_level": "w",
            }
            attempts.append((
                f"get_weather_results({aps_var!r}, {vista_var!r})",
                variable,
                lambda aps_var=aps_var, vista_var=vista_var: reader.get_weather_results(
                    aps_var,
                    vista_var,
                ),
            ))

    for aps_var in aps_names:
        attempts.append((
            f"get_all_weather_results({aps_var!r})",
            {"aps_varname": aps_var, "display_name": "Dry-bulb temperature", "model_level": "w"},
            lambda aps_var=aps_var: reader.get_all_weather_results(aps_var),
        ))

    errors = []
    for label, variable, getter in attempts:
        try:
            data = getter()
            if isinstance(data, dict):
                for key, value in data.items():
                    key_text = str(key).lower()
                    if "dry" in key_text and "bulb" in key_text and value is not None and len(value) > 0:
                        variable = dict(variable)
                        variable["display_name"] = str(key)
                        return np.asarray(value, dtype=float), variable, label
            elif data is not None and len(data) > 0:
                return np.asarray(data, dtype=float), variable, label
        except Exception as exc:
            errors.append(f"{label}: {exc}")

    return None, None, "; ".join(errors[-10:])


def _get_project_weather_file_name():
    try:
        loc = iesve.VELocate()
        loc.open_wea_data()
        data = loc.get()
        for key in ("weather_file", "weather filename", "filename"):
            if isinstance(data, dict) and data.get(key):
                return data.get(key)
    except Exception:
        pass
    return None


def _try_weather_file_reader():
    weather_file = _get_project_weather_file_name()
    if not weather_file:
        return None, None, "project weather file name unavailable"

    try:
        weather_reader = iesve.WeatherFileReader()
        result = weather_reader.open_weather_file(weather_file)
        if result <= 0:
            return None, None, f"open_weather_file returned {result} for {weather_file}"
        data = weather_reader.get_results(3, 1, 365)
        try:
            weather_reader.close()
        except Exception:
            pass
        if data is not None and len(data) > 0:
            return np.asarray(data, dtype=float), {
                "aps_varname": "WeatherFileReader variable 3",
                "display_name": "Dry-bulb temperature",
                "model_level": "weather_file",
                "weather_file": weather_file,
            }, f"WeatherFileReader({weather_file})"
        return None, None, f"WeatherFileReader dry-bulb returned no data for {weather_file}"
    except Exception as exc:
        return None, None, f"WeatherFileReader failed for {weather_file}: {exc}"


def _write_weather_synopsis(aps_name, reader, variables, weather_csv, debug_csv):
    _write_weather_variable_debug(variables, debug_csv)

    data, dry_bulb_var, source = _try_results_reader_weather(reader, variables)
    if data is None or len(data) == 0:
        data, dry_bulb_var, fallback_source = _try_weather_file_reader()
        source = f"{source}; fallback={fallback_source}"

    if data is None or len(data) == 0:
        print("Dry-bulb weather data missing in APS/weather file:", aps_name)
        print("Weather attempts:", source)
        return None

    arr = np.asarray(data, dtype=float)
    rpd = reader.results_per_day if reader.results_per_day else 24
    min_idx = int(np.argmin(arr))
    max_idx = int(np.argmax(arr))
    weather_rpd = int(round(len(arr) / 365.0)) if len(arr) >= 365 else int(rpd)
    max_day = int(max_idx // weather_rpd)
    adjusted_day, weekend_adjustment = _adjust_weekend_day(max_day)
    day_start = adjusted_day * int(rpd)
    day_end = min(day_start + int(rpd), 365 * int(rpd))

    exists = os.path.exists(weather_csv)
    with open(weather_csv, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if not exists:
            writer.writerow([
                "APS_File",
                "Variable",
                "Level",
                "Type",
                "Min_Val",
                "Min_Time",
                "Max_Val",
                "Max_Time",
                "Mean",
                "Max_Index",
                "Max_Day_Start_Index",
                "Max_Day_End_Index",
                "Max_Day_Weekday",
                "Adjusted_Load_Day_Weekday",
                "Weekend_Adjustment",
                "Results_Per_Day",
                "Timestep_Hours",
                "Source",
            ])
        writer.writerow([
            aps_name,
            dry_bulb_var.get("display_name", "Dry-bulb temperature"),
            dry_bulb_var.get("model_level", "weather"),
            "Temperature (C)",
            _format_float(arr[min_idx]),
            _format_vista_time(min_idx, weather_rpd),
            _format_float(arr[max_idx]),
            _format_vista_time(max_idx, weather_rpd),
            _format_float(np.mean(arr)),
            max_idx,
            day_start,
            day_end,
            _weekday_name_for_day(max_day),
            _weekday_name_for_day(adjusted_day),
            weekend_adjustment,
            rpd,
            _format_float(24.0 / float(rpd)),
            source,
        ])

    return {
        "dry_bulb_variable": dry_bulb_var,
        "max_index": max_idx,
        "day_start": day_start,
        "day_end": day_end,
        "max_time": _format_vista_time(max_idx, weather_rpd),
        "max_day": max_day,
        "adjusted_day": adjusted_day,
        "max_day_weekday": _weekday_name_for_day(max_day),
        "adjusted_day_weekday": _weekday_name_for_day(adjusted_day),
        "weekend_adjustment": weekend_adjustment,
        "results_per_day": rpd,
        "timestep_hours": 24.0 / float(rpd),
        "source": source,
    }


def _series_day_stats(data, day_start, day_end, timestep_hours, variable_name):
    day_data = np.asarray(data, dtype=float)[day_start:day_end]
    if len(day_data) == 0:
        return None
    if variable_name == "ApHVAC air supply":
        return {
            "peak": float(np.max(day_data)),
            "total": float(np.sum(day_data * timestep_hours)),
            "peak_unit": "raw APS air supply units",
            "total_unit": "raw APS air supply units-hours",
            "mean_raw": float(np.mean(day_data)),
        }
    return {
        "peak": float(np.max(day_data)) / 1000.0,
        "total": float(np.sum(day_data * timestep_hours)) / 1_000_000.0,
        "peak_unit": "kW",
        "total_unit": "MWh",
        "mean_raw": float(np.mean(day_data)),
    }


def _series_synopsis(data, results_per_day, variable_name):
    arr = np.asarray(data, dtype=float)
    if len(arr) == 0:
        return None
    min_idx = int(np.argmin(arr))
    max_idx = int(np.argmax(arr))
    if variable_name == "Chillers load":
        var_type = "Sys load (kW)"
    else:
        var_type = "Power (kW)"
    return {
        "min_val": float(arr[min_idx]) / 1000.0,
        "min_time": _format_vista_time(min_idx, results_per_day),
        "max_val": float(arr[max_idx]) / 1000.0,
        "max_time": _format_vista_time(max_idx, results_per_day),
        "mean": float(np.mean(arr)) / 1000.0,
        "type": var_type,
        "min_index": min_idx,
        "max_index": max_idx,
        "count": len(arr),
    }


def _write_building_year_synopsis(aps_name, reader, variables, synopsis_csv):
    exists = os.path.exists(synopsis_csv)
    rpd = reader.results_per_day if reader.results_per_day else 24

    with open(synopsis_csv, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if not exists:
            writer.writerow([
                "APS_File",
                "Variable",
                "Level",
                "Type",
                "Min_Val",
                "Min_Time",
                "Max_Val",
                "Max_Time",
                "Mean",
                "Min_Index",
                "Max_Index",
                "Results_Per_Day",
                "Count",
            ])

        for name, level in BUILDING_VARS:
            var = find_variable(variables, name, level)
            if not var:
                print("Building synopsis variable not found:", name, level)
                continue
            data = _get_reader_results(reader, var)
            if data is None:
                continue
            stats = _series_synopsis(data, rpd, name)
            if not stats:
                continue
            writer.writerow([
                aps_name,
                name,
                "Building",
                stats["type"],
                _format_float(stats["min_val"]),
                stats["min_time"],
                _format_float(stats["max_val"]),
                stats["max_time"],
                _format_float(stats["mean"]),
                stats["min_index"],
                stats["max_index"],
                rpd,
                stats["count"],
            ])


def _write_max_weather_day_loads(aps_name, reader, variables, rooms, weather_info, loads_csv):
    if not weather_info:
        return

    day_start = weather_info["day_start"]
    day_end = weather_info["day_end"]
    timestep_hours = weather_info["timestep_hours"]
    rpd = weather_info["results_per_day"]

    exists = os.path.exists(loads_csv)
    with open(loads_csv, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if not exists:
            writer.writerow([
                "APS_File",
                "Dry_Bulb_Max_Time",
                "Day_Start_Index",
                "Day_End_Index",
                "Variable",
                "Level",
                "Room",
                "Peak",
                "Total",
                "Peak_Unit",
                "Total_Unit",
                "Mean_Raw",
                "Results_Per_Day",
                "Timestep_Hours",
                "Count",
            ])

        for name, level in BUILDING_VARS:
            var = find_variable(variables, name, level)
            if not var:
                continue
            data = _get_reader_results(reader, var)
            if data is None:
                continue
            stats = _series_day_stats(data, day_start, day_end, timestep_hours, name)
            if not stats:
                continue
            writer.writerow([
                aps_name,
                weather_info["max_time"],
                day_start,
                day_end,
                name,
                "Building",
                "-",
                _format_float(stats["peak"]),
                _format_float(stats["total"]),
                stats["peak_unit"],
                stats["total_unit"],
                _format_float(stats["mean_raw"]),
                rpd,
                _format_float(timestep_hours),
                day_end - day_start,
            ])

        for name, level in ROOM_VARS:
            var = find_variable(variables, name, level)
            if not var:
                continue
            for room_id, room_name in rooms:
                data = reader.get_room_results(
                    room_id,
                    var["aps_varname"],
                    var["display_name"],
                    var["model_level"],
                )
                if data is None:
                    continue
                stats = _series_day_stats(data, day_start, day_end, timestep_hours, name)
                if not stats:
                    continue
                writer.writerow([
                    aps_name,
                    weather_info["max_time"],
                    day_start,
                    day_end,
                    name,
                    "Room",
                    room_name,
                    _format_float(stats["peak"]),
                    _format_float(stats["total"]),
                    stats["peak_unit"],
                    stats["total_unit"],
                    _format_float(stats["mean_raw"]),
                    rpd,
                    _format_float(timestep_hours),
                    day_end - day_start,
                ])


def extract_detailed_aps_results(project, aps_name, output_csv, run_idx=None):
    """
    Read detailed APS variables before the original utility deletes the APS file.

    Units match the comparison script:
    - Building/room gains and energy-like values:
      peak = kW, total = MWh using timestep hours.
    - ApHVAC air supply:
      peak = raw APS units, total = raw APS units-hours.
    """
    aps_label = f"Para_run_{run_idx}.aps" if run_idx is not None else aps_name
    aps_path = Path(project.path, "Vista", aps_name)
    if not aps_path.exists():
        aps_path = Path(aps_name)
    if not aps_path.exists():
        print("Detailed APS extraction skipped, file not found:", aps_name)
        return

    _wait_for_readable_file(aps_path)

    reader = None
    try:
        reader = iesve.ResultsReader()
        reader.open_aps_data(str(aps_path))

        variables = reader.get_variables()
        rpd = reader.results_per_day if reader.results_per_day else 24
        timestep_hours = 24.0 / float(rpd)
        rooms = _normalise_room_list(reader.get_room_list())

        max_weather_dir = Path(project.path, "max weather")
        max_weather_dir.mkdir(exist_ok=True)
        weather_info = _write_weather_synopsis(
            aps_label,
            reader,
            variables,
            str(max_weather_dir / "weather_dry_bulb_synopsis.csv"),
            str(max_weather_dir / "weather_variable_debug.csv"),
        )
        _write_building_year_synopsis(
            aps_label,
            reader,
            variables,
            str(max_weather_dir / "building_loads_year_synopsis.csv"),
        )
        _write_max_weather_day_loads(
            aps_label,
            reader,
            variables,
            rooms,
            weather_info,
            str(max_weather_dir / "building_room_loads_on_dry_bulb_max_day.csv"),
        )

        exists = os.path.exists(output_csv)
        with open(output_csv, "a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            if not exists:
                writer.writerow([
                    "APS_File",
                    "Variable",
                    "Level",
                    "Room",
                    "Peak",
                    "Total",
                    "Peak_Unit",
                    "Total_Unit",
                    "Results_Per_Day",
                    "Timestep_Hours",
                    "Count",
                ])

            for name, level in BUILDING_VARS:
                var = find_variable(variables, name, level)
                if not var:
                    print("Detailed APS variable not found:", name, level)
                    continue
                data = reader.get_results(
                    var["aps_varname"],
                    var["display_name"],
                    var["model_level"],
                )
                if data is None:
                    continue

                peak_val = float(np.max(data)) / 1000.0
                total_val = float(np.sum(data * timestep_hours)) / 1_000_000.0
                writer.writerow([
                    aps_label,
                    name,
                    "Building",
                    "-",
                    _format_float(peak_val),
                    _format_float(total_val),
                    "kW",
                    "MWh",
                    rpd,
                    _format_float(timestep_hours),
                    len(data),
                ])

            for name, level in ROOM_VARS:
                var = find_variable(variables, name, level)
                if not var:
                    print("Detailed APS variable not found:", name, level)
                    continue

                for room_id, room_name in rooms:
                    data = reader.get_room_results(
                        room_id,
                        var["aps_varname"],
                        var["display_name"],
                        var["model_level"],
                    )
                    if data is None:
                        continue

                    if name == "ApHVAC air supply":
                        peak_val = float(np.max(data))
                        total_val = float(np.sum(data * timestep_hours))
                        peak_unit = "raw APS air supply units"
                        total_unit = "raw APS air supply units-hours"
                    else:
                        peak_val = float(np.max(data)) / 1000.0
                        total_val = float(np.sum(data * timestep_hours)) / 1_000_000.0
                        peak_unit = "kW"
                        total_unit = "MWh"

                    writer.writerow([
                        aps_label,
                        name,
                        "Room",
                        room_name,
                        _format_float(peak_val),
                        _format_float(total_val),
                        peak_unit,
                        total_unit,
                        rpd,
                        _format_float(timestep_hours),
                        len(data),
                    ])

        print("Detailed APS results appended:", output_csv)

    finally:
        if reader is not None:
            try:
                reader.close()
            except Exception:
                pass


_ORIGINAL_GET_RESULTS = utils_model_mod.get_results

def install_detailed_aps_extractor(project, inputs):
    """
    Keep the original simulation process unchanged by wrapping only the existing
    result extraction call. Safe for repeated queued runs.
    """
    param_name = "_".join(inputs.keys())
    output_csv = os.path.join(project.path, f"Para_sim_detailed_{param_name}.csv")
    if os.path.exists(output_csv):
        try:
            os.remove(output_csv)
        except Exception:
            pass

    def get_results_with_detailed_extract(project_arg, aps_name, results_list):
        output = _ORIGINAL_GET_RESULTS(project_arg, aps_name, results_list)
        # Include the parameter so rows from different queue items can be told apart
        idx = f"{param_name}_{utils_parametric.CURRENT_RUN_LABEL}"
        try:
            extract_detailed_aps_results(project_arg, aps_name, output_csv, run_idx=idx)
        except Exception as exc:
            print("Detailed APS extraction failed:", exc)
        return output

    utils_parametric.utils_model_mod.get_results = get_results_with_detailed_extract
    utils_model_mod.get_results = get_results_with_detailed_extract
    print("Detailed APS extraction enabled:", output_csv)

# Main loop
if __name__ == "__main__":

    # Get the current project
    project = iesve.VEProject.get_current_project()

    # Archive the project before we run parametric changes to the model
    print('Archiving project ...')
    project_folder = project.path
    time_stamp = datetime.now().strftime("%d%m%Y_%H%M%S")
    path = Path(project_folder, 'Backups', f'{project.name}_{time_stamp}.zip')
    project.archive_project(str(path), False)
    print('Project archived to project backups folder')

    ### Define the output metrics
    # For df column names use snake_case. Spaces are not permitted, example coded list
    # Summary entries:
    # 'Gas_MWh',
    # 'Elec_MWh',
    # 'Gas_kWh/m2',
    # 'Elec_kWh/m2'
    # 'Boilers_MWh',
    # 'Chillers_MWh',
    # 'Boilers_kWh/m2',
    # 'Chillers_kWh/m2'
    # 'CE_kgCO2/m2',
    # 'UK_BER_kgCO2/m2',
    # 'EUI_kWh/m2'
    # 'Ta_max_degC',
    # 'Boiler_max_kW',
    # 'Chiller_max_kW'

    # Energy end use breakdown entries:
    #'Interior_lighting_kWh/m2',
    #'Exterior_lighting_kWh/m2',
    #'Space_heating_(gas)_kWh/m2',
    #'Space_heating_(elec)_kWh/m2',
    #'Space_cooling_kWh/m2',
    #'Pumps_kWh/m2',
    #'Fans_interior_kWh/m2',
    #'DHW_heating_kWh/m2',
    #'Receptacle_equipment_kWh/m2',
    #'Elevators_escalators_kWh/m2',
    #'Data_center_equipment_kWh/m2',
    #'Cooking_(gas)_kWh/m2',
    #'Cooking_(elec)_kWh/m2',
    #'Refrigeration_kWh/m2',
    #'Wind_PV_kWh/m2'

    outputs = [
                'Gas_MWh',
                'Elec_MWh',
                'Gas_kWh/m2',
                'Elec_kWh/m2',
                'Boilers_MWh',
                'Chillers_MWh',
                'Boilers_kWh/m2',
                'Chillers_kWh/m2',
                'CE_kgCO2/m2',
                'UK_BER_kgCO2/m2',
                'EUI_kWh/m2',
                'Ta_max_degC',
                'Boiler_max_kW',
                'Chiller_max_kW',

                'Interior_lighting_kWh/m2',
                'Exterior_lighting_kWh/m2',
                'Space_heating_(gas)_kWh/m2',
                'Space_heating_(elec)_kWh/m2',
                'Space_cooling_kWh/m2',
                'Pumps_kWh/m2',
                'Fans_interior_kWh/m2',
                'DHW_heating_kWh/m2',
                'Receptacle_equipment_kWh/m2',
                'Elevators_escalators_kWh/m2',
                'Data_center_equipment_kWh/m2',
                'Cooking_(gas)_kWh/m2',
                'Cooking_(elec)_kWh/m2',
                'Refrigeration_kWh/m2',
                'Wind_PV_kWh/m2'
                ]

    ### Define the simulation choice
    # 0 is run_simulation() i.e. Apache
    # 1 is run_compliance_simulation () i.e. UK Part L
    route = 0

    ### Define loads sims (asp_file must be defined)
    # True for ON, False for off. Set to False for UK Compliance
    loads_on = False

    ### Apache simulation settings: keep identical to the manual runs' dialog
    # Set here so every run uses them, whatever the dialog was left at.
    # 'Apply Diversity Factors for internal gains' has no API option: keep it
    # ticked in the Apache Simulation dialog.
    sim_options = {
        'suncast': True,
        'macroflo': False,
        'radiance': False,
        'HVAC': True,
        'HVAC_filename': 'Basecase_HVAC_2.2.26.asp',
        'aux_ventilation': True,
        'nat_ventilation': True,
        'start_day': 1, 'start_month': 1,
        'end_day': 31, 'end_month': 12,
        'simulation_timestep': iesve.time_step.ten_minutes,
        'reporting_interval': iesve.reporting_interval.sixty_minutes,
        'preconditioning_days': 10,
    }
    iesve.ApacheSim().set_options(sim_options)
    print('Apache options in effect:', iesve.ApacheSim().get_options())

    ### Set the model to edit
    #   The Real model is index 0 in the project.models list
    model_index = 0

    ### Start at scenario 0; do not add a separate untouched basecase run
    run_base_control = False

    ### Rebuild adjacencies after construction changes / restores
    # Needed only if the model uses inner volumes and the constructions differ in
    # thickness. Leave False otherwise (matches manual Apache runs).
    utils_model_mod.REBUILD_ADJACENCIES = False

    ### Define the queue of parametric runs (one variable per item)
    # The FIRST value (index 0) in EVERY input list MUST be the basecase value.
    # After each scenario, those first values are re-applied to reset the model.
    # Comment/uncomment or add any parameter dicts to the queue
    parametric_queue = [
            #{'building_orientation': [0, 45, 90]},
            #{'wall_construction': ['BASEEW00','BASEEW01','BASEEW02']},
            #{'roof_construction': [ 'BASERF00', 'BASERF01','BASERF02']},           
            #{'gen_lighting_gain': ['lpd_15','lpd_10','lpd_5']}, # Lighting Power Density
            #{'computer_gain': ['com_15','com_10','com_5']}, # Equipment Power Density
            #{'room_heating_setpoint': [19.0, 21.0, 22.0]}, # Heating setpoint
            #{'room_cooling_setpoint': [23.0,28.0]}, # Cooling setpoint
            #{'room_heating_setpoint': [19.0, 21.0], 'room_cooling_setpoint': [25.0, 26.0]}, # Combined setpoints
            #{'weather_file': ['IND_Bmangalore_432950_ISHRAE.epw', 'L2020_ASHRAE_1A_VERYHOT_HUMID.epw', '2020_ASHRAE_2A_HOT_HUMID.epw']}, # Weather file
            {'asp_file': ['Basecase_HVAC_2.2.26.asp', 'Basecase_HVAC_2.2.26_CSP_24.asp','Basecase_HVAC_2.2.26_CSP_26.asp']}, # ASP HVAC file
            {'ext_wall_glazing': [30,50,90]},
            {'window_construction': ['EXTW1','EXTW11','EXTW111']}
        ]

    # The max weather CSVs are appended per run; clear them so this queue's rows are
    # not mixed with rows from earlier sessions
    for old_csv in Path(project_folder, 'max weather').glob('*.csv'):
        old_csv.unlink()

    total_runs = len(parametric_queue)
    print(f"\n=======================================================")
    print(f" STARTING AUTOMATED PARAMETRIC QUEUE ({total_runs} RUNS TOTAL)")
    print(f"=======================================================\n")

    for item_idx, inputs in enumerate(parametric_queue, 1):
        param_name = "_".join(inputs.keys())
        print(f"\n" + "=" * 65)
        print(f" QUEUE RUN [{item_idx}/{total_runs}]: {param_name}")
        print(f" Inputs: {inputs}")
        print("=" * 65 + "\n")

        # Configure detailed APS extraction for this run
        install_detailed_aps_extractor(project, inputs)

        # Create dataframe of scenarios
        scenarios_df = utils_parametric.scenarios(inputs)
        scenarios_output_name = os.path.join(project_folder, f'Scenarios_{param_name}.xlsx')
        scenarios_df.to_excel(scenarios_output_name)

        # Run parametric simulations
        simulations_output_name = os.path.join(project_folder, f'Para_sim_summary_{param_name}.csv')
        try:
            utils_parametric.simulations(
                project,
                model_index,
                route,
                loads_on,
                scenarios_df,
                simulations_output_name,
                outputs,
                run_base_control=run_base_control
            )
        finally:
            # Always put the basecase back, even if a simulation errors or is stopped
            print(f"\n[Reset] Restoring basecase after {param_name}...")
            utils_parametric.reset_changes(project, model_index, scenarios_df)

        # Cooldown delay between queue runs to release file locks & allow state to settle
        if item_idx < total_runs:
            print(f"[Cooldown] Waiting 10 seconds before starting next queue item to ensure clean baseline settlement...")
            for sec in range(10, 0, -1):
                time.sleep(1)
            print("[Cooldown] Complete. Starting next queue run...\n")

    print("\n" + "=" * 65)
    print(" ALL QUEUED PARAMETRIC RUNS COMPLETED")
    print("=" * 65)
