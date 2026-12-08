# How the IES baseline parametric script works

Reference notes on IES's "Genetic & parametric analysis scripts 2026.0"
(`reference/ies_original_2026/`), the `iesve` API calls they use, what happens to the
simulation files during a run, and the instructions IES gives for successful runs.
API details are from VE 2026's own stub (`C:\Program Files\IES\VE 2026\apps\ve_python_stub\iesve\__init__.pyi`)
and the IES API examples (`apps\Scripts\api_examples`).

## 1. Files and what each one does

| File | Role |
|---|---|
| `parametric_uncertainty.py` | Entry script. Builds **every combination** of the input lists (`itertools.product`) and runs them all into one `Para_sim_table.csv`. Does not reset the model at the end. |
| `parametric_sensitivity.py` | Entry script. Runs **each input list on its own** (one-variable-at-a-time), one CSV per list (`<input>.csv`), and resets to the list's first value after each list. This is the pattern our script follows. |
| `utils_parametric.py` | `scenarios()` builds the run table; `simulations()` runs the loop (apply change, simulate, wait, read results, delete files); `reset_changes()` re-applies the first row. |
| `utils_model_mod.py` | One function per model change (`revise_*`, `change_*`, `set_*`), the results reader `get_results()`, and the dispatcher `apply_model_modifications()`. |
| `ga_so.py`, `ga_mo.py`, `utils_genetic.py` | Genetic-algorithm optimisation; same simulate/read/delete loop, single results file `Para_run.aps`. |
| `charting/*.py` | Plots from the CSVs; no `iesve` use. |

Both entry scripts first call `project.archive_project(<project>/Backups/<name>_<time>.zip, False)`
(model only; `False` excludes results files).

## 2. The simulation loop (`utils_parametric.simulations`)

For each scenario row:

1. `apply_model_modifications(project, model, df.columns, row)`: edits the live model.
   Changes are **not** undone between rows: each row overwrites the previous one, so every
   row must set every changed input.
2. File names (route 0 = Apache):
   - results: `Vista/Para_run_<n>.aps`
   - HVAC copy: `Vista/Para_run_<n>.asp`
   - shading: `SunCast/<project>.shd`, `SunCast/<project>.gsk`
3. `sim.set_options(results_filename='Para_run_<n>.aps')`.
4. Only if `loads_on`: `sim.set_hvac_network(row.asp_file)`, `run_room_zone_loads()`,
   `run_loads_sizing()`, `sleep(10)` (IES bug ref 103555: load file names need a delay).
5. `sim.run_simulation(queue_to_tasks=True)`. This **queues** the run in the Parallel
   Simulation Manager and returns at once; `True` means "queued", not "finished".
6. Waits until `Para_run_<n>.aps` exists (max 900 s), then `sleep(2)`.
7. If `thermal_result == True`: `get_results()` reads the APS; the row is written to the CSV
   (CSV re-saved after every run so results survive a crash); `sleep(2)` (10 s for UK
   compliance).
8. Deletes the APS, the `.asp` copy **and the SunCast `.shd`/`.gsk`**.

Route 1 (UK Part L) uses `run_compliance_simulation()` with fixed names
`a_(Part L2 2013)_<project>.aps` / `n_(...)`.

## 3. What happens to each file during a run

| File | Where | What happens |
|---|---|---|
| **APS** (`.aps`) | `Vista/<results_filename>` | Output. Apache writes the hourly (per reporting interval) results here. ~470 MB for this 50-zone model. Name comes from `results_filename`. |
| **ASP, input** | project root (`Basecase_HVAC_2.2.26.asp`) | The ApacheHVAC network used by the run, chosen by the `HVAC_filename` option. Changed only by `set_sim_options()` (`set_options(HVAC_filename=...)` + `HVACNetwork.load_network(...)`, which pushes template setpoints into the network) or `set_hvac_network()`. |
| **ASP, copy** | `Vista/<results name>.asp` | Written by VE next to the APS: a copy of the network used, so VistaPro can show HVAC results. The four manual `.asp` files are byte-identical to `Basecase_HVAC_2.2.26.asp`. Deleting it does not affect the next run. |
| **SHD** (`.shd`) | `SunCast/<project>.shd` | SunCast shading results (sun-patch/insolation per surface). Used by Apache only when the `suncast` option is on. |
| **GSK** (`.gsk`) | `SunCast/<project>.gsk` | SunCast geometry file paired with the `.shd`. |

