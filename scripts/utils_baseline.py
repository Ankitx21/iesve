"""
=====================================
Basecase snapshot / restore - utilities
=====================================

Module description
------------------
Takes a snapshot of the basecase model BEFORE any parametric change is made, and puts
the model back to exactly that state after every scenario.

Why this exists
---------------
The original reset re-applied the first value of each input list. That does not
restore the basecase when:
  - the U-value functions edit the construction layers in the project construction
    database (thickness / cavity resistance). Those edits are permanent and the
    0.01 step loop overshoots, so going 2.0 -> 0.5 -> 2.0 never lands exactly on
    the original layer thickness.
  - different rooms / surfaces had different wall, roof or window constructions in
    the basecase; re-applying one ID to every surface wipes out that mix.
  - the first list value is not the basecase value.

What is captured
----------------
  1. Construction assignments      per body / surface / opening (with a per-body
                                   fallback when a per-surface read is not available)
  2. Construction layer properties opaque layer thickness, glazing cavity resistance,
                                   outer pane transmittance / reflectance
  3. Thermal template settings     heating / cooling setpoints, casual gains
  4. Weather file, building orientation (when the API can read them)
  5. Simulation support files      Vista\\<project>.aps/.asp, SunCast\\<project>.shd/.gsk

Glazing % (ext_wall_glazing) and local shade geometry cannot be read back through the
API; those still fall back to re-applying the first list value (see WARNING printed).
"""

import os
import shutil
import iesve
from pathlib import Path

import utils_model_mod


# --------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------

def _safe(fn, default=None):
    try:
        return fn()
    except Exception:
        return default


def _construction_exists(cdb_project, cid, c_class):
    constr = _safe(lambda: cdb_project.get_construction(cid, c_class))
    if constr is None:
        return None
    try:
        constr.is_editable          # raises RuntimeError if the id is not present
        return constr
    except RuntimeError:
        return None


def _read_surface_construction(surface):
    """Best-effort read of the construction id assigned to a surface.
    Different VE versions expose this differently, so several routes are tried."""
    readers = (
        lambda: surface.get_properties().get('construction'),
        lambda: surface.get_properties().get('construction_id'),
        lambda: surface.get_construction(),
        lambda: surface.get_constructions()[0],
    )
    for reader in readers:
        value = _safe(reader)
        if isinstance(value, str) and value:
            return value
    return None


def _read_opening_construction(opening):
    readers = (
        lambda: opening.get_properties().get('construction'),
        lambda: opening.get_properties().get('construction_id'),
        lambda: opening.get_construction(),
    )
    for reader in readers:
        value = _safe(reader)
        if isinstance(value, str) and value:
            return value
    return None


def _body_key(body):
    return str(_safe(lambda: body.id, id(body)))


def _assigned_ids(body):
    ids = []
    for item in _safe(lambda: body.get_assigned_constructions(), []) or []:
        ids.append(str(item[0]) if isinstance(item, (list, tuple)) else str(item))
    return ids


# --------------------------------------------------------------------------------------
# snapshot class
# --------------------------------------------------------------------------------------

