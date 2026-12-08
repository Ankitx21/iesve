"""
==================================
Parametric sensitivity simulations
==================================

Module description
------------------
Parametric simulation tool for sensitivity analyses; requires parametric_utils.py

This script operates on the current model. Each independent model change list is a
single variable sensitivity analysis; a simulation is run for each input in each
independent model change list. The script can be run for one or many lists each
execution of the script; thus an individual analysis or a mass individual analyses; the
script resets the model to the index[0] parameter after each independent model change
list so that all independent model change lists start from the same model state (the
exception is shade geometry which cannot be reset).

Plan each sensitivity analysis; pick the model change list variables with good reason and
carefully set the range and number of inputs (10 ordinates is considered sensible for a
regression analysis; however for the statsmodel lib used in chart_sensitivity.py 20 are
required).

The independent model change lists are defined by the user; these are of two types:
numeric or by-reference; only numeric changes can have meaningful regression applied.
Examples are given in the script; notice that you can use functions in-line to generate
the numeric lists (start, stop, step).

The script loops through each list of independent model changes and for each list
generates a csv output file. If you want the current model state to be included as a
baseline include it in the lists at index[0].

The script can be used for compliance actual/proposed etc models.

The output csv files contain the scenario run #, model changes and multiple output
metrics; this is saved after each iteration so that the results are safe should
a simulation error occur.

The csv can be viewed & processed in Excel e.g. using sort. The csv can be edited e.g.
deleting rows or output metric columns that are not wanted then charted using
chart_sensitivity.py. As multiple output metrics can be defined the sensitivity
simulations can be used to study multiple sensitivities e.g. CO2. heating, cooling,
max Ta etc.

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

import os
import re
import csv
import iesve
import importlib
import numpy as np
import utils_parametric as utils_parametric
from datetime import datetime
from pathlib import Path

# Reload pu to pick up any edits in the current session
importlib.reload(utils_parametric)


# ---------------------------------------------------------------------------------------
# v1 addition: detailed results of the variables below, saved for every run to
# <project folder>/<input>_detailed.csv. Simulation logic is unchanged: the extraction
# runs inside get_results, i.e. after IES's own results are read and before the APS is
# deleted.
# ---------------------------------------------------------------------------------------

# (VistaPro display name, model level): e = building energy, l = building loads, z = room
BUILDING_VARS = [
    ('ApHVAC distr fans energy', 'e'),
    ('Equip electricity', 'e'),
    ('ApHVAC distr pumps energy', 'e'),
    ('ApHVAC heat rej fans/pumps energy', 'e'),
    ('Chillers energy', 'e'),
    ('Lights electricity', 'e'),
    ('Total electricity', 'e'),
    ('Chillers load', 'l'),
]

ROOM_VARS = [
    ('ApHVAC air supply', 'z'),
    ('Infiltration lat gain', 'z'),
    ('Solar gain', 'z'),
    ('Infiltration gain', 'z'),
    ('People latent gain', 'z'),
    ('Conduction gain - external walls', 'z'),
    ('Conduction gain - ground/exposed floors', 'z'),
    ('Conduction gain - external windows', 'z'),
    ('Conduction gain - roofs', 'z'),
    ('People gain', 'z'),
]

DETAILED_HEADER = ['Run', 'APS_File', 'Parameter', 'Value', 'Variable', 'Level', 'Room',
                   'Peak', 'Total', 'Peak_Unit', 'Total_Unit']


def find_variable(variables, name, level):
    """Find a variable in the APS variable list by display name and model level"""
    for variable in variables:
        if variable['display_name'] == name and variable['model_level'] == level:
            return variable
    return None


def peak_total(data, timestep_hours, name):
    """Annual peak (kW) and total (MWh) from values in W.
    ApHVAC air supply is left in the APS file's own units."""
    if name == 'ApHVAC air supply':
        return (float(np.max(data)), float(np.sum(data)) * timestep_hours,
                'APS units', 'APS units x h')
    return (float(np.max(data)) / 1000.0, float(np.sum(data)) * timestep_hours / 1e6,
            'kW', 'MWh')


