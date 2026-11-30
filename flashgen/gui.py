"""PyQt GUI for flashgen (HELIOS-style: one tab per topic, live geometry preview).

Start with:  python -m flashgen      (or  python -m flashgen.gui)
Units are FLASH units (cgs): cm, g/cm^3, K, s; laser power in W, intensity in W/cm^2.
"""
from __future__ import annotations

import copy
import math
import os
import sys

try:
    from PyQt6 import QtCore, QtGui, QtWidgets
    from PyQt6.QtCore import Qt
except ImportError:  # pragma: no cover
    from PyQt5 import QtCore, QtGui, QtWidgets  # type: ignore
    from PyQt5.QtCore import Qt  # type: ignore

from . import cluster, library
from .elements import ELEMENTS, SYMBOLS, parse_formula
from .generator import (generate, make_config, make_customize_prolong, make_data, make_init,
                        make_initblock, make_makefile, make_par, setup_command)
from .laser import fwhm_from_radius, radius_from_fwhm
from .model import (ED_GRID_TYPES, EOS_TABLE_TYPES, EOS_TYPES, GEOMETRIES, SHAPES, TABLE_TYPE_BY_EXT,
                    TABLE_TYPES, Beam, Element, Material, Project, Pulse, Region,
                    auto_material_name, resolve_beam, table_type_from_file)

W = QtWidgets

COLORS = ["#9e9e9e", "#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd",
          "#8c564b", "#e377c2", "#17becf", "#bcbd22"]


def ffmt(x) -> str:
    if x is None:
        return ""
    x = float(x)
    if x == 0:
        return "0"
    return f"{x:.12g}"


class FloatEdit(W.QLineEdit):
    """Line edit for floats, accepts 1e-4 notation. Empty -> None if optional."""
    def __init__(self, value=0.0, optional=False):
        super().__init__()
        self.optional = optional
        self.setValue(value)
        self.setMaximumWidth(160)

    def setValue(self, v):
        self.setText(ffmt(v))

    def value(self):
        t = self.text().strip().replace(",", ".")
        if not t and self.optional:
            return None
        try:
            return float(t)
        except ValueError:
            return None if self.optional else 0.0


def floats(text: str) -> list[float]:
    out = []
    for t in text.replace(";", " ").replace(",", " ").split():
        try:
            out.append(float(t))
        except ValueError:
            pass
    return out


def words(text: str) -> list[str]:
    return [t for t in text.replace(",", " ").split() if t]


