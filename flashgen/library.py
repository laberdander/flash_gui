"""Material library: built-in entries plus the user's own (~/.flashgen/materials.yaml)."""
from __future__ import annotations

import copy
import os

import yaml

from .elements import ELEMENTS
from .model import Element, Material, _from_plain, _to_plain

USER_FILE = os.path.join(os.path.expanduser("~"), ".flashgen", "materials.yaml")


def _el(sym: str, frac: float) -> Element:
    z, a = ELEMENTS[sym]
    return Element(symbol=sym, Z=z, A=a, fraction=frac)


def _compound(name, label, rho, parts, table):
    m = Material(name=name, label=label, rho=rho, eos_table=table, op_file=table,
                 elements=[_el(s, f) for s, f in parts])
    m.update_from_elements()
    return m


BUILTIN: dict[str, Material] = {
    "Aluminium (Al)": Material(name="al", label="Aluminium", A=26.9815386, Z=13.0, rho=2.7,
                               eos_table="al-imx-003.cn4", op_file="al-imx-003.cn4"),
    "Helium (He, gas)": Material(name="he", label="Helium", A=4.002602, Z=2.0, Zmin=None,
                                 rho=1.0e-06, eos_table="he-imx-005.cn4",
                                 op_file="he-imx-005.cn4"),
    "Polystyrene (CH)": _compound("ch", "Polystyrene (CH)", 1.05, [("C", 1), ("H", 1)], "ch.cn4"),
    "PMMA (C5H8O2)": _compound("pmma", "PMMA (C5H8O2)", 1.18,
                               [("C", 5), ("H", 8), ("O", 2)], "pmma.cn4"),
    "Carbon (C)": Material(name="c", label="Carbon", A=12.011, Z=6.0, rho=2.2,
                           eos_table="c.cn4", op_file="c.cn4"),
    "Beryllium (Be)": Material(name="be", label="Beryllium", A=9.012, Z=4.0, rho=1.85,
                               eos_table="be.cn4", op_file="be.cn4"),
    "Copper (Cu)": Material(name="cu", label="Copper", A=63.546, Z=29.0, rho=8.96,
                            eos_table="cu.cn4", op_file="cu.cn4"),
    "Gold (Au)": Material(name="au", label="Gold", A=196.96657, Z=79.0, rho=19.3,
                          eos_table="au.cn4", op_file="au.cn4"),
    "Ideal gas (eos_gam)": Material(name="gas", label="Ideal gas", A=1.0, Z=1.0, Zmin=None,
                                    gamma=5.0 / 3.0, rho=1.0e-06, eos_type="eos_gam",
                                    use_opacity=False, eos_table="", op_file=""),
}


def load_user(path: str = USER_FILE) -> dict[str, Material]:
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except FileNotFoundError:
        return {}
    return {k: _from_plain(Material, v) for k, v in data.items()}


def save_user(entries: dict[str, Material], path: str = USER_FILE) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump({k: _to_plain(v) for k, v in entries.items()}, f,
                       sort_keys=False, allow_unicode=True)


def all_entries(path: str = USER_FILE) -> dict[str, Material]:
    """Built-in entries first, then user entries (marked with a star)."""
    out = {k: copy.deepcopy(v) for k, v in BUILTIN.items()}
    for k, v in load_user(path).items():
        out["★ " + k] = v
    return out
