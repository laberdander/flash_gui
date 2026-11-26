"""Periodic table (Z, symbol, standard atomic weight) and chemical formula parsing."""
from __future__ import annotations

import re

_DATA = """
1 H 1.008; 2 He 4.002602; 3 Li 6.94; 4 Be 9.0121831; 5 B 10.81; 6 C 12.011; 7 N 14.007;
8 O 15.999; 9 F 18.998403163; 10 Ne 20.1797; 11 Na 22.98976928; 12 Mg 24.305; 13 Al 26.9815385;
14 Si 28.085; 15 P 30.973761998; 16 S 32.06; 17 Cl 35.45; 18 Ar 39.948; 19 K 39.0983;
20 Ca 40.078; 21 Sc 44.955908; 22 Ti 47.867; 23 V 50.9415; 24 Cr 51.9961; 25 Mn 54.938044;
26 Fe 55.845; 27 Co 58.933194; 28 Ni 58.6934; 29 Cu 63.546; 30 Zn 65.38; 31 Ga 69.723;
32 Ge 72.630; 33 As 74.921595; 34 Se 78.971; 35 Br 79.904; 36 Kr 83.798; 37 Rb 85.4678;
38 Sr 87.62; 39 Y 88.90584; 40 Zr 91.224; 41 Nb 92.90637; 42 Mo 95.95; 43 Tc 98.0;
44 Ru 101.07; 45 Rh 102.90550; 46 Pd 106.42; 47 Ag 107.8682; 48 Cd 112.414; 49 In 114.818;
50 Sn 118.710; 51 Sb 121.760; 52 Te 127.60; 53 I 126.90447; 54 Xe 131.293; 55 Cs 132.90545196;
56 Ba 137.327; 57 La 138.90547; 58 Ce 140.116; 59 Pr 140.90766; 60 Nd 144.242; 61 Pm 145.0;
62 Sm 150.36; 63 Eu 151.964; 64 Gd 157.25; 65 Tb 158.92535; 66 Dy 162.500; 67 Ho 164.93033;
68 Er 167.259; 69 Tm 168.93422; 70 Yb 173.045; 71 Lu 174.9668; 72 Hf 178.49; 73 Ta 180.94788;
74 W 183.84; 75 Re 186.207; 76 Os 190.23; 77 Ir 192.217; 78 Pt 195.084; 79 Au 196.966569;
80 Hg 200.592; 81 Tl 204.38; 82 Pb 207.2; 83 Bi 208.98040; 84 Po 209.0; 85 At 210.0;
86 Rn 222.0; 87 Fr 223.0; 88 Ra 226.0; 89 Ac 227.0; 90 Th 232.0377; 91 Pa 231.03588;
92 U 238.02891; 1 D 2.014101778; 1 T 3.01604928
"""

# symbol -> (Z, A).  D and T are deuterium / tritium.
ELEMENTS: dict[str, tuple[int, float]] = {}
for _item in _DATA.replace("\n", " ").split(";"):
    _z, _s, _a = _item.split()
    ELEMENTS[_s] = (int(_z), float(_a))

SYMBOLS = list(ELEMENTS)


def symbol_for(Z: int, A: float | None = None) -> str:
    """Best matching symbol for Z (and A, to tell H/D/T apart)."""
    cands = [s for s, (z, _) in ELEMENTS.items() if z == Z]
    if not cands:
        return "?"
    if A is None:
        return cands[0]
    return min(cands, key=lambda s: abs(ELEMENTS[s][1] - A))


def parse_formula(formula: str) -> list[tuple[str, float]]:
    """'C5H8O2' -> [('C', 5), ('H', 8), ('O', 2)]. Parentheses are not supported."""
    f = formula.replace(" ", "")
    tokens = re.findall(r"([A-Z][a-z]?)(\d*\.?\d*)", f)
    if not tokens or "".join(s + n for s, n in tokens) != f:
        raise ValueError(f"Cannot parse formula '{formula}' (use e.g. C5H8O2)")
    out: dict[str, float] = {}
    for sym, num in tokens:
        if sym not in ELEMENTS:
            raise ValueError(f"Unknown element '{sym}'")
        out[sym] = out.get(sym, 0.0) + (float(num) if num else 1.0)
    return list(out.items())