# ----------------------------------------------------------------- geometry preview
class Preview(W.QWidget):
    def __init__(self):
        super().__init__()
        self.project: Project | None = None
        self.setMinimumSize(320, 320)

    def show_project(self, p: Project):
        self.project = p
        self.update()

    def paintEvent(self, ev):
        p = self.project
        qp = QtGui.QPainter(self)
        qp.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        qp.fillRect(self.rect(), pal.color(QtGui.QPalette.ColorRole.Base))
        if p is None or not p.materials:
            return
        colors = {m.name: QtGui.QColor(COLORS[i % len(COLORS)])
                  for i, m in enumerate(p.materials)}
        me = p.mesh
        x0, x1 = me.xmin, me.xmax
        if me.ndim == 1:
            y0, y1 = 0.0, (x1 - x0) * 0.15 or 1.0
        else:
            y0, y1 = me.ymin, me.ymax
        if x1 <= x0 or y1 <= y0:
            qp.drawText(20, 30, "Invalid domain (max <= min)")
            return
        laser2d = p.laser.enabled and me.ndim == 2 and p.laser.beams
        legend_rows = (len(p.materials) + 2) // 3 + (1 if laser2d else 0)
        legend_h = 22 * legend_rows + 10
        pad = 0.06 * max(x1 - x0, y1 - y0)       # show a bit outside the domain
        m = 60
        aw, ah = self.width() - m - 20, self.height() - m - 20 - legend_h
        s = min(aw / (x1 - x0 + 2 * pad), ah / (y1 - y0 + 2 * pad))
        ox, oy = m + pad * s, 20 + (y1 - y0 + pad) * s

        def tx(x):
            return ox + (x - x0) * s

        def ty(y):
            return oy - (y - y0) * s

        dom = QtCore.QRectF(tx(x0), ty(y1), (x1 - x0) * s, (y1 - y0) * s)
        view = dom.adjusted(-pad * s, -pad * s, pad * s, pad * s)
        qp.save()
        qp.setClipRect(dom)
        qp.fillRect(dom, colors.get(p.background, QtGui.QColor("#ccc")).lighter(150))
        for r in p.regions:
            c = colors.get(r.material, QtGui.QColor("black"))
            qp.setBrush(c)
            qp.setPen(QtGui.QPen(c.darker(150), 1))
            if me.ndim == 1:
                qp.drawRect(QtCore.QRectF(tx(r.xmin), ty(y1), (r.xmax - r.xmin) * s, (y1 - y0) * s))
            elif r.shape == "layer":
                qp.drawRect(QtCore.QRectF(tx(x0), ty(r.ymax), (x1 - x0) * s, (r.ymax - r.ymin) * s))
            elif r.shape == "rect":
                qp.drawRect(QtCore.QRectF(tx(r.xmin), ty(r.ymax), (r.xmax - r.xmin) * s,
                                          (r.ymax - r.ymin) * s))
            elif r.shape == "circle":
                qp.drawEllipse(QtCore.QPointF(tx(r.x0), ty(r.y0)), r.radius * s, r.radius * s)
        qp.restore()

        # laser rays: central, 1/e and outermost
        if laser2d:
            qp.save()
            qp.setClipRect(view)
            for b in p.laser.beams:
                try:
                    g = resolve_beam(b, me, p.laser_3d())
                except Exception:  # noqa: BLE001
                    continue
                (lx, ly), (tx_, ty_) = g.lens2d, g.target2d
                d = math.hypot(tx_ - lx, ty_ - ly)
                if d <= 0:
                    continue
                ux, uy = (tx_ - lx) / d, (ty_ - ly) / d
                nx, ny = -uy, ux
                Ls, Ts = b.lens_semi_axis_major, b.target_semi_axis_major
                R = b.radii()[0]
                ext = 2.0 * max(x1 - x0, y1 - y0) / max(d, 1e-30) + 1.0

                def ray(off_l, off_t, pen):
                    ax, ay = lx + off_l * nx, ly + off_l * ny
                    bx, by = tx_ + off_t * nx, ty_ + off_t * ny
                    ex, ey = ax + (bx - ax) * ext, ay + (by - ay) * ext
                    qp.setPen(pen)
                    qp.drawLine(QtCore.QPointF(tx(ax), ty(ay)), QtCore.QPointF(tx(ex), ty(ey)))

                red = QtGui.QColor("#e00000")
                for sgn in (-1, 1):
                    ray(sgn * Ls, sgn * Ts, QtGui.QPen(red.darker(160), 1, Qt.PenStyle.DotLine))
                    if Ts > 0:
                        ray(sgn * Ls * R / Ts, sgn * R,
                            QtGui.QPen(QtGui.QColor("#ff8c00"), 1.5, Qt.PenStyle.DashLine))
                ray(0.0, 0.0, QtGui.QPen(red, 2))
                qp.setBrush(red)
                qp.drawEllipse(QtCore.QPointF(tx(tx_), ty(ty_)), 3, 3)
            qp.restore()

        qp.setBrush(Qt.BrushStyle.NoBrush)
        qp.setPen(pal.color(QtGui.QPalette.ColorRole.Text))
        qp.drawRect(dom)
        # axes in micron
        f = qp.font()
        f.setPointSize(8)
        qp.setFont(f)
        um = 1e4
        for i in range(5):
            xv = x0 + (x1 - x0) * i / 4
            qp.drawText(QtCore.QPointF(tx(xv) - 12, view.bottom() + 14), f"{xv * um:.4g}")
            if me.ndim == 2:
                yv = y0 + (y1 - y0) * i / 4
                qp.drawText(QtCore.QPointF(4, ty(yv) + 4), f"{yv * um:.4g}")
        xl = {"cylindrical": "r [µm]", "spherical": "r [µm]"}.get(me.geometry, "x [µm]")
        yl = "z [µm]" if me.geometry == "cylindrical" else "y [µm]"
        qp.drawText(QtCore.QPointF(dom.center().x() - 15, view.bottom() + 28), xl)
        if me.ndim == 2:
            qp.drawText(QtCore.QPointF(4, view.top() - 4), yl)
        # legend
        ly = view.bottom() + 40
        for i, mat in enumerate(p.materials):
            cx = m + (i % 3) * 120
            cy = ly + (i // 3) * 22
            c = colors[mat.name]
            qp.fillRect(QtCore.QRectF(cx, cy, 14, 14),
                        c.lighter(150) if mat.name == p.background else c)
            qp.drawText(QtCore.QPointF(cx + 18, cy + 11),
                        mat.name + (" (backgr.)" if mat.name == p.background else ""))
        if laser2d:
            cy = ly + ((len(p.materials) + 2) // 3) * 22
            items = [("central ray", QtGui.QPen(QtGui.QColor("#e00000"), 2)),
                     ("1/e intensity", QtGui.QPen(QtGui.QColor("#ff8c00"), 1.5, Qt.PenStyle.DashLine)),
                     ("outermost ray", QtGui.QPen(QtGui.QColor("#e00000").darker(160), 1,
                                                  Qt.PenStyle.DotLine))]
            for i, (txt, pen) in enumerate(items):
                cx = m + i * 120
                qp.setPen(pen)
                qp.drawLine(QtCore.QPointF(cx, cy + 7), QtCore.QPointF(cx + 16, cy + 7))
                qp.setPen(pal.color(QtGui.QPalette.ColorRole.Text))
                qp.drawText(QtCore.QPointF(cx + 20, cy + 11), txt)


# ----------------------------------------------------------------- mesh tab
class MeshTab(W.QWidget):
    changed = QtCore.pyqtSignal()

    def __init__(self):
        super().__init__()
        lay = W.QFormLayout(self)
        self.name = W.QLineEdit()
        self.ndim = W.QComboBox()
        self.ndim.addItems(["1", "2"])
        self.geom = W.QComboBox()
        self.xmin, self.xmax, self.ymin, self.ymax = (FloatEdit() for _ in range(4))
        self.nxb, self.nyb, self.nbx, self.nby, self.lmin, self.lmax = (W.QSpinBox() for _ in range(6))
        for sp in (self.nxb, self.nyb):
            sp.setRange(4, 512)
            sp.setSingleStep(4)
        for sp in (self.nbx, self.nby):
            sp.setRange(1, 1000)
        for sp in (self.lmin, self.lmax):
            sp.setRange(1, 20)
        self.refine = W.QLineEdit()
        self.bc = {k: W.QComboBox() for k in ("xl", "xr", "yl", "yr")}
        for c in self.bc.values():
            c.addItems(["reflect", "outflow", "periodic", "axisymmetric"])
        lay.addRow("Simulation name", self.name)
        lay.addRow("Dimensions", self.ndim)
        lay.addRow("Geometry", self.geom)
        lay.addRow("xmin [cm]", self.xmin)
        lay.addRow("xmax [cm]", self.xmax)
        lay.addRow("ymin [cm]", self.ymin)
        lay.addRow("ymax [cm]", self.ymax)
        lay.addRow("Cells per block x (nxb)", self.nxb)
        lay.addRow("Cells per block y (nyb)", self.nyb)
        lay.addRow("Blocks x (nblockx)", self.nbx)
        lay.addRow("Blocks y (nblocky)", self.nby)
        lay.addRow("lrefine_min", self.lmin)
        lay.addRow("lrefine_max", self.lmax)
        lay.addRow("Refinement variables", self.refine)
        for k, c in self.bc.items():
            lay.addRow(f"Hydro boundary {k}", c)
        self.ndim.currentIndexChanged.connect(self._ndim_changed)
        for w in (self.name, self.xmin, self.xmax, self.ymin, self.ymax, self.refine):
            w.editingFinished.connect(self.changed)
        for w in (self.nxb, self.nyb, self.nbx, self.nby, self.lmin, self.lmax):
            w.valueChanged.connect(self.changed)
        for w in [self.geom, *self.bc.values()]:
            w.currentIndexChanged.connect(self.changed)

    def _ndim_changed(self):
        nd = int(self.ndim.currentText())
        cur = self.geom.currentText()
        self.geom.blockSignals(True)
        self.geom.clear()
        self.geom.addItems(GEOMETRIES[nd])
        if cur in GEOMETRIES[nd]:
            self.geom.setCurrentText(cur)
        self.geom.blockSignals(False)
        for w in (self.ymin, self.ymax, self.nyb, self.nby, self.bc["yl"], self.bc["yr"]):
            w.setEnabled(nd >= 2)
        self.changed.emit()

    def load(self, p: Project):
        m = p.mesh
        self.blockSignals(True)
        self.name.setText(p.sim_name)
        self.ndim.setCurrentText(str(m.ndim))
        self._ndim_changed()
        self.geom.setCurrentText(m.geometry)
        for w, v in ((self.xmin, m.xmin), (self.xmax, m.xmax), (self.ymin, m.ymin),
                     (self.ymax, m.ymax)):
            w.setValue(v)
        for w, v in ((self.nxb, m.nxb), (self.nyb, m.nyb), (self.nbx, m.nblockx),
                     (self.nby, m.nblocky), (self.lmin, m.lrefine_min), (self.lmax, m.lrefine_max)):
            w.setValue(v)
        self.refine.setText(", ".join(m.refine_vars))
        for k in self.bc:
            self.bc[k].setCurrentText(getattr(m, "bc_" + k))
        self.blockSignals(False)

    def store(self, p: Project):
        m = p.mesh
        p.sim_name = self.name.text().strip()
        m.ndim = int(self.ndim.currentText())
        m.geometry = self.geom.currentText()
        m.xmin, m.xmax, m.ymin, m.ymax = (w.value() for w in (self.xmin, self.xmax, self.ymin, self.ymax))
        m.nxb, m.nyb, m.nblockx, m.nblocky = self.nxb.value(), self.nyb.value(), self.nbx.value(), self.nby.value()
        m.lrefine_min, m.lrefine_max = self.lmin.value(), self.lmax.value()
        m.refine_vars = words(self.refine.text())
        for k, c in self.bc.items():
            setattr(m, "bc_" + k, c.currentText())


# ----------------------------------------------------------------- element dialog
class ElementsDialog(W.QDialog):
    """Build a material from elements; mean A and Z are computed."""

    def __init__(self, parent, elements: list[Element], title: str):
        super().__init__(parent)
        self.setWindowTitle(f"Composition of {title}")
        self.resize(560, 420)
        v = W.QVBoxLayout(self)
        frow = W.QHBoxLayout()
        frow.addWidget(W.QLabel("Formula:"))
        self.formula = W.QLineEdit()
        self.formula.setPlaceholderText("e.g. C5H8O2 (numbers = atom fractions)")
        bparse = W.QPushButton("Fill from formula")
        frow.addWidget(self.formula)
        frow.addWidget(bparse)
        v.addLayout(frow)
        self.table = W.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Element", "Z", "A", "Atom fraction"])
        self.table.horizontalHeader().setSectionResizeMode(W.QHeaderView.ResizeMode.Stretch)
        v.addWidget(self.table)
        brow = W.QHBoxLayout()
        badd, bdel = W.QPushButton("+ Element"), W.QPushButton("− Element")
        brow.addWidget(badd)
        brow.addWidget(bdel)
        brow.addStretch()
        v.addLayout(brow)
        self.result = W.QLabel()
        v.addWidget(self.result)
        note = W.QLabel("Fractions are atom (number) fractions and need not add up to 1. "
                        "Mean A = Σ fᵢAᵢ / Σ fᵢ, mean Z = Σ fᵢZᵢ / Σ fᵢ. "
                        "An empty list turns the material back into a single element.")
        note.setWordWrap(True)
        v.addWidget(note)
        bb = W.QDialogButtonBox(W.QDialogButtonBox.StandardButton.Ok
                                | W.QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        badd.clicked.connect(lambda: self._add(Element()))
        bdel.clicked.connect(self._del)
        bparse.clicked.connect(self._parse)
        self.table.itemChanged.connect(lambda *_: self._update())
        self._busy = False
        for e in elements:
            self._add(e)
        self._update()

    def _add(self, e: Element):
        self._busy = True
        r = self.table.rowCount()
        self.table.insertRow(r)
        cb = W.QComboBox()
        cb.addItems(SYMBOLS)
        cb.setCurrentText(e.symbol)
        cb.currentTextChanged.connect(lambda sym, cb=cb: self._symbol_changed(cb, sym))
        self.table.setCellWidget(r, 0, cb)
        self.table.setItem(r, 1, W.QTableWidgetItem(str(int(e.Z))))
        self.table.setItem(r, 2, W.QTableWidgetItem(ffmt(e.A)))
        self.table.setItem(r, 3, W.QTableWidgetItem(ffmt(e.fraction)))
        self._busy = False
        self._update()

    def _symbol_changed(self, cb, sym):
        for r in range(self.table.rowCount()):
            if self.table.cellWidget(r, 0) is cb and sym in ELEMENTS:
                z, a = ELEMENTS[sym]
                self._busy = True
                self.table.item(r, 1).setText(str(z))
                self.table.item(r, 2).setText(ffmt(a))
                self._busy = False
        self._update()

    def _del(self):
        r = self.table.currentRow()
        if r >= 0:
            self.table.removeRow(r)
            self._update()

    def _parse(self):
        try:
            parts = parse_formula(self.formula.text())
        except ValueError as e:
            W.QMessageBox.warning(self, "Formula", str(e))
            return
        self.table.setRowCount(0)
        for sym, n in parts:
            z, a = ELEMENTS[sym]
            self._add(Element(symbol=sym, Z=z, A=a, fraction=n))

    def elements(self) -> list[Element]:
        out = []
        for r in range(self.table.rowCount()):
            sym = self.table.cellWidget(r, 0).currentText()
            vals = [floats(self.table.item(r, c).text() if self.table.item(r, c) else "")
                    for c in (1, 2, 3)]
            z, a, f = (v[0] if v else 0.0 for v in vals)
            out.append(Element(symbol=sym, Z=int(round(z)), A=a, fraction=f))
        return out

    def _update(self):
        if self._busy:
            return
        m = Material(elements=self.elements())
        if m.elements:
            m.update_from_elements()
            self.result.setText(f"<b>{m.formula()}</b>: mean A = {m.A:.6g}, mean Z = {m.Z:.6g}")
        else:
            self.result.setText("No elements: A and Z are entered directly in the table.")


# ----------------------------------------------------------------- material tab
# short headers keep the table narrow; the long text is the header tooltip
MAT_COLS = [("name", "Species"), ("label", "Label"), ("elements", "Comp."),
            ("A", "A"), ("Z", "Z"),
            ("Zmin", "Zmin"), ("gamma", "γ"), ("rho", "ρ [g/cc]"),
            ("tele", "Te [K]"), ("tion", "Ti [K]"), ("trad", "Trad [K]"),
            ("eos_type", "EOS"), ("eos_subtype", "EOS type"), ("eos_table", "EOS file"),
            ("use_opacity", "Opac."), ("op_filetype", "Opac. type"), ("op_file", "Opac. file"),
            ("op_absorb", "Absorb"), ("op_emiss", "Emiss"), ("op_trans", "Trans")]
MAT_TIPS = {"name": "FLASH species name (max. 4 characters, lowercase)",
            "elements": "Composition: build the material from several elements",
            "Zmin": "Minimum ionisation ms_<name>ZMin", "gamma": "Adiabatic index (only for eos_gam)",
            "rho": "Initial density [g/cm³]", "tele": "Initial electron temperature [K]",
            "tion": "Initial ion temperature [K], empty = Te",
            "trad": "Initial radiation temperature [K], empty = Te",
            "eos_type": "EOS: tabulated (eos_tab) or gamma law (eos_gam)",
            "eos_subtype": "EOS table type (detected from the file extension)",
            "eos_table": "EOS table file", "use_opacity": "Use tabulated opacities",
            "op_filetype": "Opacity table type (detected from the file extension)",
            "op_file": "Opacity table file"}
FLOAT_FIELDS = {"A", "Z", "Zmin", "gamma", "rho", "tele", "tion", "trad"}
COMBO_FIELDS = {"eos_type": EOS_TYPES, "eos_subtype": EOS_TABLE_TYPES, "op_filetype": TABLE_TYPES,
                "op_absorb": ["op_tabpa", "op_constant"], "op_emiss": ["op_tabpe", "op_constant"],
                "op_trans": ["op_tabro", "op_constant"]}
COL = {f: i for i, (f, _) in enumerate(MAT_COLS)}
TABLE_FIELDS = ("eos_table", "op_file")      # combo boxes listing the table folder(s)
TABLE_EXT = tuple(sorted(set(TABLE_TYPE_BY_EXT) | {".ionmix", ".dat"}))   # includes .ses, .tops
# columns shown only with "Show advanced columns" (types are detected from the file name)
# (empty Ti/Trad = same as Te)
ADVANCED_FIELDS = ("tion", "trad", "gamma", "Zmin", "eos_subtype", "op_filetype", "op_absorb", "op_emiss",
                   "op_trans")
SEPARATE_T_FIELDS = ("tion", "trad")
STRETCH_FIELDS = ("label", "eos_table", "op_file")       # share the free width
OPTIONAL_FLOATS = ("Zmin", "gamma", "tion", "trad")     # empty cell = None
NUM_ROLE = Qt.ItemDataRole.UserRole                      # full-precision value of a number cell


def f2(x) -> str:
    """Numbers in the material table: 2 digits after the point (scientific if tiny/huge)."""
    if x is None:
        return ""
    x = float(x)
    if x == 0:
        return "0"
    return f"{x:.2f}" if 0.01 <= abs(x) < 1e6 else f"{x:.2e}"


class ElementsButton(W.QPushButton):
    def __init__(self, elements):
        super().__init__()
        self.elements: list[Element] = copy.deepcopy(elements)
        self.refresh()

    def refresh(self):
        m = Material(elements=self.elements)
        self.setText((m.formula() + " …") if self.elements else "single …")
        self.setToolTip("Build the material from several elements")


class MaterialTab(W.QWidget):
    changed = QtCore.pyqtSignal()
    renamed = QtCore.pyqtSignal(dict)        # {old species name: new name}

    def __init__(self):
        super().__init__()
        self.settings_getter = None          # cluster settings, set by MainWindow
        self._local_tables: list[str] = []
        self._cluster_tables: list[str] = []
        self.worker = None
        v = W.QVBoxLayout(self)
        top = W.QHBoxLayout()
        self.lib = W.QComboBox()
        self.lib.setMinimumWidth(200)
        b_lib = W.QPushButton("Add from library")
        b_new = W.QPushButton("Empty material")
        b_save = W.QPushButton("Save selected to library")
        b_dlib = W.QPushButton("Delete from library")
        b_del = W.QPushButton("Remove")
        self.b_ctab = W.QPushButton("List cluster tables")
        self.b_ctab.setToolTip("Read the table store on the cluster (Cluster tab) so its files "
                               "can be picked as EOS/opacity table")
        for w in (self.lib, b_lib, b_new):
            top.addWidget(w)
        top.addStretch()
        for w in (self.b_ctab, b_save, b_dlib, b_del):
            top.addWidget(w)
        v.addLayout(top)
        self.auto = W.QCheckBox("Automatic species names: background “cham”, the others mata, "
                                "matb, matc, … in table order (use the Label column for your "
                                "own names)")
        self.auto.setChecked(True)
        v.addWidget(self.auto)
        opts = W.QHBoxLayout()
        self.adv = W.QCheckBox("Show advanced columns (Ti, Trad, table types, Zmin, opacity kinds)")
        self.adv.setToolTip("EOS and opacity table types are detected from the file extension: "
                            + ", ".join(f"{e} → {t}" for e, t in TABLE_TYPE_BY_EXT.items())
                            + ". Only files with other extensions need a type set by hand.")
        opts.addWidget(self.adv)
        opts.addStretch()
        v.addLayout(opts)
        self.table = W.QTableWidget(0, len(MAT_COLS))
        self.table.setHorizontalHeaderLabels([c[1] for c in MAT_COLS])
        for f, tip in MAT_TIPS.items():
            self.table.horizontalHeaderItem(COL[f]).setToolTip(tip)
        # every column only as wide as its content (incl. the combo boxes in it); label and
        # file names share the remaining width, so the table never needs horizontal scrolling
        # (long names are cut, the full name is in the tooltip)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(W.QHeaderView.ResizeMode.ResizeToContents)
        hh.setMinimumSectionSize(30)
        for f in STRETCH_FIELDS:
            hh.setSectionResizeMode(COL[f], W.QHeaderView.ResizeMode.Stretch)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        v.addWidget(self.table)
        bg = W.QHBoxLayout()
        bg.addWidget(W.QLabel("Background material (fills everything outside the regions):"))
        self.bg = W.QComboBox()
        bg.addWidget(self.bg)
        bg.addStretch()
        v.addLayout(bg)
        # SESAME EOS (patched reader; runtime parameters, so one flash4 runs every mode)
        self.ses_box = W.QGroupBox("SESAME EOS tables (.ses)")
        sf = W.QFormLayout(self.ses_box)
        self.ses_mode = W.QComboBox()
        for m, txt in (("strict", "strict: cut temperatures until no negative P/E is left"),
                       ("ideal", "ideal: keep all temperatures, ion P >= ideal gas"),
                       ("zero", "zero: keep all temperatures, set negative P to 0"),
                       ("flash", "flash: original FLASH 4.8 cut (keeps negative pressures)")):
            self.ses_mode.addItem(txt, m)
        self.ses_mode.setToolTip(
            "Written to flash.par as sim_sesNegMode, so the modes can be compared with the\n"
            "same flash4 build. strict: Al 3717 starts at 5802 K, colder matter is clamped\n"
            "to that temperature. ideal: keeps room temperature; the ion pressure is raised\n"
            "to at least the ideal-gas value rho*R*T/A, so the sound speed never vanishes.\n"
            "zero: like ideal but P<0 becomes P=0; large P=0 regions can crash the hydro.")
        self.ses_grid = W.QSpinBox()
        self.ses_grid.setRange(10, 2000)
        self.ses_grid.setToolTip("Points per axis of the common SESAME (rho, T) grid "
                                 "(sim_sesGridPoints). FLASH's own reader uses 100.")
        sf.addRow("Negative pressure/energy", self.ses_mode)
        sf.addRow("Grid points per axis", self.ses_grid)
        self.ses_box.setVisible(False)
        v.addWidget(self.ses_box)
        self.ses_mode.currentIndexChanged.connect(lambda *_: self._emit())
        self.ses_grid.valueChanged.connect(lambda *_: self._emit())
        hint = W.QLabel(
            "The species name is used by FLASH (max. 4 characters, lowercase). EOS and opacity "
            "files can be picked from the local table folder (Output tab) and the table store "
            "on the cluster (“List cluster tables”). "
            "Use “Composition” to build a material from several elements; A and Z are then "
            "computed and greyed out. Numbers are shown with two decimals; the full value is "
            "kept (hover a cell to see it). Library entries marked ★ are your own, stored in "
            f"{library.USER_FILE}.")
        hint.setWordWrap(True)
        v.addWidget(hint)
        b_lib.clicked.connect(self._add_from_lib)
        b_new.clicked.connect(lambda: self.add(Material(name=self._free_name("m"), label="New")))
        b_save.clicked.connect(self._save_to_lib)
        b_dlib.clicked.connect(self._delete_from_lib)
        b_del.clicked.connect(self.remove)
        self.table.itemChanged.connect(self._item_changed)
        self.adv.toggled.connect(lambda *_: self._update_columns())
        self.bg.currentIndexChanged.connect(lambda *_: self._bg_changed())
        self.auto.toggled.connect(lambda *_: self._emit())
        self.b_ctab.clicked.connect(self._list_cluster_tables)
        self._loading = False
        self._update_columns()
        self._reload_lib()

    # automatic names --------------------------------------------------
    def _bg_changed(self):
        if not self._loading:
            self._apply_auto()
            self.changed.emit()

    def _apply_auto(self):
        """Rename the species by row: background row -> cham, others mata, matb, ..."""
        auto = self.auto.isChecked()
        old = self.names()
        bgi = self.bg.currentIndex()
        if auto:
            new, k = [], 0
            for r in range(len(old)):
                if r == bgi:
                    new.append("cham")
                else:
                    new.append(auto_material_name(k))
                    k += 1
        else:
            new = old
        self._loading = True
        for r, n in enumerate(new):
            it = self.table.item(r, 0)
            if it is None:
                continue
            if it.text() != n:
                it.setText(n)
            if auto:
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                it.setBackground(QtGui.QBrush(QtGui.QColor(128, 128, 128, 70)))
            else:
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsEditable)
                it.setBackground(QtGui.QBrush())
        self.bg.blockSignals(True)
        self.bg.clear()
        self.bg.addItems(new)
        self.bg.setCurrentIndex(bgi if 0 <= bgi < len(new) else 0)
        self.bg.blockSignals(False)
        self._loading = False
        mp = {o: n for o, n in zip(old, new) if o != n}
        if mp:
            self.renamed.emit(mp)

    # table files ------------------------------------------------------
    def set_local_table_dir(self, folder: str):
        files = []
        d = os.path.expanduser(folder.strip()) if folder else ""
        if d and os.path.isdir(d):
            files = sorted(f for f in os.listdir(d)
                           if not f.startswith(".") and os.path.isfile(os.path.join(d, f))
                           and f.lower().endswith(TABLE_EXT))
        if files != self._local_tables:
            self._local_tables = files
            self._refresh_table_combos()

    def table_choices(self) -> list[str]:
        return sorted(set(self._local_tables) | set(self._cluster_tables))

    def _refresh_table_combos(self):
        items = self.table_choices()
        for r in range(self.table.rowCount()):
            for f in TABLE_FIELDS:
                cb = self.table.cellWidget(r, COL[f])
                if isinstance(cb, W.QComboBox):
                    cur = cb.currentText()
                    cb.blockSignals(True)
                    cb.clear()
                    cb.addItems(items)
                    cb.setCurrentText(cur)
                    cb.blockSignals(False)

    def _list_cluster_tables(self):
        if self.settings_getter is None or (self.worker and self.worker.isRunning()):
            return
        cs = self.settings_getter()
        if not cs.login_host.strip():
            W.QMessageBox.information(self, "Cluster tables",
                                      "Set the login host in the Cluster tab first.")
            return
        self.b_ctab.setEnabled(False)
        self.b_ctab.setText("Listing …")

        def done(res):
            self.b_ctab.setEnabled(True)
            self.b_ctab.setText("List cluster tables")
            if res is None:
                W.QMessageBox.warning(self, "Cluster tables",
                                      "Could not list the table store, see the Cluster tab "
                                      "settings (Table store on cluster).")
                return
            self._cluster_tables = [f for f in res if f.lower().endswith(TABLE_EXT)]
            self._refresh_table_combos()
            W.QMessageBox.information(
                self, "Cluster tables",
                f"{len(self._cluster_tables)} table files in {cs.expand(cs.table_store)}. "
                "Pick them in the EOS/opacity file columns.")

        self.worker = _Worker(lambda log: cluster.list_tables(cs, log))
        self.worker.finished_with.connect(done)
        self.worker.start()

    def _table_changed(self, cb: W.QComboBox, field: str):
        """Picking an EOS table also sets the opacity file if it was the same file (not for
        SESAME, which has no opacities). The table types follow the file extension."""
        prev = cb.property("prev") or ""
        cur = cb.currentText()
        cb.setProperty("prev", cur)
        row = next((r for r in range(self.table.rowCount())
                    if self.table.cellWidget(r, COL[field]) is cb), -1)
        if not self._loading and row >= 0:
            if field == "eos_table":
                op = self.table.cellWidget(row, COL["op_file"])
                if (isinstance(op, W.QComboBox) and op.currentText() in ("", prev)
                        and table_type_from_file(cur) != "sesame"):
                    op.setCurrentText(cur)
            self._detect_types(row)
        self._emit()

    def _detect_types(self, row: int):
        """Set the (hidden) table-type combo boxes from the file extensions."""
        for ffield, tfield in (("eos_table", "eos_subtype"), ("op_file", "op_filetype")):
            fcb = self.table.cellWidget(row, COL[ffield])
            tcb = self.table.cellWidget(row, COL[tfield])
            if not (isinstance(fcb, W.QComboBox) and isinstance(tcb, W.QComboBox)):
                continue
            t = table_type_from_file(fcb.currentText())
            fcb.setToolTip(fcb.currentText() + "\n" + (
                f"Table type: {t} (from the file extension)" if t else
                "Unknown extension: set the table type under “Show advanced columns”"))
            if t and tcb.currentText() != t:
                tcb.blockSignals(True)
                tcb.setCurrentText(t)
                tcb.blockSignals(False)

    def _update_columns(self):
        for f in ADVANCED_FIELDS:
            self.table.setColumnHidden(COL[f], not self.adv.isChecked())

    def _uses_sesame(self) -> bool:
        for r in range(self.table.rowCount()):
            et = self.table.cellWidget(r, COL["eos_type"])
            st = self.table.cellWidget(r, COL["eos_subtype"])
            fl = self.table.cellWidget(r, COL["eos_table"])
            if isinstance(et, W.QComboBox) and et.currentText() == "eos_tab":
                kind = table_type_from_file(fl.currentText()) if isinstance(fl, W.QComboBox) else None
                if (kind or (st.currentText() if isinstance(st, W.QComboBox) else "")) == "sesame":
                    return True
        return False

    def _fit_combo(self, cb: W.QComboBox):
        """Combo box as wide as its current text (not its longest list entry)."""
        cb.setSizeAdjustPolicy(W.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        cb.setMinimumContentsLength(max(4, len(cb.currentText())))
        cb.updateGeometry()
        self.table.resizeColumnsToContents()

    # number cells -----------------------------------------------------
    def _num_item(self, val) -> W.QTableWidgetItem:
        it = W.QTableWidgetItem(f2(val))
        it.setData(NUM_ROLE, None if val is None else float(val))
        it.setToolTip(ffmt(val))
        return it

    def _set_num(self, it: W.QTableWidgetItem, val):
        was = self._loading
        self._loading = True
        it.setData(NUM_ROLE, None if val is None else float(val))
        it.setText(f2(val))
        it.setToolTip(ffmt(val))
        self._loading = was

    def _num_value(self, it: W.QTableWidgetItem | None):
        """Full-precision value of a number cell (the text only shows 2 decimals)."""
        if it is None:
            return None
        t = it.text().strip()
        stored = it.data(NUM_ROLE)
        if stored is not None and t == f2(stored):
            return float(stored)
        if not t:
            return None
        try:
            return float(t.replace(",", "."))
        except ValueError:
            return stored

    def _item_changed(self, it: W.QTableWidgetItem):
        if self._loading:
            return
        if MAT_COLS[it.column()][0] in FLOAT_FIELDS:
            self._set_num(it, self._num_value(it))
        elif it.toolTip() != it.text():
            self._loading = True
            it.setToolTip(it.text())
            self._loading = False
        self._emit()

    # library ----------------------------------------------------------
    def _reload_lib(self, select: str | None = None):
        self._lib = library.all_entries()
        self.lib.clear()
        self.lib.addItems(self._lib.keys())
        if select:
            self.lib.setCurrentText(select)

    def _add_from_lib(self):
        key = self.lib.currentText()
        if key in self._lib:
            self.add(copy.deepcopy(self._lib[key]))

    def _selected_row(self) -> int:
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        if rows:
            return rows[0]
        return self.table.currentRow()

    def _save_to_lib(self):
        r = self._selected_row()
        if r < 0:
            W.QMessageBox.information(self, "Library", "Select a material in the table first.")
            return
        m = self._material(r)
        key, ok = W.QInputDialog.getText(self, "Save to library", "Library entry name:",
                                         text=m.label or m.name)
        if not ok or not key.strip():
            return
        key = key.strip()
        user = library.load_user()
        if key in user and W.QMessageBox.question(
                self, "Library", f"'{key}' exists. Overwrite?") != W.QMessageBox.StandardButton.Yes:
            return
        user[key] = m
        library.save_user(user)
        self._reload_lib("★ " + key)

    def _delete_from_lib(self):
        key = self.lib.currentText()
        if not key.startswith("★ "):
            W.QMessageBox.information(self, "Library",
                                      "Only your own entries (marked ★) can be deleted.")
            return
        user = library.load_user()
        user.pop(key[2:], None)
        library.save_user(user)
        self._reload_lib()

    # table ------------------------------------------------------------
    def _emit(self):
        if not self._loading:
            self.ses_box.setVisible(self._uses_sesame())
            self._refresh_bg()
            self._apply_auto()
            self._sync_AZ()
            self.changed.emit()

    def names(self) -> list[str]:
        out = []
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 0)
            out.append(it.text().strip() if it else "")
        return out

    def _free_name(self, base):
        n, i = base, 1
        while n in self.names():
            n = f"{base[:3]}{i}"
            i += 1
        return n

    def add(self, m: Material):
        if m.name in self.names():
            m.name = self._free_name(m.name)
        self._loading = True
        r = self.table.rowCount()
        self.table.insertRow(r)
        for c, (f, _) in enumerate(MAT_COLS):
            val = getattr(m, f)
            if f == "elements":
                b = ElementsButton(val)
                b.clicked.connect(lambda _=False, b=b: self._edit_elements(b))
                self.table.setCellWidget(r, c, b)
            elif f == "use_opacity":
                cb = W.QCheckBox()
                cb.setChecked(bool(val))
                cb.stateChanged.connect(lambda *_: self._emit())
                self.table.setCellWidget(r, c, cb)
            elif f in TABLE_FIELDS:
                cb = W.QComboBox()
                cb.setEditable(True)
                cb.addItems(self.table_choices())
                cb.setCurrentText(str(val))
                cb.setProperty("prev", str(val))
                cb.setSizeAdjustPolicy(
                    W.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
                cb.setMinimumContentsLength(6)
                cb.currentTextChanged.connect(lambda *_, cb=cb, f=f: self._table_changed(cb, f))
                self.table.setCellWidget(r, c, cb)
            elif f in COMBO_FIELDS:
                cb = W.QComboBox()
                cb.setEditable(f not in ("eos_type",))
                cb.addItems(COMBO_FIELDS[f])
                cb.setCurrentText(str(val))
                self._fit_combo(cb)
                cb.currentTextChanged.connect(lambda *_, cb=cb: self._fit_combo(cb))
                cb.currentTextChanged.connect(lambda *_: self._emit())
                self.table.setCellWidget(r, c, cb)
            elif f in FLOAT_FIELDS:
                if f in SEPARATE_T_FIELDS and val == m.tele:
                    val = None          # empty cell = same as Te
                self.table.setItem(r, c, self._num_item(val))
            else:
                it = W.QTableWidgetItem(str(val))
                it.setToolTip(str(val))
                self.table.setItem(r, c, it)
        self._detect_types(r)
        self._loading = False
        self._emit()

    def _edit_elements(self, btn: ElementsButton):
        row = next((r for r in range(self.table.rowCount())
                    if self.table.cellWidget(r, COL["elements"]) is btn), -1)
        name = self.table.item(row, 0).text() if row >= 0 else ""
        dlg = ElementsDialog(self, btn.elements, name)
        if dlg.exec():
            btn.elements = dlg.elements()
            btn.refresh()
            self._emit()

    def _sync_AZ(self):
        """Computed A/Z for compound materials, read-only cells."""
        self._loading = True
        for r in range(self.table.rowCount()):
            btn = self.table.cellWidget(r, COL["elements"])
            for f in ("A", "Z"):
                it = self.table.item(r, COL[f])
                if it is None:
                    continue
                if btn.elements:
                    m = Material(elements=btn.elements)
                    m.update_from_elements()
                    if self._num_value(it) != getattr(m, f):
                        self._set_num(it, getattr(m, f))
                    it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    it.setBackground(QtGui.QBrush(QtGui.QColor(128, 128, 128, 70)))
                else:
                    it.setFlags(it.flags() | Qt.ItemFlag.ItemIsEditable)
                    it.setBackground(QtGui.QBrush())
        self._loading = False

    def remove(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        if not rows and self.table.currentRow() >= 0:
            rows = [self.table.currentRow()]
        for r in rows:
            self.table.removeRow(r)
        self._emit()

    def _refresh_bg(self):
        cur = self.bg.currentText()
        self.bg.blockSignals(True)
        self.bg.clear()
        self.bg.addItems(self.names())
        if cur in self.names():
            self.bg.setCurrentText(cur)
        self.bg.blockSignals(False)

    def load(self, p: Project):
        self._loading = True
        self.auto.setChecked(p.auto_names)
        i = self.ses_mode.findData(p.physics.ses_neg_mode)
        self.ses_mode.setCurrentIndex(max(i, 0))
        self.ses_grid.setValue(int(p.physics.ses_grid_points))
        self._update_columns()
        self._loading = False
        self.table.setRowCount(0)
        for m in p.materials:
            self.add(copy.deepcopy(m))
        self._refresh_bg()
        self.bg.blockSignals(True)
        self.bg.setCurrentText(p.background)
        self.bg.blockSignals(False)
        self._apply_auto()

    def _material(self, r: int) -> Material:
        m = Material()
        for c, (f, _) in enumerate(MAT_COLS):
            w = self.table.cellWidget(r, c)
            if isinstance(w, ElementsButton):
                m.elements = copy.deepcopy(w.elements)
            elif isinstance(w, W.QCheckBox):
                setattr(m, f, w.isChecked())
            elif isinstance(w, W.QComboBox):
                setattr(m, f, w.currentText())
            elif f in FLOAT_FIELDS:
                val = self._num_value(self.table.item(r, c))
                if val is None and f not in OPTIONAL_FLOATS:
                    val = 0.0
                setattr(m, f, val)
            else:
                t = (self.table.item(r, c).text() if self.table.item(r, c) else "").strip()
                setattr(m, f, t)
        m.eos_subtype = table_type_from_file(m.eos_table) or m.eos_subtype
        m.op_filetype = table_type_from_file(m.op_file) or m.op_filetype
        m.update_from_elements()
        return m

    def store(self, p: Project):
        p.materials = [self._material(r) for r in range(self.table.rowCount())]
        p.background = self.bg.currentText()
        p.auto_names = self.auto.isChecked()
        p.physics.ses_neg_mode = self.ses_mode.currentData()
        p.physics.ses_grid_points = self.ses_grid.value()


# ----------------------------------------------------------------- region tab
REG_COLS = [("material", "Material"), ("shape", "Shape"), ("xmin", "xmin"), ("xmax", "xmax"),
            ("ymin", "ymin"), ("ymax", "ymax"), ("x0", "x0"), ("y0", "y0"),
            ("radius", "Radius"), ("comment", "Comment")]


class RegionTab(W.QWidget):
    changed = QtCore.pyqtSignal()

    def __init__(self, material_names):
        super().__init__()
        self.material_names = material_names
        self.ndim = 2
        v = W.QVBoxLayout(self)
        top = W.QHBoxLayout()
        for txt, fn in (("Layer", lambda: self.add(Region(shape="layer"))),
                        ("Rectangle", lambda: self.add(Region(shape="rect"))),
                        ("Circle/sphere", lambda: self.add(Region(shape="circle")))):
            b = W.QPushButton("+ " + txt)
            b.clicked.connect(fn)
            top.addWidget(b)
        top.addStretch()
        for txt, d in (("▲", -1), ("▼", 1)):
            b = W.QPushButton(txt)
            b.setMaximumWidth(40)
            b.clicked.connect(lambda _=False, d=d: self.move(d))
            top.addWidget(b)
        b_del = W.QPushButton("Remove")
        b_del.clicked.connect(self.remove)
        top.addWidget(b_del)
        v.addLayout(top)
        self.table = W.QTableWidget(0, len(REG_COLS))
        self.table.setHorizontalHeaderLabels([c[1] for c in REG_COLS])
        self.table.horizontalHeader().setSectionResizeMode(W.QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectionBehavior.SelectRows)
        v.addWidget(self.table)
        hint = W.QLabel(
            "All lengths in cm. Regions are laid onto the background material from top to "
            "bottom; later ones overwrite earlier ones. Layer: 1D from xmin to xmax, 2D from ymin "
            "to ymax across the full width. A circle in cylindrical r-z geometry with x0 = 0 is a "
            "sphere. Greyed-out fields are not used by the shape.")
        hint.setWordWrap(True)
        v.addWidget(hint)
        self.table.itemChanged.connect(lambda *_: self._emit())
        self._loading = False

    def _emit(self):
        if not self._loading:
            self._grey()
            self.changed.emit()

    def _combo(self, items, cur):
        cb = W.QComboBox()
        cb.addItems(items)
        if cur not in items:
            cb.addItem(cur)
        cb.setCurrentText(cur)
        cb.currentTextChanged.connect(lambda *_: self._emit())
        return cb

    def add(self, reg: Region, row=None):
        self._loading = True
        names = self.material_names()
        if reg.material not in names and names:
            reg.material = names[-1]
        r = self.table.rowCount() if row is None else row
        self.table.insertRow(r)
        for c, (f, _) in enumerate(REG_COLS):
            val = getattr(reg, f)
            if f == "material":
                self.table.setCellWidget(r, c, self._combo(names, val))
            elif f == "shape":
                self.table.setCellWidget(r, c, self._combo(SHAPES[self.ndim], val))
            else:
                self.table.setItem(r, c, W.QTableWidgetItem(
                    val if f == "comment" else ffmt(val)))
        self._loading = False
        self._emit()

    def _row(self, r) -> Region:
        reg = Region()
        for c, (f, _) in enumerate(REG_COLS):
            w = self.table.cellWidget(r, c)
            if isinstance(w, W.QComboBox):
                setattr(reg, f, w.currentText())
            else:
                t = self.table.item(r, c).text() if self.table.item(r, c) else ""
                if f == "comment":
                    reg.comment = t
                else:
                    try:
                        setattr(reg, f, float(t.replace(",", ".")))
                    except ValueError:
                        setattr(reg, f, 0.0)
        return reg

    def regions(self) -> list[Region]:
        return [self._row(r) for r in range(self.table.rowCount())]

    def _grey(self):
        self._loading = True
        for r in range(self.table.rowCount()):
            reg = self._row(r)
            try:
                need = set(reg.params(self.ndim))
            except ValueError:
                need = set()
            for c, (f, _) in enumerate(REG_COLS):
                it = self.table.item(r, c)
                if it is None or f == "comment":
                    continue
                it.setBackground(QtGui.QBrush() if f in need
                                 else QtGui.QBrush(QtGui.QColor(128, 128, 128, 70)))
        self._loading = False

    def move(self, d):
        r = self.table.currentRow()
        if r < 0 or not 0 <= r + d < self.table.rowCount():
            return
        regs = self.regions()
        regs[r], regs[r + d] = regs[r + d], regs[r]
        self.set_regions(regs)
        self.table.selectRow(r + d)

    def remove(self):
        r = self.table.currentRow()
        if r >= 0:
            self.table.removeRow(r)
            self._emit()

    def set_regions(self, regs):
        self._loading = True
        self.table.setRowCount(0)
        self._loading = False
        for reg in regs:
            self.add(copy.deepcopy(reg))
        self._emit()

    def rename_materials(self, mp: dict):
        """Follow renamed species (old -> new) in the region table."""
        names = self.material_names()
        self._loading = True
        for r in range(self.table.rowCount()):
            cb = self.table.cellWidget(r, 0)
            new = mp.get(cb.currentText(), cb.currentText())
            cb.blockSignals(True)
            cb.clear()
            cb.addItems(names)
            cb.setCurrentText(new)
            cb.blockSignals(False)
        self._loading = False

    def refresh_materials(self):
        """Update material combo boxes after materials changed."""
        names = self.material_names()
        self._loading = True
        for r in range(self.table.rowCount()):
            cb = self.table.cellWidget(r, 0)
            cur = cb.currentText()
            cb.blockSignals(True)
            cb.clear()
            cb.addItems(names)
            if cur in names:
                cb.setCurrentText(cur)
            cb.blockSignals(False)
        self._loading = False

    def set_ndim(self, nd):
        if nd == self.ndim:
            return
        self.ndim = nd
        regs = self.regions()
        for reg in regs:
            if reg.shape not in SHAPES[nd]:
                reg.shape = "layer"
        self.set_regions(regs)


# ----------------------------------------------------------------- laser tab
class LaserTab(W.QWidget):
    changed = QtCore.pyqtSignal()

    def __init__(self, mesh_getter):
        super().__init__()
        self.mesh_getter = mesh_getter      # returns current Mesh (for lens placement)
        self.pulses: list[Pulse] = []
        self.beams: list[Beam] = []
        self._ip = self._ib = -1
        self._busy = False
        v = W.QVBoxLayout(self)
        top = W.QFormLayout()
        self.top = top
        self.enabled = W.QCheckBox("Laser (energy deposition) on")
        self.l3d = W.QCheckBox("3D-in-2D ray tracing (off: rays in the grid plane, beams only "
                               "need x and y)")
        self.wedge = FloatEdit()
        self.maxrays = W.QSpinBox()
        self.maxrays.setRange(1, 10_000_000)
        top.addRow(self.enabled)
        top.addRow(self.l3d)
        self.adjust = W.QCheckBox("Adjust beams to their target intensity "
                                  "(ed_adjustBeamsTargetIntensity)")
        self.adjust.setToolTip("FLASH rescales the ray powers so that I0 = P / area is reached "
                               "in 1D, 2D cartesian and 2D cylindrical runs. Needed for the "
                               "intensity mode outside 2D cylindrical geometry.")
        top.addRow(self.adjust)
        top.addRow("3D-in-2D wedge angle [deg]", self.wedge)
        top.addRow("ed_maxRayCount", self.maxrays)
        v.addLayout(top)

        split = W.QHBoxLayout()
        # ---- pulses
        pbox = W.QGroupBox("Pulses (piecewise linear in time)")
        pl = W.QVBoxLayout(pbox)
        prow = W.QHBoxLayout()
        self.psel = W.QComboBox()
        bp_add, bp_del = W.QPushButton("+ Pulse"), W.QPushButton("− Pulse")
        prow.addWidget(self.psel)
        prow.addWidget(bp_add)
        prow.addWidget(bp_del)
        pl.addLayout(prow)
        mrow = W.QHBoxLayout()
        mrow.addWidget(W.QLabel("Values are:"))
        self.pmode = W.QComboBox()
        self.pmode.addItems(["Power [W]", "Peak intensity I0 [W/cm²]"])
        mrow.addWidget(self.pmode)
        mrow.addStretch()
        pl.addLayout(mrow)
        self.ptab = W.QTableWidget(0, 2)
        self.ptab.horizontalHeader().setSectionResizeMode(W.QHeaderView.ResizeMode.Stretch)
        pl.addWidget(self.ptab)
        srow = W.QHBoxLayout()
        bs_add, bs_del = W.QPushButton("+ Point"), W.QPushButton("− Point")
        srow.addWidget(bs_add)
        srow.addWidget(bs_del)
        pl.addLayout(srow)
        self.pinfo = W.QLabel()
        self.pinfo.setWordWrap(True)
        pl.addWidget(self.pinfo)
        split.addWidget(pbox, 1)

        # ---- beams
        bbox = W.QGroupBox("Beams")
        bl = W.QVBoxLayout(bbox)
        brow = W.QHBoxLayout()
        self.bsel = W.QComboBox()
        bb_add, bb_del = W.QPushButton("+ Beam"), W.QPushButton("− Beam")
        brow.addWidget(self.bsel)
        brow.addWidget(bb_add)
        brow.addWidget(bb_del)
        bl.addLayout(brow)
        bf = W.QFormLayout()
        self.f_pulse = W.QSpinBox()
        self.f_pulse.setRange(1, 99)
        self.f_wl = FloatEdit()
        self.f_place = W.QComboBox()
        self.f_place.addItems(["Target + angle", "Manual (lens and target)"])
        self.f_tx, self.f_ty, self.f_angle = FloatEdit(), FloatEdit(), FloatEdit()
        self.f_dist = FloatEdit(optional=True)
        self.f_dist.setPlaceholderText("auto")
        self.f_lens = W.QLineEdit()
        self.f_target = W.QLineEdit()
        self.f_lensinfo = W.QLabel()
        self.f_lensinfo.setWordWrap(True)
        self.f_lsemi, self.f_tsemi_a, self.f_tsemi_b = FloatEdit(), FloatEdit(), FloatEdit()
        self.f_cross = W.QComboBox()
        self.f_cross.setEditable(True)
        self.f_cross.addItems(["gaussian2D", "gaussian1D", "uniform"])
        self.f_gexp = FloatEdit()
        self.f_spot = W.QComboBox()
        self.f_spot.addItems(["Gaussian radius (1/e)", "FWHM"])
        self.f_fwhm = FloatEdit()
        self.f_ra, self.f_rb = FloatEdit(), FloatEdit()
        self.f_spotinfo = W.QLabel()
        self.f_spotinfo.setWordWrap(True)
        self.f_nrays = W.QSpinBox()
        self.f_nrays.setRange(1, 10_000_000)
        self.f_grid = W.QComboBox()
        self.f_grid.addItems(ED_GRID_TYPES[1] + ED_GRID_TYPES[2])
        self.f_tics = W.QSpinBox()
        self.f_tics.setRange(1, 100000)

        self.rows_angle = [("Target x [cm]", self.f_tx), ("Target y (z in r-z) [cm]", self.f_ty),
                           ("Angle [deg]", self.f_angle), ("Lens distance [cm]", self.f_dist)]
        self.rows_manual = [("Lens X, Y, Z [cm]", self.f_lens), ("Target X, Y, Z [cm]", self.f_target)]
        for lab, w in [("Pulse number", self.f_pulse), ("Wavelength [µm]", self.f_wl),
                       ("Placement", self.f_place), *self.rows_angle, *self.rows_manual,
                       ("", self.f_lensinfo),
                       ("Lens semi-axis [cm]", self.f_lsemi),
                       ("Target semi-axis major [cm]", self.f_tsemi_a),
                       ("Target semi-axis minor [cm]", self.f_tsemi_b),
                       ("Cross section", self.f_cross), ("Super-Gaussian exponent γ", self.f_gexp),
                       ("Spot size given as", self.f_spot), ("FWHM [cm]", self.f_fwhm),
                       ("Gaussian radius major [cm]", self.f_ra),
                       ("Gaussian radius minor [cm]", self.f_rb), ("", self.f_spotinfo),
                       ("Number of rays", self.f_nrays), ("Grid type", self.f_grid),
                       ("Radial tics", self.f_tics)]:
            bf.addRow(lab, w)
        self.bform = bf
        bl.addLayout(bf)
        note = W.QLabel(
            "Angle: 0° = beam travels along +y (in r-z: along the axis, upwards), 90° = along −x, "
            "180° = along −y; positive angles put the lens on the +x side. In 1D: 0° = along +x, "
            "180° = along −x. With an empty lens distance the lens is placed just outside the "
            "domain. Manual coordinates are FLASH ray-trace coordinates: with 3D-in-2D in r-z "
            "X = r, Z = z; without 3D-in-2D (and in 1D) only X (= r) and Y (= z) are used.")
        note.setWordWrap(True)
        bl.addWidget(note)
        split.addWidget(bbox, 1)
        v.addLayout(split)

        self.psel.currentIndexChanged.connect(self._show_pulse)
        self.bsel.currentIndexChanged.connect(self._show_beam)
        bp_add.clicked.connect(self._add_pulse)
        bp_del.clicked.connect(self._del_pulse)
        bs_add.clicked.connect(lambda: (self.ptab.insertRow(self.ptab.rowCount()), self._store_pulse()))
        bs_del.clicked.connect(self._del_point)
        bb_add.clicked.connect(self._add_beam)
        bb_del.clicked.connect(self._del_beam)
        self.ptab.itemChanged.connect(lambda *_: self._store_pulse())
        self.pmode.currentIndexChanged.connect(lambda *_: self._store_pulse())
        for w in (self.f_wl, self.f_tx, self.f_ty, self.f_angle, self.f_dist, self.f_lens,
                  self.f_target, self.f_lsemi, self.f_tsemi_a, self.f_tsemi_b, self.f_gexp,
                  self.f_fwhm, self.f_ra, self.f_rb):
            w.editingFinished.connect(self._store_beam)
        for w in (self.f_place, self.f_cross, self.f_spot, self.f_grid):
            w.currentIndexChanged.connect(lambda *_: self._store_beam())
        self.f_cross.currentTextChanged.connect(lambda *_: self._store_beam())
        for w in (self.f_pulse, self.f_nrays, self.f_tics):
            w.valueChanged.connect(lambda *_: self._store_beam())
        self.enabled.stateChanged.connect(lambda *_: self.changed.emit())
        self.l3d.toggled.connect(self._l3d_toggled)
        self.adjust.stateChanged.connect(lambda *_: self.changed.emit())
        self.wedge.editingFinished.connect(self.changed)
        self.maxrays.valueChanged.connect(lambda *_: self.changed.emit())

    # helpers ----------------------------------------------------------
    def _set_row_visible(self, widget, visible):
        lab = self.bform.labelForField(widget)
        widget.setVisible(visible)
        if lab is not None:
            lab.setVisible(visible)

    def _fill_sel(self, combo, n, prefix, cur):
        combo.blockSignals(True)
        combo.clear()
        combo.addItems([f"{prefix} {i}" for i in range(1, n + 1)])
        combo.setCurrentIndex(min(max(cur, 0), n - 1) if n else -1)
        combo.blockSignals(False)

    def _project_view(self) -> Project:
        p = Project()
        p.mesh = self.mesh_getter()
        p.laser.pulses = self.pulses
        p.laser.beams = self.beams
        p.laser.laser3Din2D = self.l3d.isChecked()
        return p

    def update_info(self):
        """Refresh computed values (lens position, spot, intensity <-> power)."""
        p = self._project_view()
        if 0 <= self._ib < len(self.beams):
            b = self.beams[self._ib]
            try:
                g = resolve_beam(b, p.mesh, p.laser_3d())
                lx, ly = g.lens2d
                self.f_lensinfo.setText(
                    f"→ lens at ({lx:.4g}, {ly:.4g}) cm in the grid plane, "
                    f"{g.distance:.4g} cm from the target; FLASH lens = "
                    f"({', '.join(f'{c:.4g}' for c in g.lens3)})")
            except Exception as e:  # noqa: BLE001
                self.f_lensinfo.setText(f"→ {e}")
            rx, _ = b.radii()
            fw = fwhm_from_radius(rx, b.gaussian_exponent) if b.gaussian_exponent > 0 else 0
            txt = (f"→ R = {rx:.4g} cm, FWHM = {fw:.4g} cm, effective area = {b.area():.4g} cm²"
                   if b.gaussian_exponent > 0 else "")
            if b.target_semi_axis_major < rx:
                txt += ("<br><span style='color:#c60'>Target semi-axis is smaller than R: "
                        "FLASH only launches rays inside the target semi-axis, the beam is clipped."
                        "</span>")
            self.f_spotinfo.setText(txt)
        if 0 <= self._ip < len(self.pulses):
            pu = self.pulses[self._ip]
            beams = p.beams_of_pulse(self._ip + 1)
            if not beams:
                self.pinfo.setText("No beam uses this pulse.")
            else:
                area = beams[0].area()
                peak = max(pu.powers) if pu.powers else 0.0
                if pu.mode == "intensity":
                    self.pinfo.setText(f"Spot area {area:.4g} cm² → peak power {peak * area:.4g} W "
                                       "(written to flash.par as power).")
                else:
                    self.pinfo.setText(f"Spot area {area:.4g} cm² → peak intensity "
                                       f"{peak / area if area else 0:.4g} W/cm².")

    # pulses -----------------------------------------------------------
    def _show_pulse(self):
        self._ip = self.psel.currentIndex()
        self._busy = True
        self.ptab.setRowCount(0)
        if 0 <= self._ip < len(self.pulses):
            pu = self.pulses[self._ip]
            self.pmode.setCurrentIndex(1 if pu.mode == "intensity" else 0)
            self.ptab.setHorizontalHeaderLabels(
                ["Time [s]", "I0 [W/cm²]" if pu.mode == "intensity" else "Power [W]"])
            for t, pw in zip(pu.times, pu.powers):
                r = self.ptab.rowCount()
                self.ptab.insertRow(r)
                self.ptab.setItem(r, 0, W.QTableWidgetItem(ffmt(t)))
                self.ptab.setItem(r, 1, W.QTableWidgetItem(ffmt(pw)))
        self._busy = False
        self.update_info()

    def _store_pulse(self):
        if self._busy or not 0 <= self._ip < len(self.pulses):
            return
        ts, ps = [], []
        for r in range(self.ptab.rowCount()):
            a, b = self.ptab.item(r, 0), self.ptab.item(r, 1)
            ts.append((floats(a.text()) or [0.0])[0] if a else 0.0)
            ps.append((floats(b.text()) or [0.0])[0] if b else 0.0)
        mode = "intensity" if self.pmode.currentIndex() == 1 else "power"
        old = self.pulses[self._ip]
        if mode != old.mode:
            # convert the numbers so the physical pulse stays the same
            p = self._project_view()
            beams = p.beams_of_pulse(self._ip + 1)
            if beams and beams[0].area() > 0:
                a = beams[0].area()
                ps = [x / a for x in ps] if mode == "intensity" else [x * a for x in ps]
        self.pulses[self._ip] = Pulse(times=ts, powers=ps, mode=mode)
        if mode != old.mode:
            self._show_pulse()
        self.update_info()
        self.changed.emit()

    def _add_pulse(self):
        self.pulses.append(Pulse())
        self._fill_sel(self.psel, len(self.pulses), "Pulse", len(self.pulses) - 1)
        self._show_pulse()
        self.changed.emit()

    def _del_pulse(self):
        if len(self.pulses) > 1 and 0 <= self._ip < len(self.pulses):
            self.pulses.pop(self._ip)
            self._fill_sel(self.psel, len(self.pulses), "Pulse", self._ip - 1)
            self._show_pulse()
            self.changed.emit()

    def _del_point(self):
        r = self.ptab.currentRow()
        if r >= 0:
            self.ptab.removeRow(r)
            self._store_pulse()

    # beams ------------------------------------------------------------
    def _show_beam(self):
        self._ib = self.bsel.currentIndex()
        if not 0 <= self._ib < len(self.beams):
            return
        self._busy = True
        b = self.beams[self._ib]
        self.f_pulse.setValue(b.pulse)
        self.f_wl.setValue(b.wavelength)
        self.f_place.setCurrentIndex(0 if b.placement == "angle" else 1)
        self.f_tx.setValue(b.target_x)
        self.f_ty.setValue(b.target_y)
        self.f_angle.setValue(b.angle)
        self.f_dist.setValue(b.lens_distance)
        nd = self.mesh_getter().ndim
        n = 1 if nd == 1 else (3 if self.l3d.isChecked() else 2)   # coordinates FLASH uses
        self.f_lens.setText(", ".join(ffmt(x) for x in b.lens[:n]))
        self.f_target.setText(", ".join(ffmt(x) for x in b.target[:n]))
        self.f_lsemi.setValue(b.lens_semi_axis_major)
        self.f_tsemi_a.setValue(b.target_semi_axis_major)
        self.f_tsemi_b.setValue(b.target_semi_axis_minor)
        self.f_cross.setCurrentText(b.cross_section)
        self.f_gexp.setValue(b.gaussian_exponent)
        self.f_spot.setCurrentIndex(1 if b.spot_by_fwhm else 0)
        self.f_fwhm.setValue(b.fwhm)
        self.f_ra.setValue(b.gaussian_radius_major)
        self.f_rb.setValue(b.gaussian_radius_minor)
        self.f_nrays.setValue(b.number_of_rays)
        if self.f_grid.findText(b.grid_type) < 0:      # old/unknown value: keep it visible,
            self.f_grid.addItem(b.grid_type)           # validation reports it
        self.f_grid.setCurrentText(b.grid_type)
        self.f_tics.setValue(b.grid_n_radial_tics)
        self._busy = False
        self._visibility()
        self.update_info()

    def _visibility(self):
        angle = self.f_place.currentIndex() == 0
        for _, w in self.rows_angle:
            self._set_row_visible(w, angle)
        for _, w in self.rows_manual:
            self._set_row_visible(w, not angle)
        fwhm = self.f_spot.currentIndex() == 1
        self._set_row_visible(self.f_fwhm, fwhm)
        self._set_row_visible(self.f_ra, not fwhm)
        self._set_row_visible(self.f_rb, not fwhm)
        nd = self.mesh_getter().ndim
        self._set_row_visible(self.f_ty, angle and nd == 2)
        ray3d = nd == 2 and self.l3d.isChecked()
        # without 3D-in-2D (and in 1D) the beam is a line: no minor axes, no radial tics
        self._set_row_visible(self.f_tsemi_b, ray3d)
        self._set_row_visible(self.f_rb, ray3d and not fwhm)
        self._set_row_visible(self.f_lsemi, nd == 2)
        self._set_row_visible(self.f_tics, self.f_grid.currentText() == "radial2D")
        axes = "X, Y, Z" if ray3d else ("X" if nd == 1 else "X, Y")
        for w, what in ((self.f_lens, "Lens"), (self.f_target, "Target")):
            lab = self.bform.labelForField(w)
            if lab is not None:
                lab.setText(f"{what} {axes} [cm]")
        for w in (self.l3d, self.wedge):
            w.setVisible(nd == 2)
            lab = self.top.labelForField(w)
            if lab is not None:
                lab.setVisible(nd == 2)
        self.wedge.setEnabled(ray3d)

    def _l3d_toggled(self, on: bool):
        """Switch every beam to grid/cross-section types that fit the ray-tracing mode."""
        if self.signalsBlocked():
            return
        cyl = self.mesh_getter().geometry == "cylindrical"
        for b in self.beams:
            if cyl:     # manual r-z coordinates: 3D-in-2D (X=r, Z=z) <-> planar (X=r, Y=z)
                for v in (b.lens, b.target):
                    if on:
                        v[:] = [v[0], 0.0, v[1]]
                    else:
                        v[:] = [v[0], v[2], 0.0]
            if on:
                if b.grid_type in ED_GRID_TYPES[1]:
                    b.grid_type = "radial2D"
                if b.cross_section == "gaussian1D":
                    b.cross_section = "gaussian2D"
            else:
                if b.grid_type in ED_GRID_TYPES[2]:
                    b.grid_type = "statistical1D"
                if b.cross_section == "gaussian2D":
                    b.cross_section = "gaussian1D"
        self._show_beam()
        self.changed.emit()

    def _store_beam(self):
        if self._busy or not 0 <= self._ib < len(self.beams):
            return
        b = self.beams[self._ib]
        was_fwhm = b.spot_by_fwhm
        b.pulse = self.f_pulse.value()
        b.wavelength = self.f_wl.value()
        b.placement = "angle" if self.f_place.currentIndex() == 0 else "manual"
        b.target_x, b.target_y, b.angle = self.f_tx.value(), self.f_ty.value(), self.f_angle.value()
        b.lens_distance = self.f_dist.value()
        b.lens = (floats(self.f_lens.text()) + [0.0, 0.0, 0.0])[:3]
        b.target = (floats(self.f_target.text()) + [0.0, 0.0, 0.0])[:3]
        b.lens_semi_axis_major = self.f_lsemi.value()
        b.target_semi_axis_major = self.f_tsemi_a.value()
        b.target_semi_axis_minor = self.f_tsemi_b.value()
        b.cross_section = self.f_cross.currentText().strip()
        b.gaussian_exponent = self.f_gexp.value()
        b.spot_by_fwhm = self.f_spot.currentIndex() == 1
        b.fwhm = self.f_fwhm.value()
        b.gaussian_radius_major, b.gaussian_radius_minor = self.f_ra.value(), self.f_rb.value()
        if b.spot_by_fwhm and not was_fwhm and b.gaussian_exponent > 0:
            b.fwhm = fwhm_from_radius(b.gaussian_radius_major, b.gaussian_exponent)
            self.f_fwhm.setValue(b.fwhm)
        if not b.spot_by_fwhm and was_fwhm and b.gaussian_exponent > 0 and b.fwhm > 0:
            r = radius_from_fwhm(b.fwhm, b.gaussian_exponent)
            b.gaussian_radius_major = b.gaussian_radius_minor = r
            self.f_ra.setValue(r)
            self.f_rb.setValue(r)
        b.number_of_rays = self.f_nrays.value()
        b.grid_type = self.f_grid.currentText().strip()
        b.grid_n_radial_tics = self.f_tics.value()
        self._visibility()
        self.update_info()
        self.changed.emit()

    def _add_beam(self):
        self.beams.append(copy.deepcopy(self.beams[-1]) if self.beams else Beam())
        self._fill_sel(self.bsel, len(self.beams), "Beam", len(self.beams) - 1)
        self._show_beam()
        self.changed.emit()

    def _del_beam(self):
        if len(self.beams) > 1 and 0 <= self._ib < len(self.beams):
            self.beams.pop(self._ib)
            self._fill_sel(self.bsel, len(self.beams), "Beam", self._ib - 1)
            self._show_beam()
            self.changed.emit()

    def load(self, p: Project):
        lz = p.laser
        self.blockSignals(True)
        self.enabled.setChecked(lz.enabled)
        self.l3d.setChecked(lz.laser3Din2D)
        self.adjust.setChecked(lz.adjust_target_intensity)
        self.wedge.setValue(lz.wedge_angle)
        self.maxrays.setValue(lz.max_ray_count)
        self.pulses = copy.deepcopy(lz.pulses)
        self.beams = copy.deepcopy(lz.beams)
        self._fill_sel(self.psel, len(self.pulses), "Pulse", 0)
        self._fill_sel(self.bsel, len(self.beams), "Beam", 0)
        self._ib = 0 if self.beams else -1
        self._show_pulse()
        self._show_beam()
        self.blockSignals(False)

    def store(self, p: Project):
        lz = p.laser
        lz.enabled = self.enabled.isChecked()
        lz.laser3Din2D = self.l3d.isChecked()
        lz.adjust_target_intensity = self.adjust.isChecked()
        lz.wedge_angle = self.wedge.value()
        lz.max_ray_count = self.maxrays.value()
        lz.pulses = copy.deepcopy(self.pulses)
        lz.beams = copy.deepcopy(self.beams)


# ----------------------------------------------------------------- physics tab
class PhysicsTab(W.QWidget):
    changed = QtCore.pyqtSignal()

    def __init__(self):
        super().__init__()
        f = W.QFormLayout(self)
        self.three_t = W.QCheckBox("3T (separate electron, ion and radiation temperatures)")
        self.rad = W.QCheckBox("Radiation transport (multigroup diffusion)")
        self.bounds = W.QLineEdit()
        self.rt_bc = W.QLineEdit()
        self.cond = W.QCheckBox("Electron heat conduction")
        self.flcoef = FloatEdit()
        self.hx = W.QCheckBox("Electron-ion heat exchange")
        self.tmax, self.cfl, self.dtinit, self.dtmin, self.dtmax = (FloatEdit() for _ in range(5))
        f.addRow(self.three_t)
        f.addRow(self.rad)
        f.addRow("Group bounds [eV]", self.bounds)
        f.addRow("Radiation boundaries xl xr yl yr", self.rt_bc)
        f.addRow(self.cond)
        f.addRow("Flux limiter coefficient", self.flcoef)
        f.addRow(self.hx)
        f.addRow("tmax [s]", self.tmax)
        f.addRow("CFL", self.cfl)
        f.addRow("dtinit [s]", self.dtinit)
        f.addRow("dtmin [s]", self.dtmin)
        f.addRow("dtmax [s]", self.dtmax)
        for w in (self.three_t, self.rad, self.cond, self.hx):
            w.stateChanged.connect(lambda *_: self.changed.emit())
        for w in (self.bounds, self.rt_bc, self.flcoef, self.tmax, self.cfl, self.dtinit,
                  self.dtmin, self.dtmax):
            w.editingFinished.connect(self.changed)

    def load(self, p: Project):
        ph = p.physics
        self.three_t.setChecked(ph.three_t)
        self.rad.setChecked(ph.radiation)
        self.bounds.setText(", ".join(ffmt(b) for b in ph.rt_group_bounds))
        self.rt_bc.setText(" ".join(ph.rt_bc))
        self.cond.setChecked(ph.conduction)
        self.flcoef.setValue(ph.cond_fl_coef)
        self.hx.setChecked(ph.heat_exchange)
        for w, v in ((self.tmax, ph.tmax), (self.cfl, ph.cfl), (self.dtinit, ph.dtinit),
                     (self.dtmin, ph.dtmin), (self.dtmax, ph.dtmax)):
            w.setValue(v)

    def store(self, p: Project):
        ph = p.physics
        ph.three_t = self.three_t.isChecked()
        ph.radiation = self.rad.isChecked()
        ph.rt_group_bounds = floats(self.bounds.text())
        ph.rt_bc = words(self.rt_bc.text())
        ph.conduction = self.cond.isChecked()
        ph.cond_fl_coef = self.flcoef.value()
        ph.heat_exchange = self.hx.isChecked()
        ph.tmax, ph.cfl, ph.dtinit, ph.dtmin, ph.dtmax = (
            w.value() for w in (self.tmax, self.cfl, self.dtinit, self.dtmin, self.dtmax))


# ----------------------------------------------------------------- output tab
class OutputTab(W.QWidget):
    changed = QtCore.pyqtSignal()

    def __init__(self):
        super().__init__()
        f = W.QFormLayout(self)
        self.basenm, self.log, self.comment, self.pvars = (W.QLineEdit() for _ in range(4))
        self.pit, self.cit = FloatEdit(), FloatEdit()
        self.pis, self.cis = W.QSpinBox(), W.QSpinBox()
        for s in (self.pis, self.cis):
            s.setRange(0, 10_000_000)
            s.setSpecialValueText("off (use the time interval)")
        self.pit.setToolTip("0 = off")
        self.cit.setToolTip("0 = off")
        self.pmat = W.QCheckBox("Write one plot variable per material")
        self.cluster = W.QLineEdit()
        self.cluster.setPlaceholderText("e.g. /tmp/lwegert  (empty: tables next to Config)")
        self.tables = W.QLineEdit()
        self.tables.setPlaceholderText("optional: local folder with .cn4/.prp tables to copy")
        btab = W.QPushButton("…")
        btab.setMaximumWidth(40)
        btab.clicked.connect(self._pick_tables)
        trow = W.QHBoxLayout()
        trow.addWidget(self.tables)
        trow.addWidget(btab)
        f.addRow("File prefix (basenm)", self.basenm)
        f.addRow("Log file", self.log)
        f.addRow("Run comment", self.comment)
        f.addRow("Plot interval time [s]", self.pit)
        f.addRow("Plot interval steps (optional)", self.pis)
        f.addRow("Checkpoint interval time [s]", self.cit)
        f.addRow("Checkpoint interval steps (optional)", self.cis)
        f.addRow("Plot variables", self.pvars)
        f.addRow(self.pmat)
        f.addRow("Table folder on the cluster", self.cluster)
        f.addRow("Local table folder", trow)
        note = W.QLabel("With a table folder on the cluster, flash.par refers to every EOS/opacity "
                        "table as <folder>/<file>, e.g. /tmp/lwegert/polycarbonate_7740.cn4, and "
                        "Config gets no DATAFILES. Copy the tables there before the run.")
        note.setWordWrap(True)
        f.addRow(note)
        for w in (self.cluster, self.tables, self.basenm, self.log, self.comment, self.pvars,
                  self.pit, self.cit):
            w.editingFinished.connect(self.changed)
        for w in (self.pis, self.cis):
            w.valueChanged.connect(lambda *_: self.changed.emit())
        self.pmat.stateChanged.connect(lambda *_: self.changed.emit())

    def _pick_tables(self):
        d = W.QFileDialog.getExistingDirectory(self, "Folder with EOS/opacity tables")
        if d:
            self.tables.setText(d)
            self.changed.emit()

    def load(self, p: Project):
        o = p.output
        self.basenm.setText(o.basenm)
        self.log.setText(o.log_file)
        self.comment.setText(o.run_comment)
        self.pit.setValue(o.plot_interval_time)
        self.pis.setValue(o.plot_interval_step)
        self.cit.setValue(o.checkpoint_interval_time)
        self.cis.setValue(o.checkpoint_interval_step)
        self.pvars.setText(", ".join(o.plot_vars))
        self.pmat.setChecked(o.plot_materials)
        self.tables.setText(o.tables_dir)
        self.cluster.setText(o.cluster_table_dir)

    def store(self, p: Project):
        o = p.output
        o.basenm, o.log_file, o.run_comment = self.basenm.text(), self.log.text(), self.comment.text()
        o.plot_interval_time, o.plot_interval_step = self.pit.value(), self.pis.value()
        o.checkpoint_interval_time, o.checkpoint_interval_step = self.cit.value(), self.cis.value()
        o.plot_vars = words(self.pvars.text())
        o.plot_materials = self.pmat.isChecked()
        o.tables_dir = self.tables.text().strip()
        o.cluster_table_dir = self.cluster.text().strip()


# ----------------------------------------------------------------- cluster tab
class _Worker(QtCore.QThread):
    line = QtCore.pyqtSignal(str)
    finished_with = QtCore.pyqtSignal(object)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def run(self):
        try:
            res = self.fn(self.line.emit)
        except Exception as e:  # noqa: BLE001
            self.line.emit(f"ERROR: {e}")
            res = None
        self.finished_with.emit(res)


class ClusterTab(W.QWidget):
    """Build the setup on the cluster and submit the job (see flashgen/cluster.py)."""
    changed = QtCore.pyqtSignal()
    job_submitted = QtCore.pyqtSignal()

    def __init__(self, project_getter):
        super().__init__()
        self.project_getter = project_getter
        self.worker = None
        self.last_job = ""
        v = W.QVBoxLayout(self)
        cols = W.QHBoxLayout()

        con = W.QGroupBox("Connection and paths (personal, saved in ~/.flashgen/cluster.yaml)")
        cf = W.QFormLayout(con)
        self.s = {}

        def add(key, label, ph=""):
            w = W.QLineEdit()
            w.setPlaceholderText(ph)
            self.s[key] = w
            cf.addRow(label, w)
            w.editingFinished.connect(self._save_settings)

        add("login_host", "Login host", "cluster login node")
        add("jump_host", "Jump host", "optional, e.g. user@gateway")
        add("user", "User name", "e.g. lwegert")
        add("ssh_options", "Extra ssh options")
        add("flash_dir", "FLASH directory", "~/FLASH4.8")
        add("site", "FLASH site (-site=)", "empty: the login host, e.g. virgo4.hpc.gsi.de")
        add("build_library", "Build library", "/u/USER/WorkDirectory/flash_builds")
        add("sim_base", "Simulation folder",
            "optional, e.g. /u/USER/WorkDirectory/Simulations (linked into SimulationMain)")
        add("container_command", "Build container command",
            "runs: <this> bash -lc '<setup && make>'; empty = no container")
        preset = W.QPushButton("Use GSI container (pp-dask)")
        preset.setToolTip(cluster.GSI_CONTAINER)
        preset.clicked.connect(self._gsi_container)
        cf.addRow("", preset)
        add("run_base", "Run folder base", "/lustre/phx/<user>")
        add("table_store", "Table store on cluster", "folder with the .cn4 tables")
        add("run_image", "Run container image (.sif)")
        add("bind_paths", "APPTAINER_BINDPATH")
        add("mail", "Slurm mail address", "optional")
        self.make_jobs = W.QSpinBox()
        self.make_jobs.setRange(1, 256)
        self.make_jobs.valueChanged.connect(lambda *_: self._save_settings())
        cf.addRow("make -j", self.make_jobs)
        note = W.QLabel("“USER” in a path is replaced by the user name. ssh uses your keys, agent, "
                        "Kerberos ticket and ~/.ssh/config, as in the terminal the GUI was started "
                        "from; BatchMode=yes makes it fail instead of asking for a password, so set "
                        "up key login (ssh-copy-id) first. The jump host is skipped when the GUI "
                        "already runs on it (e.g. on lxpool).")
        note.setWordWrap(True)
        cf.addRow(note)
        cols.addWidget(con, 3)

        right = W.QVBoxLayout()
        job = W.QGroupBox("Job (saved with the project)")
        jf = W.QFormLayout(job)
        self.j_ntasks, self.j_rpn = W.QSpinBox(), W.QSpinBox()
        for sp in (self.j_ntasks, self.j_rpn):
            sp.setRange(1, 100000)
        self.j_mem, self.j_part, self.j_time, self.j_name = (W.QLineEdit() for _ in range(4))
        self.j_name.setPlaceholderText("simulation name")
        jf.addRow("MPI ranks (-c)", self.j_ntasks)
        jf.addRow("Ranks per node (-r)", self.j_rpn)
        jf.addRow("Memory per CPU (-m)", self.j_mem)
        jf.addRow("Partition / queue (-q)", self.j_part)
        jf.addRow("Wall time", self.j_time)
        jf.addRow("Job name", self.j_name)
        for w in (self.j_mem, self.j_part, self.j_time, self.j_name):
            w.editingFinished.connect(self.changed)
        for w in (self.j_ntasks, self.j_rpn):
            w.valueChanged.connect(lambda *_: self.changed.emit())
        right.addWidget(job)

        stp = W.QGroupBox("Run")
        sl = W.QFormLayout(stp)
        self.tables_loc = W.QComboBox()
        self.tables_loc.addItem("Run folder, then /tmp/<user> on every node",
                                "node_tmp")
        self.tables_loc.addItem("Run folder only (flash.par without path)", "run_dir")
        self.tables_loc.currentIndexChanged.connect(lambda *_: self.changed.emit())
        sl.addRow("EOS/opacity tables", self.tables_loc)
        self.run_name = W.QLineEdit()
        self.run_name.setPlaceholderText("automatic: <simulation>_<date>_<time>")
        sl.addRow("Run folder name", self.run_name)
        brow = W.QHBoxLayout()
        self.build = W.QComboBox()
        self.build.setMinimumContentsLength(28)
        self.build.addItem("Build new (and save it to the library)", "")
        self.build.currentIndexChanged.connect(self._build_changed)
        self.b_builds = W.QPushButton("List builds")
        self.b_builds.setToolTip("Read the build library on the cluster")
        self.b_builds.clicked.connect(self._list_builds)
        brow.addWidget(self.build, 1)
        brow.addWidget(self.b_builds)
        sl.addRow("flash4", brow)
        self.build_info = W.QLabel("")
        self.build_info.setWordWrap(True)
        sl.addRow(self.build_info)
        self._builds: dict = {}
        right.addWidget(stp)
        cols.addLayout(right, 2)
        v.addLayout(cols)

        btns = W.QHBoxLayout()
        self.b_test = W.QPushButton("Test connection")
        self.b_plan = W.QPushButton("Prepare steps")
        self.b_plan.setToolTip("Build the list of commands from the current project")
        self.b_one = W.QPushButton("Run selected step")
        self.b_next = W.QPushButton("Run next step")
        self.b_all = W.QPushButton("Run all checked steps")
        self.b_all.setMinimumHeight(32)
        for b in (self.b_test, self.b_plan):
            btns.addWidget(b)
        btns.addStretch()
        for b in (self.b_one, self.b_next, self.b_all):
            btns.addWidget(b)
        v.addLayout(btns)

        split = W.QSplitter(QtCore.Qt.Orientation.Horizontal)
        self.step_list = W.QListWidget()
        self.step_list.setMinimumWidth(340)
        split.addWidget(self.step_list)
        mono = QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.SystemFont.FixedFont)
        sv = W.QWidget()
        svl = W.QVBoxLayout(sv)
        svl.setContentsMargins(0, 0, 0, 0)
        self.script_label = W.QLabel("Commands of the selected step (editable, run on the "
                                     "login node with ssh … bash -s)")
        self.script_label.setWordWrap(True)
        svl.addWidget(self.script_label)
        self.script = W.QPlainTextEdit()
        self.script.setFont(mono)
        svl.addWidget(self.script)
        split.addWidget(sv)
        split.setSizes([340, 560])
        self.log = W.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFont(mono)
        vs = W.QSplitter(QtCore.Qt.Orientation.Vertical)
        vs.addWidget(split)
        vs.addWidget(self.log)
        vs.setMinimumHeight(320)
        v.addWidget(vs, 1)
        self._plan: list = []
        self._plan_p = None
        self._plan_cs = None
        self._plan_name = ""
        self.step_list.currentRowChanged.connect(self._show_step)
        self.script.textChanged.connect(self._script_edited)
        self.b_test.clicked.connect(self._test)
        self.b_plan.clicked.connect(self._prepare)
        self.b_one.clicked.connect(lambda: self._run_steps("selected"))
        self.b_next.clicked.connect(lambda: self._run_steps("next"))
        self.b_all.clicked.connect(lambda: self._run_steps("all"))
        self._load_settings()

    # settings ---------------------------------------------------------
    def settings(self) -> "cluster.ClusterSettings":
        cs = copy.deepcopy(self._base)     # keeps keys without a field, e.g. ssh_command
        for k, w in self.s.items():
            setattr(cs, k, w.text().strip())
        cs.make_jobs = self.make_jobs.value()
        return cs

    def _load_settings(self):
        cs = cluster.ClusterSettings.load()
        self._base = cs
        for k, w in self.s.items():
            w.setText(str(getattr(cs, k)))
        self.make_jobs.blockSignals(True)
        self.make_jobs.setValue(cs.make_jobs)
        self.make_jobs.blockSignals(False)

    def _save_settings(self):
        try:
            self.settings().save()
        except OSError as e:
            self._log(f"Could not save settings: {e}")

    def _gsi_container(self):
        self.s["container_command"].setText(cluster.GSI_CONTAINER)
        self._save_settings()

    # project ----------------------------------------------------------
    def load(self, p: Project):
        j = p.job
        self.j_ntasks.setValue(j.ntasks)
        self.j_rpn.setValue(j.ranks_per_node)
        self.j_mem.setText(j.mem_per_cpu)
        self.j_part.setText(j.partition)
        self.j_time.setText(j.time)
        self.j_name.setText(j.job_name)
        self._select_build(j.build)
        i = self.tables_loc.findData(j.tables_location)
        self.tables_loc.blockSignals(True)
        self.tables_loc.setCurrentIndex(max(i, 0))
        self.tables_loc.blockSignals(False)

    def store(self, p: Project):
        j = p.job
        j.ntasks, j.ranks_per_node = self.j_ntasks.value(), self.j_rpn.value()
        j.mem_per_cpu, j.partition = self.j_mem.text().strip(), self.j_part.text().strip()
        j.time, j.job_name = self.j_time.text().strip(), self.j_name.text().strip()
        j.tables_location = self.tables_loc.currentData() or "run_dir"
        j.build = self.build.currentData() or ""

    # actions ----------------------------------------------------------
    def _log(self, text):
        self.log.appendPlainText(text)
        self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    def _busy(self, busy):
        for b in (self.b_test, self.b_plan, self.b_one, self.b_next, self.b_all, self.b_builds):
            b.setEnabled(not busy)
        self.script.setReadOnly(busy)

    def _start(self, fn, done=None):
        if self.worker is not None and self.worker.isRunning():
            return
        self._busy(True)
        self.worker = _Worker(fn)
        self.worker.line.connect(self._log)
        self.worker.finished_with.connect(lambda res: (self._busy(False), done and done(res)))
        self.worker.start()

    def _run_name(self, p):
        return self.run_name.text().strip() or cluster.default_run_name(p)

    ICONS = {"": "○", "running": "✱", "ok": "✓", "failed": "✗", "skipped": "–"}

    # build library ----------------------------------------------------
    def _select_build(self, name: str):
        self.build.blockSignals(True)
        if name and self.build.findData(name) < 0:
            self.build.addItem(name, name)
        self.build.setCurrentIndex(max(self.build.findData(name), 0))
        self.build.blockSignals(False)
        self._show_compat()

    def _build_changed(self, *_):
        self._show_compat()
        self.changed.emit()

    def _cluster_project(self):
        return cluster.for_cluster(self.project_getter(), self.settings())

    def _compat(self, name: str) -> list[str] | None:
        """Differences to a listed build, None if the build is not known (not listed)."""
        e = self._builds.get(name)
        if e is None:
            return None
        return cluster.compare_build(e, self._cluster_project())

    def _show_compat(self):
        try:
            self._show_compat_()
        except Exception as e:  # noqa: BLE001  (project not valid yet)
            self.build_info.setText(f"(build check not possible yet: {e})")

    def _show_compat_(self):
        name = self.build.currentData() or ""
        if not name:
            q = self._cluster_project()
            have = cluster.build_name(q) in self._builds
            self.build_info.setText(
                f"A new build is saved as {cluster.build_name(q)}."
                + (" ✓ The library already has a build of exactly these sources; you can "
                   "select it above to skip setup and make." if have else ""))
            return
        d = self._compat(name)
        if d is None:
            self.build_info.setText("Click “List builds” to check this build against the project.")
        elif not d:
            self.build_info.setText("<span style='color:#1a7f37'>✓ Compatible: same compiled "
                                    "sources, only flash.par differs.</span>")
        else:
            self.build_info.setText("<span style='color:#c00'>⚠ Not compatible:<br>• "
                                    + "<br>• ".join(d) + "</span>")

    def _list_builds(self):
        cs = self.settings()
        if not cs.login_host.strip():
            self._log("✗ Set the login host first.")
            return
        self._log(f"Reading the build library {cs.expand(cs.build_library)} …")

        def done(builds):
            if builds is None:
                self._log("✗ Could not read the build library.")
                return
            self._builds = {b["name"]: b for b in builds}
            q = self._cluster_project()
            cur = self.build.currentData() or ""
            self.build.blockSignals(True)
            self.build.clear()
            self.build.addItem("Build new (and save it to the library)", "")
            for b in builds:
                ok = not cluster.compare_build(b, q)
                label = f"{'✓' if ok else '⚠'} {b['name']}  ({b.get('built', '?')})"
                self.build.addItem(label, b["name"])
            self.build.blockSignals(False)
            self._select_build(cur)
            n_ok = sum(not cluster.compare_build(b, q) for b in builds)
            self._log(f"{len(builds)} builds in the library, {n_ok} compatible with this "
                      "project (✓).")

        self._start(lambda log: cluster.list_builds(cs, log), done)

    def _prepare(self) -> bool:
        """Build the step list from the current project and settings."""
        p, cs = self.project_getter(), self.settings()
        p = cluster.for_cluster(p, cs)
        self.log.clear()
        problems = p.validate() + cluster.check(p, cs)
        for e in problems:
            self._log("⚠ " + e)
        if not cs.container_command.strip():
            self._log("⚠ No build container command: setup + make run directly on the login "
                      "node. Click “Use GSI container (pp-dask)” to build in the container.")
        if p.job.build:
            d = self._compat(p.job.build)
            if d is None:
                self._log(f"⚠ Build {p.job.build} was not checked; click “List builds”.")
            for e in d or []:
                self._log(f"⚠ Build {p.job.build} does not fit: {e}")
        self._plan_p, self._plan_cs = p, cs
        self._plan_name = self._run_name(p)
        self._plan = cluster.plan(p, cs, self._plan_name)
        self.step_list.blockSignals(True)
        self.step_list.clear()
        for i, st in enumerate(self._plan, 1):
            it = W.QListWidgetItem()
            it.setFlags(it.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(QtCore.Qt.CheckState.Checked)
            self.step_list.addItem(it)
        self.step_list.blockSignals(False)
        self._refresh_items()
        self.step_list.setCurrentRow(0)
        self._log(f"Prepared {len(self._plan)} steps for run folder "
                  f"{cs.expand(cs.run_base).rstrip('/')}/{self._plan_name}. Select a step to "
                  "see and edit its commands, then run them one by one or all at once.")
        return not problems

    def _refresh_items(self):
        for i, st in enumerate(self._plan):
            it = self.step_list.item(i)
            if it is not None:
                it.setText(f"{self.ICONS.get(st.status, '?')}  {i + 1}. {st.title}")

    def _show_step(self, row):
        self.script.blockSignals(True)
        if 0 <= row < len(self._plan):
            st = self._plan[row]
            self.script.setPlainText(st.script)
            self.script_label.setText(
                f"Step {row + 1}: {st.title}. "
                + ("Runs on the login node with the generated files as tar.gz on stdin."
                   if st.upload else "Runs on the login node with ssh … bash -s (editable).")
                + f"  Run folder name: {self._plan_name}")
        else:
            self.script.setPlainText("")
        self.script.blockSignals(False)

    def _script_edited(self):
        row = self.step_list.currentRow()
        if 0 <= row < len(self._plan):
            self._plan[row].script = self.script.toPlainText()

    def _checked(self, i) -> bool:
        it = self.step_list.item(i)
        return it is not None and it.checkState() == QtCore.Qt.CheckState.Checked

    def _run_steps(self, mode: str):
        if not self._plan and not self._prepare():
            return
        if not self._plan:
            return
        n = len(self._plan)
        if mode == "selected":
            idx = [self.step_list.currentRow()] if 0 <= self.step_list.currentRow() < n else []
        else:
            pending = [i for i in range(n) if self._checked(i) and self._plan[i].status != "ok"]
            idx = pending[:1] if mode == "next" else pending
        if not idx:
            self._log("Nothing to run: all checked steps are done. Click “Prepare steps” "
                      "for a new run.")
            return
        problems = cluster.check(self._plan_p, self._plan_cs)
        if problems:
            W.QMessageBox.warning(self, "Cannot start", "\n".join(problems))
            return
        p, cs = self._plan_p, self._plan_cs
        bad = self._compat(p.job.build) if p.job.build else None
        if bad and any(self._plan[i].key == "run_folder" for i in idx) and W.QMessageBox.question(
                self, "Build does not fit",
                f"Build {p.job.build} does not fit this project:\n• " + "\n• ".join(bad)
                + "\n\nUse it anyway?") != W.QMessageBox.StandardButton.Yes:
            return
        if any(self._plan[i].key == "submit" for i in idx) and W.QMessageBox.question(
                self, "Submit job",
                f"Submit {p.sim_name} with {p.job.ntasks} ranks on '{p.job.partition}' "
                f"for {p.job.time}?\nRun folder: {cs.expand(cs.run_base).rstrip('/')}/"
                f"{self._plan_name}") != W.QMessageBox.StandardButton.Yes:
            return
        steps = [self._plan[i] for i in idx]

        def work(log):
            job = None
            for st in steps:
                st.status = "running"
                r = cluster.run_step(st, p, cs, log)
                job = r["job_id"] or job
                if not r["ok"]:
                    return {"ok": False, "job_id": job}
            return {"ok": True, "job_id": job}

        def done(res):
            self._refresh_items()
            if not res:
                return
            if res.get("job_id"):
                self.last_job = res["job_id"]
                run_dir = f"{cs.expand(cs.run_base).rstrip('/')}/{self._plan_name}"
                try:
                    cluster.record_job(p, cs, res["job_id"], run_dir)
                except OSError as e:
                    self._log(f"Could not save the job list: {e}")
                self.job_submitted.emit()
                self._log(f"\n✓ submitted: job {res['job_id']}. Follow it in the Jobs tab.")
            elif res.get("ok"):
                rest = [i for i in range(n) if self._checked(i) and self._plan[i].status != "ok"]
                self._log("\n✓ step done." + (f" Next: {rest[0] + 1}. {self._plan[rest[0]].title}"
                                               if rest else " All checked steps are done."))
                if mode != "selected" and rest:
                    self.step_list.setCurrentRow(rest[0])
            else:
                self._log("\n✗ step failed, see the log above. You can edit its commands and "
                          "run it again.")

        for st in steps:
            st.status = "running" if st is steps[0] else st.status
        self._refresh_items()
        self._start(work, done)

    def _test(self):
        cs = self.settings()
        self.log.clear()
        if not cs.login_host.strip():
            self._log("✗ Set the login host first.")
            return
        self._log(f"Connecting to {cs.target()}"
                  + (f" via {cluster.jump_host(cs)}" if cluster.jump_host(cs) else "") + " …")
        self._start(lambda log: cluster.test_connection(cs, log),
                    lambda ok: self._log("✓ connection works" if ok else "✗ connection failed"))



# ----------------------------------------------------------------- jobs tab
class JobsTab(W.QWidget):
    """Submitted jobs: Slurm state, current FLASH step, log, cancel."""
    COLS = ["Job ID", "Simulation", "State", "Step", "Sim. time [s]", "Progress", "dt [s]",
            "Run time", "Submitted", "Run folder"]

    def __init__(self, settings_getter):
        super().__init__()
        self.settings_getter = settings_getter
        self.worker = None
        self.jobs: list = []
        self.info: dict = {}
        v = W.QVBoxLayout(self)
        btns = W.QHBoxLayout()
        self.b_refresh = W.QPushButton("Refresh")
        self.auto = W.QCheckBox("Refresh every")
        self.auto_s = W.QSpinBox()
        self.auto_s.setRange(15, 3600)
        self.auto_s.setValue(60)
        self.auto_s.setSuffix(" s")
        self.b_log = W.QPushButton("Show FLASH log")
        self.b_out = W.QPushButton("Show job output")
        self.b_cancel = W.QPushButton("Cancel job")
        self.b_add = W.QPushButton("Add job …")
        self.b_remove = W.QPushButton("Remove from list")
        for b in (self.b_refresh, self.auto, self.auto_s):
            btns.addWidget(b)
        btns.addStretch()
        for b in (self.b_log, self.b_out, self.b_cancel, self.b_add, self.b_remove):
            btns.addWidget(b)
        v.addLayout(btns)
        self.table = W.QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(W.QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(W.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().setVisible(False)
        v.addWidget(self.table, 2)
        self.updated = W.QLabel("Jobs you submit from the Cluster tab appear here. "
                                "Click Refresh to ask the cluster for their state.")
        self.updated.setWordWrap(True)
        v.addWidget(self.updated)
        self.log = W.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.SystemFont.FixedFont))
        v.addWidget(self.log, 3)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.auto.toggled.connect(self._auto)
        self.auto_s.valueChanged.connect(lambda *_: self._auto(self.auto.isChecked()))
        self.b_refresh.clicked.connect(self.refresh)
        self.b_log.clicked.connect(lambda: self._tail("log"))
        self.b_out.clicked.connect(lambda: self._tail("out"))
        self.b_cancel.clicked.connect(self._cancel)
        self.b_add.clicked.connect(self._add)
        self.b_remove.clicked.connect(self._remove)
        self.reload()

    # list -------------------------------------------------------------
    def reload(self):
        self.jobs = cluster.load_jobs()
        self._fill()

    def _fill(self):
        sel = self._current()
        self.table.setRowCount(len(self.jobs))
        for r, j in enumerate(self.jobs):
            i = self.info.get(j.job_id, {})
            prog = i.get("progress")
            vals = [j.job_id, j.sim, i.get("state", ""),
                    "" if i.get("step") is None else str(i["step"]),
                    "" if i.get("time") is None else f"{i['time']:.4g}",
                    "" if prog is None else f"{prog:.1f} %",
                    "" if i.get("dt") is None else f"{i['dt']:.3g}",
                    i.get("elapsed", ""), j.submitted, j.run_dir]
            for c, t in enumerate(vals):
                it = W.QTableWidgetItem(t)
                if c == 2 and t:
                    color = {"RUNNING": "#1a7f37", "PENDING": "#9a6700", "COMPLETED": "#555555"
                             }.get(t, "#c00000")
                    it.setForeground(QtGui.QColor(color))
                self.table.setItem(r, c, it)
        self.table.resizeColumnsToContents()
        if sel is not None:
            for r, j in enumerate(self.jobs):
                if j.job_id == sel.job_id:
                    self.table.selectRow(r)

    def _current(self):
        r = self.table.currentRow()
        return self.jobs[r] if 0 <= r < len(self.jobs) else None

    def _log(self, text):
        self.log.appendPlainText(text)

    def _busy(self, busy):
        for b in (self.b_refresh, self.b_log, self.b_out, self.b_cancel):
            b.setEnabled(not busy)

    def _start(self, fn, done=None):
        if self.worker is not None and self.worker.isRunning():
            return False
        self._busy(True)
        self.worker = _Worker(fn)
        self.worker.line.connect(self._log)
        self.worker.finished_with.connect(lambda res: (self._busy(False), done and done(res)))
        self.worker.start()
        return True

    def _auto(self, on):
        self.timer.stop()
        if on:
            self.timer.start(self.auto_s.value() * 1000)

    # actions ----------------------------------------------------------
    def refresh(self):
        self.jobs = cluster.load_jobs()
        if not self.jobs:
            self._fill()
            return
        cs, jobs = self.settings_getter(), list(self.jobs)
        if not cs.login_host.strip():
            self.updated.setText("Set the login host in the Cluster tab first.")
            return

        def done(info):
            if info is None:
                self.updated.setText("✗ Could not reach the cluster, see below.")
                return
            self.info = info
            self._fill()
            self.updated.setText("Updated " + QtCore.QTime.currentTime().toString("HH:mm:ss")
                                 + ". Step and time come from the FLASH log file in the run "
                                 "folder (or the job output).")

        self.updated.setText("Asking the cluster …")
        self._start(lambda log: cluster.job_info(cs, jobs, log), done)

    def _tail(self, which):
        j = self._current()
        if j is None:
            self._log("Select a job first.")
            return
        path = (f"{j.run_dir}/{j.log_file}" if which == "log"
                else f"{j.run_dir}/{j.job_id}.out.log")
        cs = self.settings_getter()
        self.log.clear()
        self._start(lambda log: cluster.tail_file(cs, path, 40, log))

    def _cancel(self):
        j = self._current()
        if j is None:
            self._log("Select a job first.")
            return
        if W.QMessageBox.question(
                self, "Cancel job",
                f"Cancel job {j.job_id} ({j.sim}) with scancel?\nThe run folder is kept."
        ) != W.QMessageBox.StandardButton.Yes:
            return
        cs = self.settings_getter()
        self._start(lambda log: cluster.cancel_job(cs, j.job_id, log),
                    lambda ok: QtCore.QTimer.singleShot(2000, self.refresh) if ok else None)

    def _add(self):
        jid, ok = W.QInputDialog.getText(self, "Add job", "Slurm job ID:")
        if not ok or not jid.strip():
            return
        rd, ok = W.QInputDialog.getText(self, "Add job", "Run folder on the cluster:")
        if not ok:
            return
        lf, ok = W.QInputDialog.getText(self, "Add job", "FLASH log file name (log_file):",
                                        text="lasslab.log")
        if not ok:
            return
        jobs = [j for j in cluster.load_jobs() if j.job_id != jid.strip()]
        jobs.insert(0, cluster.JobRecord(job_id=jid.strip(), sim="", run_dir=rd.strip(),
                                         log_file=lf.strip()))
        cluster.save_jobs(jobs)
        self.reload()

    def _remove(self):
        j = self._current()
        if j is None:
            return
        cluster.save_jobs([x for x in cluster.load_jobs() if x.job_id != j.job_id])
        self.info.pop(j.job_id, None)
        self.reload()


# ----------------------------------------------------------------- files tab
class FilesTab(W.QWidget):
    changed = QtCore.pyqtSignal()
    MODES = [("For the cluster (exactly what is uploaded)", "cluster"),
             ("Local, as set in the Output tab", "local")]

    def __init__(self, settings_getter):
        super().__init__()
        self.settings_getter = settings_getter
        v = W.QVBoxLayout(self)
        top = W.QHBoxLayout()
        top.addWidget(W.QLabel("Show files"))
        self.mode = W.QComboBox()
        for t, k in self.MODES:
            self.mode.addItem(t, k)
        self.mode.setToolTip("“For the cluster” applies the Cluster tab settings (table paths "
                             "in flash.par, no DATAFILES) and is also what “Generate files” "
                             "writes.")
        self.mode.currentIndexChanged.connect(lambda *_: self.changed.emit())
        top.addWidget(self.mode, 1)
        v.addLayout(top)
        self.setup = W.QLineEdit()
        self.setup.setReadOnly(True)
        v.addWidget(W.QLabel("Setup line:"))
        v.addWidget(self.setup)
        self.tabs = W.QTabWidget()
        self.edits = {}
        mono = QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.SystemFont.FixedFont)
        for n in ("Config", "flash.par", "Simulation_data.F90", "Simulation_init.F90",
                  "Simulation_initBlock.F90", "Makefile", "Simulation_customizeProlong.F90",
                  cluster.JOB_SCRIPT):
            e = W.QPlainTextEdit()
            e.setReadOnly(True)
            e.setFont(mono)
            self.edits[n] = e
            self.tabs.addTab(e, n)
        v.addWidget(self.tabs)

    def for_cluster(self) -> bool:
        return self.mode.currentData() == "cluster"

    def target(self, p: Project) -> Project:
        """The project as the files are previewed and generated."""
        return cluster.for_cluster(p, self.settings_getter()) if self.for_cluster() else p

    def show_project(self, p: Project, problems: list[str]):
        if problems:
            for e in self.edits.values():
                e.setPlainText("Project not valid yet:\n  - " + "\n  - ".join(problems))
            self.setup.setText("")
            return
        q = self.target(p)
        texts = {"Config": make_config(q), "flash.par": make_par(q),
                 "Simulation_data.F90": make_data(q), "Simulation_init.F90": make_init(q),
                 "Simulation_initBlock.F90": make_initblock(q), "Makefile": make_makefile(q),
                 "Simulation_customizeProlong.F90": make_customize_prolong(q)}
        if self.for_cluster():
            texts.update(cluster.job_scripts(q, self.settings_getter()))
        else:
            texts[cluster.JOB_SCRIPT] = "(only for the cluster: choose “For the cluster” above)"
        for n, e in self.edits.items():
            pos = e.verticalScrollBar().value()
            e.setPlainText(texts.get(n, ""))
            e.verticalScrollBar().setValue(pos)
        self.setup.setText(setup_command(q))


# ----------------------------------------------------------------- main window
class MainWindow(W.QMainWindow):
    def __init__(self, project: Project | None = None, path: str | None = None):
        super().__init__()
        self.path = path
        self.resize(1450, 900)
        self.tabs = W.QTabWidget()
        self.mesh = MeshTab()
        self.mats = MaterialTab()
        self.regs = RegionTab(self.mats.names)
        self.laser = LaserTab(self._current_mesh)
        self.phys = PhysicsTab()
        self.out = OutputTab()
        self.cluster = ClusterTab(self.project)
        self.files = FilesTab(self.cluster.settings)
        self.mats.settings_getter = self.cluster.settings
        self.mats.renamed.connect(self.regs.rename_materials)
        self.jobs = JobsTab(self.cluster.settings)
        self.cluster.job_submitted.connect(self.jobs.refresh)
        for w, t in ((self.mesh, "Domain && mesh"), (self.mats, "Materials"),
                     (self.regs, "Regions"), (self.laser, "Laser"),
                     (self.phys, "Physics && time"), (self.out, "Output"),
                     (self.files, "Files (preview)"), (self.cluster, "Cluster"),
                     (self.jobs, "Jobs")):
            sc = W.QScrollArea()
            sc.setWidgetResizable(True)
            sc.setWidget(w)
            self.tabs.addTab(sc, t)
        self.preview = Preview()
        right = W.QWidget()
        rv = W.QVBoxLayout(right)
        rv.addWidget(W.QLabel("<b>Geometry preview</b>"))
        rv.addWidget(self.preview, 1)
        self.status = W.QLabel()
        self.status.setWordWrap(True)
        rv.addWidget(self.status)
        gen = W.QPushButton("Generate files …")
        gen.setMinimumHeight(36)
        gen.clicked.connect(self.export)
        rv.addWidget(gen)
        split = W.QSplitter()
        split.addWidget(self.tabs)
        split.addWidget(right)
        split.setSizes([980, 470])
        self.setCentralWidget(split)
        self._menu()

        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self.refresh)
        for t in (self.mesh, self.regs, self.laser, self.phys, self.out, self.cluster,
                  self.files):
            t.changed.connect(self._timer.start)
        self.mesh.changed.connect(self.laser.update_info)
        self.mats.changed.connect(self._materials_changed)
        self.mesh.ndim.currentIndexChanged.connect(
            lambda *_: self.regs.set_ndim(int(self.mesh.ndim.currentText())))
        self.load(project or self._default())

    def _current_mesh(self):
        p = Project()
        self.mesh.store(p)
        return p.mesh

    @staticmethod
    def _default() -> Project:
        here = os.path.join(os.path.dirname(__file__), "..", "examples", "laserslab.yaml")
        if os.path.exists(here):
            return Project.load(here)
        return Project(materials=[copy.deepcopy(library.BUILTIN["Helium (He, gas)"]),
                                  copy.deepcopy(library.BUILTIN["Aluminium (Al)"])],
                       background="he")

    def _menu(self):
        mb = self.menuBar().addMenu("&File")
        for txt, sc, fn in (("New", "Ctrl+N", self.new), ("Open …", "Ctrl+O", self.open),
                            ("Save", "Ctrl+S", self.save),
                            ("Save as …", "Ctrl+Shift+S", self.save_as),
                            ("Generate files …", "Ctrl+E", self.export),
                            ("Quit", "Ctrl+Q", self.close)):
            a = QtGui.QAction(txt, self)
            a.setShortcut(sc)
            a.triggered.connect(fn)
            mb.addAction(a)

    def _materials_changed(self):
        self.regs.refresh_materials()
        self._timer.start()

    def load(self, p: Project):
        self.mesh.load(p)
        self.regs.ndim = p.mesh.ndim
        self.mats.load(p)
        self.regs.set_regions(p.regions)
        self.laser.load(p)
        self.phys.load(p)
        self.out.load(p)
        self.cluster.load(p)
        self._extra = dict(p.extra_par)
        self.refresh()

    def project(self) -> Project:
        p = Project()
        self.mesh.store(p)
        self.mats.store(p)
        p.regions = self.regs.regions()
        self.laser.store(p)
        self.phys.store(p)
        self.out.store(p)
        self.cluster.store(p)
        p.extra_par = dict(self._extra)
        return p

    def refresh(self):
        self.mats.set_local_table_dir(self.out.tables.text())
        p = self.project()
        problems = p.validate()
        self.preview.show_project(p)
        self.files.show_project(p, problems)
        self.cluster._show_compat()
        self.laser.update_info()
        if problems:
            self.status.setText("<span style='color:#c00'>⚠ " + "<br>⚠ ".join(problems) + "</span>")
        else:
            self.status.setText("<span style='color:#080'>✓ Project is valid.</span>")
        self.setWindowTitle(f"FLASH Interface – {p.sim_name}"
                            + (f" [{os.path.basename(self.path)}]" if self.path else ""))

    # file actions -----------------------------------------------------
    def new(self):
        self.path = None
        self.load(self._default())

    def open(self):
        fn, _ = W.QFileDialog.getOpenFileName(self, "Open project", "", "Project (*.yaml *.yml)")
        if fn:
            try:
                self.load(Project.load(fn))
                self.path = fn
            except Exception as e:  # noqa: BLE001
                W.QMessageBox.critical(self, "Error", f"Could not load {fn}:\n{e}")

    def save(self):
        if not self.path:
            return self.save_as()
        self.project().save(self.path)
        self.statusBar().showMessage(f"Saved: {self.path}", 4000)
        self.refresh()

    def save_as(self):
        fn, _ = W.QFileDialog.getSaveFileName(self, "Save project", "project.yaml",
                                              "Project (*.yaml)")
        if fn:
            self.path = fn
            self.save()

    def export(self):
        p = self.project()
        problems = p.validate()
        if problems:
            W.QMessageBox.warning(self, "Project not valid", "\n".join(problems))
            return
        base = W.QFileDialog.getExistingDirectory(
            self, f"Choose target folder (a subfolder '{p.sim_name}' is created)")
        if not base:
            return
        out = os.path.join(base, p.sim_name)
        if os.path.exists(out) and os.listdir(out):
            r = W.QMessageBox.question(self, "Folder exists",
                                       f"{out} already exists. Overwrite the files?")
            if r != W.QMessageBox.StandardButton.Yes:
                return
        q = self.files.target(p)
        files = generate(q, out)
        if self.files.for_cluster():
            for name, text in cluster.job_scripts(q, self.cluster.settings()).items():
                with open(os.path.join(out, name), "w", encoding="utf-8", newline="\n") as f:
                    f.write(text)
        p.save(os.path.join(out, "project.yaml"))
        miss = files["_missing_tables"]
        warn = (f"\n\nNote: these tables are still missing in the folder:\n{miss}" if miss else "")
        W.QMessageBox.information(
            self, "Done",
            f"Files written to\n{out}\n\nNext step on the cluster:\n"
            f"{setup_command(q)}\n\n(see README.txt in the folder){warn}")


def main(argv=None) -> int:
    argv = sys.argv if argv is None else argv
    app = W.QApplication.instance() or W.QApplication(argv)
    p, path = None, None
    if len(argv) > 1 and argv[1].endswith((".yaml", ".yml")):
        path = argv[1]
        p = Project.load(path)
    win = MainWindow(p, path)
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