SunCast rules (from the `ApacheSim.get_options` docs and the `run_simulation` example):
- `suncast=True` + `run_simulation(queue_to_tasks=True)`: SunCast is **re-run automatically
  "if required"** before the thermal run. Same for Radiance.
- Blocking run (`queue_to_tasks=False`): SunCast/Radiance are **not** run; an existing
  `.shd`/`.ill` is used, and a missing one "may cause simulation to fail".
- Because the IES script deletes the `.shd` after every run, it relies on the queued run
  regenerating it each time. That is why IES says SunCast/Radiance "require batch mode".

Options persist: `set_options()` **saves** the Apache options file
(`apache/<project>.opt`). After a script run, the Apache Simulation dialog keeps the
script's results filename and HVAC file until changed.

## 4. Reading results (`utils_model_mod.get_results`)

`ResultsReader.open_aps_data(name)` (bare name resolves to the Vista folder). Values are
per reporting interval in W (energy, `'e'`/`'l'` levels) or kgC (carbon, `'c'`).
`divisor = results_per_day / 24` converts a sum of interval values to Wh.

| Output | API call | Conversion |
|---|---|---|
| `*_MWh` | `get_results(aps_var, vista_var, 'e')` | `sum / (1e6 * divisor)` |
| `*_kWh/m2` | same | `sum / (1000 * floor_area * divisor)` |
| `CE_kgCO2/m2`, `UK_BER` | `get_results(..., 'c')` | `sum * 44/12 / (floor_area * divisor)` (kgC to kgCO2) |
| `Ta_max_degC` | `get_all_room_results(room_id, 'Room air temperature', 'z')['Air temperature']` | max over all rooms |
| `*_max_kW` | `get_results(...)` | `max / 1000` |
| End uses (`Interior_lighting_kWh/m2` ...) | `get_energy_results(use_id=EnergyUse.prm_*, source_id=EnergySource.*)` | `sum / (1000 * floor_area * divisor)` |
| `DHW_heating_kWh/m2` | sum of six `'... DHW energy'` variables via `get_results` | same |

`floor_area` is **recalculated from the current model**: for bodies with
`type == room` and `subtype == room` (plenums/voids excluded),
`int_floor + ext_floor - floor openings - floor glazing`. It depends on the inner-volumes
setting. It is **not** the APS's own conditioned area
(`ResultsReader.get_conditioned_sizes()`), which is what VistaPro uses for per-m2 figures.
Every metric is rounded to 2 dp, and any read error is silently stored as `0`.

## 5. Model-change functions (`apply_model_modifications`)

Order of application matters: glazing % is applied **before** construction assignment.