def write_detailed_results(aps_name, item, values, output_csv):
    """Append peak and total of BUILDING_VARS and ROOM_VARS (every room) to output_csv"""
    match = re.search(r'Para_run_(\d+)\.aps', aps_name)
    run = int(match.group(1)) if match else ''
    value = values[run] if match else ''

    rows = []
    results = iesve.ResultsReader()
    results.open_aps_data(aps_name)
    try:
        variables = results.get_variables()
        timestep_hours = 24.0 / results.results_per_day

        for name, level in BUILDING_VARS:
            var = find_variable(variables, name, level)
            if var is None:
                print('Variable not in results file:', name, level)
                continue
            data = results.get_results(var['aps_varname'], var['display_name'], level)
            if data is None:
                continue
            rows.append([run, aps_name, item, value, name, 'Building', '-',
                         *peak_total(data, timestep_hours, name)])

        rooms = results.get_room_list()     # (room name, room ID, area, volume)
        for name, level in ROOM_VARS:
            var = find_variable(variables, name, level)
            if var is None:
                print('Variable not in results file:', name, level)
                continue
            for room in rooms:
                data = results.get_room_results(room[1], var['aps_varname'],
                                                var['display_name'], level)
                if data is None:
                    continue
                rows.append([run, aps_name, item, value, name, 'Room', room[0],
                             *peak_total(data, timestep_hours, name)])
    finally:
        results.close()

    new_file = not os.path.exists(output_csv)
    with open(output_csv, 'a', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        if new_file:
            writer.writerow(DETAILED_HEADER)
        writer.writerows(rows)


_original_get_results = utils_parametric.utils_model_mod.get_results


def install_detailed_extraction(item, values, output_csv):
    """Make get_results also save the detailed results for this input list"""
    if os.path.exists(output_csv):
        os.remove(output_csv)

    def get_results_and_detailed(project, aps_name, results_list):
        output = _original_get_results(project, aps_name, results_list)
        try:
            write_detailed_results(aps_name, item, values, output_csv)
        except Exception as exc:
            print('Detailed results not saved for', aps_name, ':', exc)
        return output

    utils_parametric.utils_model_mod.get_results = get_results_and_detailed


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

    # Define the independent model change lists in a dict
    # Example coded dict entries [list 1 ...n]; comment-out inputs not required
    inputs = {}

    # Type any values you want, in any order, e.g. [0, 50, 90, 45].
    # The FIRST value of each list must be the basecase: the model is reset to it
    # after the list has run.
    # (A range still works if wanted: np.arange(start, stop, step).tolist())

    # ... numeric inputs
    inputs['building_orientation'] = [0, 50, 90, 45]
    #inputs['room_heating_setpoint'] = [19.0, 21.0, 22.0]
    #inputs['room_cooling_setpoint'] = [25.0, 26.0, 28.0]
    #inputs['apsys_scop'] = [0.7, 0.8, 0.9]
    #inputs['apsys_sseer'] = [2.0, 2.5, 3.0]
    #inputs['sys_free_cooling'] = [4.0, 5.0]
    #inputs['ncm_terminal_sfp'] = [0.1, 0.5]            # NCM only
    #inputs['ncm_localexhaust_sfp'] = [0.1, 0.5]        # NCM only
    #inputs['ncm_light_pho_parasit'] = [0.01, 0.05]     # NCM only
    #inputs['ncm_light_occ_parasit'] = [0.01, 0.05]     # NCM only
    #inputs['window_openable_area'] = [25.0, 30.0, 35.0]
    #inputs['ext_wall_glazing'] = [30, 50, 90]
    #inputs['wall_const_u_value'] = [0.2, 0.3, 0.4, 0.5]
    #inputs['window_const_u_value'] = [1.0, 1.2, 1.5]
    #inputs['roof_const_u_value'] = [0.1, 0.2, 0.3]
    #inputs['floor_const_u_value'] = [0.1, 0.2, 0.3]
    #inputs['outer_pane_transmittance'] = [0.2, 0.3, 0.4]
    #inputs['outer_pane_reflectance'] = [0.6, 0.8]
    #inputs['local_shade_overhang'] = [-0.05, -0.05, -0.05, 0.05, 0.05, 0.05, 0.05, 0.05,
    # 0.05, 0.05, 0.05, 0.05, 0.05, 0.05, 0.05, 0.05, 0.05, 0.05, 0.05, 0.05] # NB. cumulative
    #inputs['local_shade_depth'] = = [-0.05, -0.05, -0.05, 0.05, 0.05, 0.05, 0.05, 0.05,
    # 0.05, 0.05, 0.05, 0.05, 0.05, 0.05, 0.05, 0.05, 0.05, 0.05, 0.05, 0.05] # NB. cumulative
    #inputs['pv_area'] = [10.0, 50.0, 100.0]

    # gains - new 103053
    # air exchanges inc infil - new 31587

    # ... string id by integer index (maps to id, name or filename)
    #inputs['weather_file'] = ['LondonDSY2020H.fwt', 'LondonDSY2050H.fwt', 'LondonDSY2080H.fwt']
    #inputs['ap_system'] = ['SYST0001', 'SYST0002', 'SYST0003']
    #inputs['infiltration_rate'] = ['Infiltration 0.5', 'Infiltration 0.75']
    #inputs['gen_lighting_gain'] = ['General Lighting 5','General Lighting 10']
    #inputs['computer_gain'] = ['Computers 3','Computers 5']
    #inputs['wall_construction'] = ['STD_WAL2','STD_WAL3']
    # inputs['window_construction'] = ['STD_EXT1','STD_EXT2']
    #inputs['roof_construction'] = ['STD_ROO1', 'STD_ROO2']
    #inputs['floor_construction'] = ['STD_FLO2', 'STD_FLO3']
    #inputs['asp_file'] = ['CAV.asp', 'VAV.asp', 'UFAD.asp']

    # Define the simulation choice
    # 0 is run_simulation() i.e. Apache
    # 1 is run_compliance_simulation () i.e. UK Part L
    route = 0

    # Define loads sims (asp_file must be defined)
    # True for ON, False for off. Set to False for UK Compliance
    loads_on = False

    # Set the model to edit
    #   The Real model is index 0 in the project.models list
    #   The Real, Actual & Proposed models are the same model; actual/proposed room model
    #   data is updated following edits in accordance with relevant compliance rules
    model_index = 0

    # Loop thru each model change list and process each sensitivity analysis
    # save each analysis to a separate csv file named after the input list
    for item in inputs:

        # Make dict of item
        single = {item: inputs[item]}

        # Create dataframe of scenarios
        scenarios_df = utils_parametric.scenarios(single)

        # v1: save detailed results of each run to <project folder>/<input>_detailed.csv
        install_detailed_extraction(item, inputs[item],
                                    project_folder + str(item) + '_detailed.csv')

        # Run parametric simulations
        simulations_output_name = project_folder + str(item) + '.csv'
        utils_parametric.simulations(project,
                                     model_index,
                                     route,
                                     loads_on,
                                     scenarios_df,
                                     simulations_output_name,
                                     outputs)

        # Reset model back to index[0] state ready for the next model change list
        utils_parametric.reset_changes(project, model_index, scenarios_df)
