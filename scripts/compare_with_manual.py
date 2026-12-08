"""
Compare parametric script results with manual VE runs.

Run inside IESVE (VE Python) with the project open, from this scripts folder,
after the parametric runs have written Para_sim_summary_<parameter>.csv.

For each manual APS file in <project>/Vista this reads the output metrics with the
same code the parametric script uses (utils_model_mod.get_results), finds the script
row with the same parameter value, and writes <project>/manual_vs_script.csv with the
difference for every metric. Differences above TOLERANCE_PCT are flagged.

kWh/m2 metrics use the floor area of the model as it is now, so run this with the
model at its basecase (same floor area as during the runs).
"""

import csv
import os
import importlib

import iesve
import pandas as pd
import utils_model_mod

importlib.reload(utils_model_mod)

# Manual APS file in <project>/Vista -> (parameter, value used in the script run)
MANUAL_RUNS = {
    'building_90.aps': ('building_orientation', 90),
    'roof_construction_2.aps': ('roof_construction', 'BASERF02'),
    'wall_const_2.aps': ('wall_construction', 'BASEEW02'),
    'wall_glazing_90.aps': ('ext_wall_glazing', 90),
}
TOLERANCE_PCT = 0.5


def same_value(a, b):
    try:
        return float(a) == float(b)
    except (TypeError, ValueError):
        return str(a).strip() == str(b).strip()


def main():
    project = iesve.VEProject.get_current_project()
    out_rows = []

    for aps_name, (param, value) in MANUAL_RUNS.items():
        summary_csv = os.path.join(project.path, f'Para_sim_summary_{param}.csv')
        if not os.path.exists(os.path.join(project.path, 'Vista', aps_name)):
            print('Skipped, manual APS not found:', aps_name)
            continue
        if not os.path.exists(summary_csv):
            print('Skipped, script results not found:', summary_csv)
            continue

        df = pd.read_csv(summary_csv, dtype={param: str})
        matches = df[df[param].apply(lambda v: same_value(v, value))]
        if matches.empty:
            print(f'Skipped, no script row with {param} = {value} in {summary_csv}')
            continue
        script_row = matches.iloc[0]

        metrics = [c for c in df.columns if c not in ('run', param, 'sim_ok')]
        manual = utils_model_mod.get_results(project, aps_name, metrics)

        for metric in metrics:
            script_val = float(script_row[metric])
            manual_val = float(manual[metric])
            diff = script_val - manual_val
            if manual_val:
                pct = 100.0 * diff / manual_val
            else:
                pct = 0.0 if script_val == 0 else float('inf')
            out_rows.append([aps_name, param, value, metric, manual_val, script_val,
                             round(diff, 4), round(pct, 3),
                             'OK' if abs(pct) <= TOLERANCE_PCT else 'MISMATCH'])

    out_csv = os.path.join(project.path, 'manual_vs_script.csv')
    with open(out_csv, 'w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(['Manual_APS', 'Parameter', 'Value', 'Metric', 'Manual',
                         'Script', 'Diff', 'Diff_pct', 'Status'])
        writer.writerows(out_rows)

    mismatches = [r for r in out_rows if r[-1] == 'MISMATCH']
    print(f'\n{len(out_rows)} values compared, {len(mismatches)} outside '
          f'{TOLERANCE_PCT}% tolerance. Written to {out_csv}')
    for r in mismatches:
        print(f'  {r[0]:<26} {r[3]:<28} manual={r[4]:<12} script={r[5]:<12} ({r[7]}%)')


if __name__ == '__main__':
    main()
