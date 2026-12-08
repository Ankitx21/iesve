# How the edited parametric script works, and how it differs from IES's baseline

Covers the four files in `edited_script_by_Ankit/IESVE_Ankit_main_Script/` (identical to
`scripts/` in this repo): `parametric_main_script.py`, `utils_parametric.py`,
`utils_model_mod.py`, `utils_baseline.py`. The baseline is described in
[how_the_baseline_script_works.md](how_the_baseline_script_works.md).

## 1. The run, step by step

`parametric_main_script.py`, `__main__`:

1. `project.archive_project(Backups/<name>_<time>.zip, False)`: model backup (no results).
2. Settings: 29 output metrics (same list as IES), `route = 0` (Apache), `loads_on = False`,
   `model_index = 0`, `run_base_control = False`, `REBUILD_ADJACENCIES = False`.
3. `parametric_queue`: a list of one-parameter dicts, e.g.
   `{'ext_wall_glazing': [30, 50, 90]}`. First value of each list = basecase.
   Current queue: `asp_file` (3 files), `ext_wall_glazing` (30/50/90),
   `window_construction` (EXTW1/EXTW11/EXTW111).
4. For each queue item:
   1. `install_detailed_aps_extractor()`: deletes the old `Para_sim_detailed_<param>.csv`,
      then replaces `utils_model_mod.get_results` with a wrapper that calls the original
      and then `extract_detailed_aps_results()` on the same APS, **before** the APS is
      deleted.
   2. `utils_parametric.scenarios()` builds the run table, saved as
      `Scenarios_<param>.xlsx`.
   3. `utils_parametric.simulations(..., run_base_control=False)` runs every row (below).
   4. `finally: reset_changes()`: re-applies the first row (basecase), even after an error.
   5. 10 s pause before the next item.

`utils_parametric.simulations()`, for each row:

1. (Snapshot SunCast restore: skipped, no snapshot is passed.)
2. `apply_model_modifications(row)`: edits the live model.
3. `_simulate_once()`:
   - results name is the fixed `<project>.aps` (`_run_paths`); deletes any existing
     `Vista/<project>.aps` and `Vista/<project>.asp` first, so an old file can't be read
     by mistake;
   - `sim.set_options(results_filename=...)`;
   - only if `loads_on`: sets the HVAC network (row `asp_file`, or a generated
     cooling-setpoint ASP), runs room/zone loads and sizing, waits 10 s;
   - `sim.run_simulation(queue_to_tasks=True)` (queued, returns at once);
   - waits for the APS to appear, then retries opening it `rb+` until the lock is
     released, then 3 s more (all within 900 s from the start of the wait);
   - if the run was queued and the file appeared: `get_results()` (the wrapper), then 5 s.
4. Records outputs (or `None` on failure) plus `sim_ok`, and rewrites
   `Para_sim_summary_<param>.csv` after every run.
5. Deletes `Vista/<project>.aps`, `Vista/<project>.asp`, `SunCast/<project>.shd`,
   `SunCast/<project>.gsk`.
6. Re-applies the first row to put the model back to the basecase, waits 2 s.

## 2. How data is extracted and saved

### Summary metrics: `utils_model_mod.get_results()` (unchanged from IES)
Same API calls, unit conversions and floor-area rule as the baseline (see baseline doc
section 4). Output file: `Para_sim_summary_<param>.csv`, one row per run, plus `sim_ok`.

### Detailed results: `extract_detailed_aps_results()` (new)
Opens the run's APS a second time with `ResultsReader.open_aps_data(path)` and reads:

- `get_variables()`: all variables in the APS; matched by display name + level with
  `find_variable()`.
- `results_per_day`: time step; `timestep_hours = 24 / rpd` (1 h at 60 min reporting).
- `get_room_list()`: `(name, id, area, volume)` per room, reordered to `(id, name)`.

Variables read:

| List | Variables | API |
|---|---|---|
| `BUILDING_VARS` | ApHVAC distr fans energy, Equip electricity, ApHVAC distr pumps energy, ApHVAC heat rej fans/pumps energy, Chillers energy, Lights electricity, Total electricity (level `e`); Chillers load (level `l`) | `get_results(aps_varname, display_name, level)` |
| `ROOM_VARS` | ApHVAC air supply, Infiltration lat gain, Solar gain, Infiltration gain, People latent gain, Conduction gain (external walls, ground/exposed floors, external windows, roofs), People gain (level `z`) | `get_room_results(room_id, ...)` for every room |

Conversions (values in the APS are W per interval):
- peak = `max / 1000` kW
- total = `sum(values * timestep_hours) / 1e6` MWh
- ApHVAC air supply: left in raw APS units (peak, and units x hours)

Files written:

| File | Content | Written |
|---|---|---|
| `Para_sim_detailed_<param>.csv` | year peak and total per building variable and per room x room variable | appended per run; deleted at start of each queue item |
| `max weather/weather_dry_bulb_synopsis.csv` | dry-bulb min/max/mean, time of max, the "max day" | appended, **never cleared** |
| `max weather/weather_variable_debug.csv` | list of weather-like variables in the APS | overwritten each run |
| `max weather/building_loads_year_synopsis.csv` | year min/max/mean (kW) and their times for `BUILDING_VARS` | appended, never cleared |
| `max weather/building_room_loads_on_dry_bulb_max_day.csv` | peak and total of building and room variables on the max day | appended, never cleared |

### The "max dry-bulb day" logic (`_write_weather_synopsis`)
1. Finds the dry-bulb series. It tries `get_weather_results` / `get_results` with the variable
   found in `get_variables()`, then a list of guessed names, then `get_all_weather_results`,
   then the weather file itself through `WeatherFileReader.get_results(3, 1, 365)`.
   In the existing outputs the first attempt worked (`get_weather_results(variable match)`).
2. Takes the hour of the annual maximum (Mumbai: 38.65 C at 20:00 on 18 May).
3. If that day is a Saturday it uses the Friday; a Sunday, the Monday (to avoid weekend
   occupancy). Weekdays come from the **2025 calendar** (1 Jan = Wednesday).
4. The day's index range is used to slice every variable for the max-day CSV.

Times are labelled by `_format_vista_time(index)`: index 0 = `00:00,01/Jan`, i.e. the
start of the interval.

## 3. Model-change functions: what was changed versus IES

`get_results`, `summary_vars_map`, `get_end_use_map`, orientation (apart from `float()`),
weather, ApSys, setpoints, air exchanges, NCM, openable area, glazing %, layer edits,
shades, PV and `set_sim_options` are **the same as IES**. The changes:

| Function | IES baseline | Edited |
|---|---|---|
| `find_gain` / `revise_gain` | finds by name; replaces every gain of the type | finds by name **and type** (or exact ID); raises an error if not found, before changing anything; replaces only the first matching gain per template |
| `change_opaque_construction` | rooms only (`subtype == room`) | all room-type bodies **including plenums/voids** (`get_all_thermal_zones`) |
| `change_glazed_construction` | every opening on every surface | **openings on external walls only** (not internal windows, rooflights) |
| `rebuild_adjacencies` | always called after construction / layer changes | only when `REBUILD_ADJACENCIES = True` (set False in main) |
| U-value loops | can loop forever | max 2000 steps, prints achieved U |
| `room_cooling_setpoint` | template setpoint only | template setpoint **plus** a generated `<base>_CSP_<x>.asp` (below) set as the HVAC file |
| new: `get_base_asp_file`, `detect_base_cooling_setpoint`, `clone_asp_with_cooling_setpoint`, `get_or_create_setpoint_asp` | n/a | see below |

### The generated cooling-setpoint ASP files
`clone_asp_with_cooling_setpoint()` edits the binary ApacheHVAC `.asp` file directly:
- finds 8-byte doubles equal to the base setpoint preceded by `2.0` or a fixed byte pattern
  (and not by `20.0`), and overwrites them with the new setpoint;
- changes values equal to `base/2` near certain byte patterns to `target/2` (labelled
  "supply air / coil leaving temperature");
