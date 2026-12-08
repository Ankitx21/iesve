"""
==================================
Parametric Simulation - utilities
==================================

Module description
------------------
Functions for generating a list of unique parametric simulations, modifying the model,
simulating the model and returning simulation results. Required by parametric_***.py

Revised flow (basecase-safe)
----------------------------
For every parametric item:
    1. (optional) run the untouched basecase once  -> row 'base' in the csv
    2. for each scenario:
           apply change -> simulate -> read outputs -> delete run files
           -> RESTORE basecase from snapshot (constructions, layers, templates ...)
    3. restore basecase sim files (aps / asp / shd / gsk) and verify the model matches
       the snapshot

Every scenario is therefore "basecase + one change" and never builds on the previous
scenario.
"""

import os
import time
import iesve
import pandas as pd
from typing import List
from pathlib import Path
from itertools import product
import utils_model_mod

from importlib import reload
reload(utils_model_mod)

# Label of the run currently being simulated (used by the detailed APS extractor)
CURRENT_RUN_LABEL = None


def scenarios(inputs):
    """ Generates a Pandas dataframe of model revision combinations
        The combinations include one item from every list & are unique

    Args:
        inputs (dict) : {key : list (float or string)}

    Returns:
        df (pandas df) : rows of unique combinations of model revisions
    """
    scenarios = list(product(*inputs.values()))
    df = pd.DataFrame(scenarios, columns=inputs.keys())
    df.index.name = 'run'

    print('Number of scenarios generated: ', len(df))
    if len(df) > 100:
        print('NOTE: number of scenarios > 100; this may take some time')

    return df


def reset_changes(project, model_index, df, snapshot=None):
    """ Resets the model to the basecase.
        With a snapshot the exact basecase is restored; without one the old behaviour
        (re-apply list index[0]) is used.
    """
    project = iesve.VEProject.get_current_project()
    model = project.models[model_index]
    first_row = next(df.itertuples(index=True))

    print('\n Resetting model back to basecase')
    if snapshot is not None:
        snapshot.restore(df.columns, first_row)
        snapshot.restore_sim_files()
    else:
        utils_model_mod.apply_model_modifications(project, model, df.columns, first_row)


def _run_paths(project, route):
    project_folder = project.path
    if route == 0:
        # default project name so it references the same system (asp) file as manual runs
        aps_name = f'{project.name}.aps'
        aps_path = Path(project_folder, 'Vista', aps_name)
        path_list = [aps_path,
                     Path(project_folder, 'Vista', f'{project.name}.asp'),
                     Path(project_folder, 'SunCast', f'{project.name}.shd'),
                     Path(project_folder, 'SunCast', f'{project.name}.gsk')]
    elif route == 1:
        aps_name = f'a_(Part L2 2013)_{project.name}.aps'
        aps_path = Path(project_folder, 'Vista', aps_name)
        path_list = [aps_path,
                     Path(project_folder, 'Vista', f'n_(Part L2 2013)_{project.name}.aps')]
    else:
        return None, None, None
    return aps_name, aps_path, path_list


