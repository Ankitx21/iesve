# IESVE parametric automation

Python scripts that run IESVE parametric simulations (one parameter at a time, basecase +
one change) in place of manual runs, and check that the script results match manual runs.

The scripts run only inside IESVE (VE 2026, *Tools > Python*): the `iesve` module is not
available in normal Python.

## Folders

| Folder | What it holds |
|---|---|
| `v1/` | Version 1: IES's `parametric_sensitivity.py` with custom value lists and detailed-variable CSV output. `utils_*.py` are unchanged IES copies. |
| `scripts/` | The working scripts. Keep all files together; VE runs them from this folder. |
| `reference/ies_original_2026/` | IES's unmodified Genetic & parametric scripts, to diff our edits against. |
| `results/<date>/` | Summary CSVs from script runs, kept so value changes are tracked over time. |

The IES model (`IESVE_50_ZONE_MODEL/`), APS files and zips are not in git (APS files are
~470 MB each; GitHub's limit is 100 MB per file).

## Running parametric simulations

1. Open the model in VE and set the Apache simulation options as for a manual run.
2. In `scripts/parametric_main_script.py`, edit `parametric_queue`. The **first value of
   every list must be the basecase value**: it is re-applied to reset the model after
   each scenario.
3. Run `parametric_main_script.py` from VE's Python. Outputs land in the project folder:
   `Para_sim_summary_<parameter>.csv`, `Para_sim_detailed_<parameter>.csv` and the
   `max weather/` CSVs.

## Checking against manual runs

1. Save the manual runs' APS files in the project's `Vista` folder.
2. List them in `MANUAL_RUNS` in `scripts/compare_with_manual.py` (APS file name ->
   parameter and value).
3. With the model at its basecase, run `compare_with_manual.py` from VE. It writes
   `manual_vs_script.csv` with the manual value, the script value and the % difference
   for every metric, flagging anything over 0.5%.
4. Copy the summary CSVs and `manual_vs_script.csv` into `results/<date>/` and commit.