| Input key | Function | API used | Notes |
|---|---|---|---|
| `building_orientation` | `revise_bldg_orientation` | `VEGeometry.set_building_orientation(deg)` | absolute angle, anticlockwise from north |
| `weather_file` | `revise_weather_file` | `VELocate().open_wea_data(); set({'weather_file':...}); save_and_close()` | file must be in Shared Content\Weather |
| `ap_system`, `apsys_scop/sseer`, `sys_free_cooling` | `revise_ap_systems` ... | `template.set_apache_systems`, `ap_system.set_heating/cooling` | ApSys only; in-use templates only |
| `room_heating/cooling_setpoint` | `set_heating/cooling_setpoint` | `template.set_room_conditions` + `apply_changes()` | constant or two-value setpoints only |
| `infiltration_rate` | `revise_air_exchange` | `template.remove/add_air_exchange` | by air-exchange name |
| `gen_lighting_gain`, `computer_gain` | `revise_gain` | `template.remove_gain/add_gain` | by gain **name**; replaces every gain of that type on every in-use template |
| `ext_wall_glazing` | `revise_glazing` | `room.select()` then `VEGeometry.set_percent_wall_glazing(int)` | only rooms that already have ext glazing; redraws windows; selection is never cleared |
| `wall/roof/floor_construction` | `change_opaque_construction` | `cdb.get_construction(id, opaque)`, `body.assign_construction(c, surface)` per matching surface type, then `model.rebuild_adjacencies()` | rooms only (no plenums) |
| `window_construction` | `change_glazed_construction` | `body.assign_construction_to_opening(c, surface, opening_id)` | **every opening on every surface** (ext/int windows, rooflights; failures skipped) |
| `*_const_u_value` | `revise_opaque/glazed_constr_u_value` | edits layer thickness / cavity resistance in 0.01 steps in the project construction DB | permanent edits to the construction; can overshoot |
| `outer_pane_*` | `revise_constr_layer` | `material.set_properties` | permanent edits |
| `local_shade_overhang/depth` | `revise_shade_*` | `surface.move()` | **cumulative**, cannot be reset |
| `pv_area` | `revise_pv_area` | `VERenewables.set_pv_data` | first PV panel only |
| `asp_file` | `set_sim_options` | `ApacheSim.set_options(HVAC_filename=...)`, `HVACNetwork.load_network(...)` | file must exist in the project |

## 6. IES's instructions for successful runs

From the module docstrings and API docs:

1. **Create everything you reference first** in the VE (constructions, gains, air
   exchanges, ASP networks, ApSys). The lists only reference existing items by ID / name /
   file name.
2. **Set the Apache Simulation dialog first.** Unless the script overrides it (results
   name, HVAC file), every run uses the dialog's settings: HVAC, SunCast, RadianceIES,
   MacroFlo, period, time step. Make sure setpoints across options don't clash.
3. **Use a 6-minute simulation time step** to avoid thermal instability.
4. **Run check simulations before mass runs**; make sure the model works.
5. **Put the basecase at index [0]** of each list if you want it in the results; the
   sensitivity script resets to index [0] after each list (shades excepted).
6. **Set the inner-volumes representation** first: it changes the floor area the script
   uses (UK Part L = OFF). With inner volumes ON, a construction of different thickness
   needs `model.rebuild_adjacencies()`.
7. **Name local shades** `north`/`south`/`east`/`west` (lower case) for the shade functions.
8. **SunCast and Radiance pre-sims need batch mode** (`queue_to_tasks=True`).
9. **Loads/sizing runs need `asp_file` defined**; keep `loads_on = False` for UK compliance.
10. **Delete each APS/ASP after each run**, or delete the previous `Para_run_*` files
    manually before re-running on the same project (otherwise the wait loop finds the old
    file and reads old results).
11. **Don't define changes that have no meaning together** (e.g. glazing % and shade size;
    ASP files and ApSys).
12. **Editing ApacheHVAC parameters by script can unlink data from the model**;
    `load_network` is used to push template setpoints into the network.
13. Metric units only. The script archives the model before changing it.

## 7. Where our edited script differs from the baseline

| Area | IES baseline | Our script (`scripts/`) |
|---|---|---|
| Results name | `Para_run_<n>.aps` | `<project>.aps` (fixed name, deleted before each run) |
| Wait for results | file exists + 2 s | file exists, then waits until it can be opened `rb+`, + 3 s |
| SunCast files | deleted after each run | deleted after each run (snapshot restore exists in `utils_baseline.py` but is not used) |
| Opaque constructions | rooms only | rooms **and plenums/voids** |
| Window construction | every opening | external-wall openings only |
| `rebuild_adjacencies` | always | only if `REBUILD_ADJACENCIES = True` (default off) |
| Gain lookup | by name | by name **and** type; error if missing |
| U-value loops | unbounded | max 2000 steps |
| Reset | end of each list (sensitivity) | after **every** scenario and in `finally` |
| Cooling setpoint | template only | template + generated `_CSP_<x>.asp` copy |
| Extra outputs | none | per-room/per-variable detailed CSVs and max-weather-day CSVs |