def _simulate_once(project, sim, route, loads_on, row, label, new_columns):
    """Runs one simulation on the model as it currently is and returns the outputs
    dict (or None if the simulation failed)."""
    global CURRENT_RUN_LABEL
    CURRENT_RUN_LABEL = label

    aps_name, aps_path, path_list = _run_paths(project, route)
    if aps_name is None:
        print('Route flag set incorrectly')
        return None, []

    # Make sure no old results file exists, otherwise the wait-loop below would read
    # the previous (or basecase) results instead of this run's results
    for p in path_list[:2]:
        try:
            os.remove(p)
        except Exception:
            pass

    sim.set_options(results_filename=aps_name)
    print(f'Running scenario {label} ...')

    if loads_on:
        if row is not None and hasattr(row, 'asp_file') and row.asp_file != 0:
            sim.set_hvac_network(str(row.asp_file))
        elif row is not None and hasattr(row, 'room_cooling_setpoint'):
            asp_name = utils_model_mod.get_or_create_setpoint_asp(project, row.room_cooling_setpoint)
            if asp_name:
                sim.set_hvac_network(asp_name)
        sim.run_room_zone_loads()
        sim.run_loads_sizing()
        time.sleep(10)          # 103555 get/set load file names; so use a delay

    if route == 0:
        thermal_result = sim.run_simulation(queue_to_tasks=True)
    else:
        thermal_result = sim.run_compliance_simulation()

    # Wait for the simulation task to finish and release the file lock
    print(f'Waiting for simulation task ({label}) to complete 100%...')
    start_time = time.time()
    time_out = 900
    created = True
    while not os.path.exists(aps_path):
        if time.time() - start_time > time_out:
            print('Timeout waiting for simulation file creation.')
            created = False
            break
        time.sleep(1)

    if created:
        time.sleep(2)
        while time.time() - start_time < time_out:
            try:
                with open(aps_path, 'rb+'):      # rb+ never creates an empty file
                    pass
                break
            except (PermissionError, IOError):
                time.sleep(2.0)
        time.sleep(3)

    print(f'Thermal simulation run success: {thermal_result}')
    if not (thermal_result == True and created):
        return None, path_list

    output = utils_model_mod.get_results(project, aps_name, new_columns)
    time.sleep(5 if route == 0 else 10)          # let file handles be released
    return output, path_list


def simulations(project, model_index, route, loads_on, df: pd.DataFrame,
                simulations_output_name, new_columns: List[str],
                snapshot=None, run_base_control=True):
    """ For each scenario: basecase + one change -> simulate -> results -> restore basecase

    Args:
        project (iesve object) : object
        model_index (int) : index for real, proposed model etc
        route (int) : sim (0) or compliance sim flag (1)
        loads_on (bool) : loads sims on / off
        df (pandas df) : list of scenarios & assignments
        simulations_output_name (str) : output csv file pathname
        new_columns (list (str)) : output metric names
        snapshot (BasecaseSnapshot) : basecase snapshot used to restore after each run
        run_base_control (bool) : run the untouched basecase first (row 'base')

    Returns:
        df2 (pandas df) : dataframe of scenarios with results added
    """
    project = iesve.VEProject.get_current_project()
    model = project.models[model_index]
    sim = iesve.ApacheSim()
    first_row = next(df.itertuples(index=True))

    runs = []
    if run_base_control:
        runs.append(('base', None))
    runs += [(row.Index, row) for row in df.itertuples(index=True)]

    records = []
    for label, row in runs:
        record = {'run': label}
        for column in df.columns:
            record[column] = 'BASE' if row is None else getattr(row, column)

        # Basecase SunCast files in place before every run (a geometry change such as
        # orientation / glazing re-runs SunCast itself if the presim is switched on)
        if snapshot is not None:
            snapshot.restore_sim_files(kinds=('shd', 'gsk'))

        if row is not None:
            print(f'\nApplying scenario {label} modifications to model ...')
            utils_model_mod.apply_model_modifications(project, model, df.columns, row)
        else:
            print('\nRunning untouched BASECASE control ...')

        output, path_list = _simulate_once(project, sim, route, loads_on, row, label, new_columns)

        for column in new_columns:
            record[column] = output[column] if output else None
        record['sim_ok'] = output is not None
        records.append(record)

        # Save csv after every run so results are safe
        df2 = pd.DataFrame(records).set_index('run')
        df2.to_csv(simulations_output_name, encoding='utf-8', index=True)

        # Delete run files (you asked not to keep them)
        for path in path_list:
            try:
                os.remove(path)
            except Exception:
                pass

        # Put the model back to the basecase before the next scenario
        if row is not None:
            if snapshot is not None:
                snapshot.restore(df.columns, first_row)
            else:
                utils_model_mod.apply_model_modifications(project, model, df.columns, first_row)

        time.sleep(2)

    return pd.DataFrame(records).set_index('run')
