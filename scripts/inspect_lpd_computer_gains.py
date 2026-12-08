"""Run inside IES VE's Python environment to inspect gains without changing the model.

Prints gain definitions, duplicate names, in-use template assignments, and room
gain data where the installed VE API exposes it. No simulations or writes occur.
Values and units are printed exactly as returned by VE; names are not treated
as evidence of power density. Room data availability varies by VE version.
"""

from collections import Counter
from pprint import pformat

import iesve
    

def read_attr(obj, name):
    try:
        value = getattr(obj, name)
        return value if not callable(value) else None
    except Exception:
        return None


def gain_data(gain):
    if isinstance(gain, dict):
        return gain
    try:
        return gain.get()
    except Exception as exc:
        return {"READ_ERROR": str(exc)}


def gain_name(gain, data):
    return str(read_attr(gain, "name") or data.get("name", "<unnamed>"))


def relevant(gain, data):
    name = gain_name(gain, data).lower()
    return (
        name.startswith(("lpd_", "com_"))
        or "light" in name
        or "computer" in name
        or data.get("type_val") in (
            iesve.LightingGain_type.general,
            iesve.EnergyGain_type.computers,
        )
    )


def print_gain(gain, index):
    data = gain_data(gain)
    if not isinstance(data, dict):
        print("  [{}] Unexpected gain data: {}".format(index, pformat(data)))
        return
    print("  [{}] {}".format(index, gain_name(gain, data)))
    for attr in ("id", "guid", "uid", "reference"):
        value = read_attr(gain, attr)
        if value is not None:
            print("      {}: {}".format(attr, value))
    # Include every field so power, units, schedules and fractions are visible
    # without assuming a particular version's field names.
    for key in sorted(data, key=str):
        print("      {}: {}".format(key, pformat(data[key])))


def print_assignments(owner, label):
    print("\n{}".format(label))
    getter = getattr(owner, "get_casual_gains", None)
    if not callable(getter):
        print("  UNAVAILABLE: this API object does not expose get_casual_gains().")
        return
    try:
        gains = getter()
        gains = list(gains.values()) if isinstance(gains, dict) else list(gains)
    except Exception as exc:
        print("  UNAVAILABLE: {}".format(exc))
        return
    count = 0
    for index, gain in enumerate(gains, 1):
        data = gain_data(gain)
        if isinstance(data, dict) and ("READ_ERROR" in data or relevant(gain, data)):
            print_gain(gain, index)
            count += 1
    if not count:
        print("  No matching lighting/computer gains returned.")


def main():
    project = iesve.VEProject.get_current_project()
    print("READ-ONLY LIGHTING / COMPUTER GAIN INSPECTION")
    print("Project: {}".format(project.name))
    print("Values below are raw VE fields. Check units and profiles, not just names.")

    print("\n=== PROJECT GAIN DEFINITIONS ===")
    gains = list(project.casual_gains())
    selected_names = []
    for index, gain in enumerate(gains, 1):
        data = gain_data(gain)
        if isinstance(data, dict) and ("READ_ERROR" in data or relevant(gain, data)):
            print_gain(gain, index)
            selected_names.append(gain_name(gain, data))
    print("\n=== DUPLICATE GAIN NAMES ===")
    duplicates = {name: count for name, count in Counter(selected_names).items() if count > 1}
    if duplicates:
        for name, count in sorted(duplicates.items()):
            print("  {}: {} definitions (name-based lookup is ambiguous)".format(name, count))
    else:
        print("  None found among matching gains.")

    print("\n=== IN-USE THERMAL TEMPLATE ASSIGNMENTS ===")
    for key, template in project.thermal_templates(True).items():
        print_assignments(template, "Template: {} [key={}]".format(
            read_attr(template, "name") or "<unnamed>", key))

    print("\n=== REAL MODEL ROOM GAIN DATA ===")
    print("Room API data may contain local assignments rather than resolved template values.")
    print("UNAVAILABLE does not mean zero gain; check that room in VE manually.")
    for body in project.models[0].get_bodies(False):
        if body.type != iesve.VEBody_type.room:
            continue
        label = "Room: {} [id={}, subtype={}]".format(
            read_attr(body, "name") or "<unnamed>",
            read_attr(body, "id"), read_attr(body, "subtype"))
        try:
            room_data = body.get_room_data()
        except Exception as exc:
            print("\n{}\n  UNAVAILABLE: {}".format(label, exc))
            continue
        print_assignments(room_data, label)

    print("\nInspection complete. No model settings were changed; no simulations were started.")


if __name__ == "__main__":
    main()