- scales the `MC20: min FAN flow` value by `1 - 0.0818 x (target - base)` and the matching
  value after `MC3: Zone VAV cooling airflow control`.

The byte patterns and the 0.0818 factor are not from IES; they are fitted to this model.
This is not how a setpoint edited by hand in ApacheHVAC is saved, so the results can't be
assumed to match a manual run. (Used only when `room_cooling_setpoint` is in the queue.)

## 4. `utils_baseline.py`: written but not used

`BasecaseSnapshot` records construction assignments per surface/opening, layer properties,
template setpoints and gains, weather, orientation, and backs up
`<project>.aps/.asp/.shd/.gsk`; `restore()` puts them back and `verify()` checks them.
**`parametric_main_script.py` never creates a snapshot**, so `simulations()` and
`reset_changes()` use the IES-style reset (re-apply the first list value). Also, per the
VE 2026 API, `VESurface.get_properties()` has no construction key and
`get_constructions()` includes opening constructions, so its per-surface read would not
be reliable as written.

## 5. Side-by-side summary

| Topic | IES baseline (`parametric_sensitivity.py`) | Edited script |
|---|---|---|
| Structure | one dict of lists, loop over keys | queue of one-key dicts (same idea) |
| Results file | `Para_run_<n>.aps` | `<project>.aps`, deleted before each run |
| Old-results protection | none (must delete manually) | deletes old APS/ASP before each run |
| Wait for completion | file exists + 2 s | file exists + unlock check + 3 s |
| Failed run | row left at 0.0 | row `None`, `sim_ok = False` |
| Between runs | no reset (each row overwrites) | basecase re-applied after every run |
| After each list | reset to first value | reset to first value in `finally` |
| SunCast files | deleted after each run | deleted after each run |
| Summary metrics | `get_results` | same `get_results` |
| Extra outputs | none | detailed per-room CSV + max-weather-day CSVs |
| Constructions | rooms only; all openings; rebuild always | + plenums; ext-wall openings; rebuild off |
| Cooling setpoint | template only | template + binary-patched ASP |

## 6. Issues found

1. **Max-weather CSVs mix runs.** They are appended and never cleared, and runs are
   labelled `Para_run_0/1/2` in every queue item, so rows from different parameters and
   sessions cannot be told apart (35 copies of `Para_run_0` in the current file).
2. **The current queue's CSP files don't exist** (`Basecase_HVAC_2.2.26_CSP_24.asp`,
   `_CSP_26.asp`), so `asp_file` runs 1 and 2 will fail.
3. **Run 0 is not the untouched model** when the parameter redraws geometry:
   `ext_wall_glazing` run 0 calls `set_percent_wall_glazing(30)`, which redraws the
   windows; after the queue item the model keeps the redrawn 30 % windows, not the
   originals. The same applies to `window_construction` (EXTW1 is put on every external
   window).
4. **Constructions may be assigned differently from a manual run**: plenums included,
   rooflights and internal windows excluded, adjacencies not rebuilt. Each must match the
   manual method (rebuild depends on inner volumes; the wall and roof options differ in
   thickness by up to 370 mm).
5. **900 s limit.** If a queued run takes longer than 15 min to create its APS, the row is
   marked failed while VE keeps simulating in the background, and the next scenario
   starts while that run may still be going.
6. **"Completed" is a guess.** The unlock check assumes Apache locks the APS while writing;
   if it doesn't, a partly written file could be read. `apache/status.json`
   (`{"status":"succeeded"}`) may be a more reliable completion signal (to be checked).
7. **Weekday of the max day** uses the 2025 calendar; Apache's own day-of-week for 1 January
   (set in the VE) may differ, which would pick a different "weekday" day.
8. **Time labels** mark the start of each interval (`20:00` = 20:00-21:00); VistaPro may
   label the same value differently.
9. **VE version.** The cached `.pyc` files were compiled by Python 3.12, while VE 2026 on
   this machine uses Python 3.13; the scripts were last run in another VE version
   (probably VE 2025). Script and manual runs must use the same VE version.
10. **Silent zeros.** As in IES, any metric that fails to read is stored as 0, not flagged.