class BasecaseSnapshot:

    SIM_FILES = ('aps', 'asp', 'shd', 'gsk')

    def __init__(self, project, model_index, backup_dir_name='_parametric_basecase_backup'):
        self.project = project
        self.model_index = model_index
        self.model = project.models[model_index]
        self.cdb = utils_model_mod.get_cdb_project()
        self.backup_dir = Path(project.path, backup_dir_name)
        self.warnings = []

        print('\n[Snapshot] Capturing basecase state ...')
        self._capture_constructions()
        self._capture_layers()
        self._capture_templates()
        self._capture_weather_and_orientation()
        self._backup_sim_files()
        self.fingerprint = self._fingerprint()
        print(f'[Snapshot] Done: {len(self.surface_constr)} surfaces, '
              f'{len(self.opening_constr)} openings, {len(self.layer_state)} construction '
              f'layers, {len(self.template_state)} templates recorded.')
        for w in self.warnings:
            print('[Snapshot] WARNING:', w)

    # ---------------------------------------------------------------- constructions
    def _capture_constructions(self):
        self.surface_constr = {}      # (body, surf_idx) -> cid
        self.opening_constr = {}      # (body, surf_idx, opening_id) -> cid
        self.body_constr_ids = {}     # body -> [cid, ...]  (fallback)
        unread_surfaces = 0

        for body in utils_model_mod.get_all_thermal_zones(self.model):
            bkey = _body_key(body)
            self.body_constr_ids[bkey] = _assigned_ids(body)
            for s_idx, surface in enumerate(body.get_surfaces()):
                cid = _read_surface_construction(surface)
                if cid:
                    self.surface_constr[(bkey, s_idx)] = cid
                else:
                    unread_surfaces += 1
                for opening in _safe(lambda: surface.get_openings(), []) or []:
                    oid = _safe(lambda: opening.get_id())
                    ocid = _read_opening_construction(opening)
                    if oid is not None and ocid:
                        self.opening_constr[(bkey, s_idx, oid)] = ocid

        self.per_surface_ok = unread_surfaces == 0
        if not self.per_surface_ok:
            self.warnings.append(
                f'{unread_surfaces} surfaces: per-surface construction could not be read '
                'by this VE version; using per-room fallback (restores correctly when each '
                'room has one wall / one roof / one floor / one window construction).')

    def _fallback_id_for(self, bkey, c_class, category=None):
        """Per-body fallback: the single base construction of this class/category."""
        matches = []
        for cid in self.body_constr_ids.get(bkey, []):
            constr = _construction_exists(self.cdb, cid, c_class)
            if constr is None:
                continue
            if category is not None:
                cat = _safe(lambda: constr.get_properties()['category'])
                if cat != category:
                    continue
            matches.append(cid)
        matches = list(dict.fromkeys(matches))
        return matches[0] if len(matches) == 1 else None

    def restore_constructions(self, which=('wall', 'roof', 'floor', 'window')):
        surf_map = {
            'wall':  (iesve.VESurface_type.ext_wall,     iesve.element_categories.wall),
            'roof':  (iesve.VESurface_type.roof,         iesve.element_categories.roof),
            'floor': (iesve.VESurface_type.ground_floor, iesve.element_categories.ground_floor),
        }
        opaque = iesve.construction_class.opaque
        glazed = iesve.construction_class.glazed
        cache = {}

        def get_constr(cid, c_class):
            key = (cid, c_class)
            if key not in cache:
                cache[key] = _construction_exists(self.cdb, cid, c_class)
            return cache[key]

        skipped = 0
        for body in utils_model_mod.get_all_thermal_zones(self.model):
            bkey = _body_key(body)
            for s_idx, surface in enumerate(body.get_surfaces()):

                # opaque surfaces
                for name in which:
                    if name not in surf_map:
                        continue
                    s_type, category = surf_map[name]
                    if surface.type != s_type:
                        continue
                    cid = self.surface_constr.get((bkey, s_idx)) or \
                          self._fallback_id_for(bkey, opaque, category)
                    constr = get_constr(cid, opaque) if cid else None
                    if constr is None:
                        skipped += 1
                        continue
                    body.assign_construction(constr, surface)

                # openings (windows)
                if 'window' in which:
                    for opening in _safe(lambda: surface.get_openings(), []) or []:
                        oid = _safe(lambda: opening.get_id())
                        cid = self.opening_constr.get((bkey, s_idx, oid)) or \
                              self._fallback_id_for(bkey, glazed)
                        constr = get_constr(cid, glazed) if cid else None
                        if constr is None:
                            continue
                        try:
                            body.assign_construction_to_opening(constr, surface, oid)
                        except Exception:
                            pass

        if skipped:
            print(f'[Restore] WARNING: {skipped} surfaces could not be restored '
                  '(room has more than one base construction of that type and the '
                  'per-surface read is unavailable).')

        if utils_model_mod.REBUILD_ADJACENCIES:
            self.model.rebuild_adjacencies()

    # ---------------------------------------------------------------- layers (U-value edits)
    def _capture_layers(self):
        self.layer_state = {}   # (cid, class, layer_idx) -> {prop: value}
        active = set(utils_model_mod.get_active_constructions(self.model))
        for c_class, is_opaque in ((iesve.construction_class.opaque, True),
                                   (iesve.construction_class.glazed, False)):
            for cid in _safe(lambda: self.cdb.get_construction_ids(c_class), []) or []:
                if cid not in active:
                    continue
                constr = _construction_exists(self.cdb, cid, c_class)
                if constr is None:
                    continue
                for idx, layer in enumerate(_safe(lambda: constr.get_layers(), []) or []):
                    state = {}
                    material = _safe(lambda: layer.get_material(is_opaque))
                    if is_opaque:
                        t = _safe(lambda: layer.get_properties()['thickness'])
                        if t is not None:
                            state['thickness'] = t
                    elif material is None:        # glazing cavity
                        r = _safe(lambda: layer.get_properties(iesve.uvalue_types.iso)['resistance'])
                        if r is not None:
                            state['resistance'] = r
                    else:                          # glazing pane
                        props = _safe(lambda: material.get_properties(), {}) or {}
                        for k in ('transmittance', 'outside_reflectance'):
                            if k in props:
                                state['material:' + k] = props[k]
                    if state:
                        self.layer_state[(cid, c_class, idx)] = state

    def restore_layers(self):
        for (cid, c_class, idx), state in self.layer_state.items():
            constr = _construction_exists(self.cdb, cid, c_class)
            if constr is None:
                continue
            layers = constr.get_layers()
            if idx >= len(layers):
                continue
            layer = layers[idx]
            layer_props = {k: v for k, v in state.items() if not k.startswith('material:')}
            mat_props = {k.split(':', 1)[1]: v for k, v in state.items() if k.startswith('material:')}
            if layer_props:
                _safe(lambda: layer.set_properties(layer_props))
            if mat_props:
                is_opaque = c_class == iesve.construction_class.opaque
                material = _safe(lambda: layer.get_material(is_opaque))
                if material is not None:
                    _safe(lambda: material.set_properties(mat_props))

    # ---------------------------------------------------------------- thermal templates
    def _capture_templates(self):
        self.template_state = {}
        for template in utils_model_mod.get_thermal_templates(self.project):
            name = _safe(lambda: template.name, str(id(template)))
            rc = _safe(lambda: template.get_room_conditions(), {}) or {}
            gains = {}
            for gain in list(template.get_casual_gains()):
                g = gain.get()
                gains.setdefault(g['type_val'], []).append({'id': g['id'], 'name': gain.name})
            self.template_state[name] = {'room_conditions': dict(rc), 'gains': gains}

    def restore_templates(self, keys):
        for template in utils_model_mod.get_thermal_templates(self.project):
            name = _safe(lambda: template.name, str(id(template)))
            base = self.template_state.get(name)
            if base is None:
                continue
            rc = base['room_conditions']
            changes = {}
            if 'room_heating_setpoint' in keys:
                for k in ('heating_setpoint', 'heating_setpoint_twovalue_main_setpoint'):
                    if k in rc:
                        changes[k] = rc[k]
            if 'room_cooling_setpoint' in keys:
                for k in ('cooling_setpoint', 'cooling_setpoint_twovalue_main_setpoint'):
                    if k in rc:
                        changes[k] = rc[k]
            if changes:
                _safe(lambda: template.set_room_conditions(changes))

            gain_types = []
            if 'gen_lighting_gain' in keys:
                gain_types.append(iesve.LightingGain_type.general)
            if 'computer_gain' in keys:
                gain_types.append(iesve.EnergyGain_type.computers)
            for gtype in gain_types:
                originals = []
                for reference in base['gains'].get(gtype, []):
                    g = utils_model_mod.find_gain(self.project, reference['name'],
                                                  expected_type=gtype, gain_id=reference['id'])
                    if g is None:
                        raise ValueError(f'Cannot restore baseline gain {reference}: definition missing.')
                    originals.append(g)
                for gain in list(template.get_casual_gains()):
                    if gain.get()['type_val'] == gtype:
                        template.remove_gain(gain)
                for g in originals:
                    template.add_gain(g)
            template.apply_changes()

    # ---------------------------------------------------------------- weather / orientation
    def _capture_weather_and_orientation(self):
        self.weather_file = None
        try:
            loc = iesve.VELocate()
            loc.open_wea_data()
            self.weather_file = loc.get().get('weather_file')
            _safe(lambda: loc.close())
        except Exception:
            pass
        self.orientation = _safe(lambda: iesve.VEGeometry.get_building_orientation())

    # ---------------------------------------------------------------- sim files
    def _sim_file_paths(self):
        name = self.project.name
        return {
            'aps': Path(self.project.path, 'Vista', f'{name}.aps'),
            'asp': Path(self.project.path, 'Vista', f'{name}.asp'),
            'shd': Path(self.project.path, 'SunCast', f'{name}.shd'),
            'gsk': Path(self.project.path, 'SunCast', f'{name}.gsk'),
        }

    def _backup_sim_files(self):
        self.backup_dir.mkdir(exist_ok=True)
        self.backed_up = {}
        for key, path in self._sim_file_paths().items():
            if path.exists():
                dest = self.backup_dir / path.name
                shutil.copy2(path, dest)
                self.backed_up[key] = (dest, path)
        print(f'[Snapshot] Basecase sim files backed up: {sorted(self.backed_up)}')

    def delete_run_files(self, kinds=('aps', 'asp', 'shd', 'gsk')):
        """Delete files produced by a parametric run."""
        for key, path in self._sim_file_paths().items():
            if key not in kinds:
                continue
            try:
                os.remove(path)
            except Exception:
                pass

    def restore_sim_files(self, kinds=('aps', 'asp', 'shd', 'gsk')):
        """Put the basecase files back exactly as they were.
        Before a run only the SunCast files are restored (kinds=('shd', 'gsk')) so that
        the results file does not already exist when the simulation is launched."""
        for key, (dest, original) in self.backed_up.items():
            if key not in kinds:
                continue
            try:
                shutil.copy2(dest, original)
            except Exception as exc:
                print(f'[Restore] Could not restore {original.name}: {exc}')

    # ---------------------------------------------------------------- fingerprint / verify
    def _fingerprint(self):
        fp = {'bodies': {}, 'u_values': {}}
        for body in utils_model_mod.get_all_thermal_zones(self.model):
            fp['bodies'][_body_key(body)] = sorted(_assigned_ids(body))
        for c_class in (iesve.construction_class.opaque, iesve.construction_class.glazed):
            for cid in set(utils_model_mod.get_active_constructions(self.model)):
                constr = _construction_exists(self.cdb, cid, c_class)
                if constr is not None:
                    u = _safe(lambda: constr.get_u_factor(iesve.uvalue_types.iso))
                    if u is not None:
                        fp['u_values'][cid] = round(float(u), 4)
        return fp

    def verify(self, label=''):
        now = self._fingerprint()
        problems = []
        for bkey, ids in self.fingerprint['bodies'].items():
            if now['bodies'].get(bkey) != ids:
                problems.append(f'room {bkey}: base {ids} now {now["bodies"].get(bkey)}')
        for cid, u in self.fingerprint['u_values'].items():
            if now['u_values'].get(cid) != u:
                problems.append(f'construction {cid}: base U={u} now U={now["u_values"].get(cid)}')
        templates = {template.name: template
                     for template in utils_model_mod.get_thermal_templates(self.project)}
        for name, base in self.template_state.items():
            try:
                expected = sorted(ref['id'] for refs in base['gains'].values() for ref in refs)
                actual = sorted(gain.get()['id'] for gain in templates[name].get_casual_gains())
                if actual != expected:
                    problems.append(f'template {name}: base gain IDs {expected}, now {actual}')
            except Exception as exc:
                problems.append(f'template {name}: cannot verify gains: {exc}')
        if problems:
            print(f'[Verify {label}] BASECASE MISMATCH ({len(problems)} items):')
            for p in problems[:25]:
                print('   ', p)
            return False
        print(f'[Verify {label}] Basecase constructions, U-values and gain assignments match the snapshot.')
        return True

    # ---------------------------------------------------------------- full restore
    def restore(self, keys, first_row=None):
        """Restore everything that the given input keys can change.

        Args:
            keys (iterable[str]) : input names used in this parametric item
            first_row            : df row used as fallback for inputs that cannot be
                                   snapshotted (glazing %, shades, pv, ncm, etc.)
        """
        keys = set(keys)

        if keys & {'wall_const_u_value', 'roof_const_u_value', 'floor_const_u_value',
                   'window_const_u_value', 'outer_pane_transmittance',
                   'outer_pane_reflectance'}:
            self.restore_layers()

        which = []
        if 'wall_construction' in keys:
            which.append('wall')
        if 'roof_construction' in keys:
            which.append('roof')
        if 'floor_construction' in keys:
            which.append('floor')
        if 'window_construction' in keys or 'ext_wall_glazing' in keys:
            which.append('window')

        if keys & {'room_heating_setpoint', 'room_cooling_setpoint',
                   'gen_lighting_gain', 'computer_gain'}:
            self.restore_templates(keys)

        if 'weather_file' in keys and self.weather_file:
            utils_model_mod.revise_weather_file(self.project, self.weather_file)

        if 'building_orientation' in keys:
            if self.orientation is not None:
                utils_model_mod.revise_bldg_orientation(self.project, self.orientation)
            elif first_row is not None:
                utils_model_mod.revise_bldg_orientation(self.project, first_row.building_orientation)

        # Inputs that cannot be read back: re-apply first list value (must be the base!)
        not_snapshotted = keys - {
            'wall_const_u_value', 'roof_const_u_value', 'floor_const_u_value',
            'window_const_u_value', 'outer_pane_transmittance', 'outer_pane_reflectance',
            'wall_construction', 'roof_construction', 'floor_construction',
            'window_construction', 'room_heating_setpoint', 'room_cooling_setpoint',
            'gen_lighting_gain', 'computer_gain', 'weather_file', 'building_orientation'}
        if not_snapshotted and first_row is not None:
            print(f'[Restore] {sorted(not_snapshotted)} cannot be read back from the model; '
                  're-applying the FIRST list value - make sure it is the basecase value.')
            utils_model_mod.apply_model_modifications(
                self.project, self.model, list(not_snapshotted), first_row)

        # constructions last: glazing % redraws windows, so windows must be re-assigned after
        if which:
            self.restore_constructions(which)

        # cooling setpoint also swaps the ApacheHVAC file; point back to the base network
        if 'room_cooling_setpoint' in keys:
            base_asp = utils_model_mod.get_base_asp_file(self.project)
            if base_asp:
                _safe(lambda: utils_model_mod.set_sim_options(os.path.basename(base_asp)))
