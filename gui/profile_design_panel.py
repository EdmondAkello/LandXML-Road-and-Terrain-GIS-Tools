"""The Design tab of the profile viewer: design a vertical profile on the long section and save it to LandXML.

The chart does the dragging (``ProfileChart.editor``); this panel holds the design, the selected PVI's properties, its
PVI table, the checks against a design standard, the optimised first design and saving. Everything is in the file's
own station and level units.

Saving: the first save writes a copy of the source LandXML (the source is never changed); later saves write into that
copy without asking. The bar shows whether the design on the chart is saved.
"""

from __future__ import annotations

import os
import time

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..landxml.criteria import list_standards, load_criteria
from ..landxml.profile import read_profile_controls
from ..landxml.profile_design import ProfileDesign, splice_profile
from ..landxml.profile_optimise import OptimiseOptions, optimise_profile, profile_advisories

SEVERITY_COLOURS = {"high": "#b3261e", "medium": "#b26a00", "low": "#5b6575", "advice": "#1f6f8b", "info": "#2e7d32"}
COLUMNS = ["Station", "Level", "Curve", "K", "Grade after (%)"]


def _spin(low, high, decimals, suffix="", special=None, step=1.0):
    spin = QDoubleSpinBox()
    spin.setRange(low, high)
    spin.setDecimals(decimals)
    spin.setSingleStep(step)
    spin.setKeyboardTracking(False)
    if suffix:
        spin.setSuffix(suffix)
    if special:
        spin.setSpecialValueText(special)
    return spin


class OptimiseDialog(QDialog):
    """Settings of the optimised profile: fit, spacing, grades, curves, dips and control levels."""

    def __init__(self, parent=None, max_grade=0.0, unit="m"):
        super().__init__(parent)
        self.setWindowTitle("Optimised design profile")
        form = QFormLayout(self)
        intro = QLabel("Fits PVIs to the ground within a tolerance, keeps them apart, holds the grade limit, passes over "
                       "narrow dips and over your control levels, and puts a curve at every PVI from the standard's K "
                       "for the design speed. Everything stays editable afterwards.")
        intro.setWordWrap(True)
        form.addRow(intro)
        self.tolerance = _spin(0.05, 100.0, 2, f" {unit}", step=0.5)
        self.tolerance.setValue(1.0)
        self.tolerance.setToolTip("How far the tangents may stray from the smoothed ground: larger means fewer PVIs and "
                                  "more earthworks.")
        self.spacing = _spin(0.0, 100000.0, 0, f" {unit}", "from the curve lengths", 50.0)
        self.above = _spin(-10.0, 20.0, 2, f" {unit}", step=0.1)
        self.above.setToolTip("Lift of the whole design over the ground (an embankment for drainage), or below it.")
        self.grade = _spin(0.0, 30.0, 1, " %", "the panel's (or none)")
        self.grade.setValue(max_grade)
        self.k_factor = _spin(1.0, 5.0, 2, " × K min", step=0.1)
        self.k_factor.setValue(1.0)
        self.k_factor.setToolTip("Longer curves than the minimum: 1.5 gives a more comfortable profile.")
        self.dips = QCheckBox("Pass over narrow dips (culvert or bridge)")
        self.dips.setChecked(True)
        self.dip_width = _spin(10.0, 5000.0, 0, f" {unit} widest", step=50.0)
        self.dip_width.setValue(300.0)
        self.dip_depth = _spin(0.5, 100.0, 1, f" {unit} deepest-than", step=0.5)
        self.dip_depth.setValue(3.0)
        self.dip_clearance = _spin(0.0, 50.0, 2, f" {unit} clearance", step=0.5)
        dips = QHBoxLayout()
        for w in (self.dip_width, self.dip_depth, self.dip_clearance):
            dips.addWidget(w)
        self.controls = QTableWidget(0, 5)
        self.controls.setHorizontalHeaderLabels(["From", "To", "Level", "Min / fix", "Note"])
        self.controls.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.controls.setToolTip("Levels the design must reach: a bridge deck or soffit plus clearance, a junction, a "
                                 "flood level. 'min' keeps the design at or above the level; 'fix' holds it there.")
        add = QPushButton("Add control level")
        add.clicked.connect(self._add_control)
        form.addRow("Fit tolerance", self.tolerance)
        form.addRow("Least PVI spacing", self.spacing)
        form.addRow("Height over ground", self.above)
        form.addRow("Max grade", self.grade)
        form.addRow("Curves", self.k_factor)
        form.addRow(self.dips)
        form.addRow("Dips", dips)
        form.addRow(self.controls)
        form.addRow(add)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.resize(640, 560)

    def _add_control(self):
        row = self.controls.rowCount()
        self.controls.insertRow(row)
        for column, text in enumerate(("", "", "", "min", "")):
            self.controls.setItem(row, column, QTableWidgetItem(text))

    def options(self, speed):
        controls = []
        for row in range(self.controls.rowCount()):
            def cell(column):
                item = self.controls.item(row, column)
                return item.text().strip() if item else ""
            try:
                start = float(cell(0).replace(",", "."))
                level = float(cell(2).replace(",", "."))
            except ValueError:
                continue
            try:
                end = float(cell(1).replace(",", ".")) if cell(1) else start
            except ValueError:
                end = start
            controls.append({"start": min(start, end), "end": max(start, end), "level": level,
                             "mode": "fix" if cell(3).lower().startswith("f") else "min", "note": cell(4)})
        return OptimiseOptions(speed=speed or None, max_grade=self.grade.value() or None, tolerance=self.tolerance.value(),
                               spacing=self.spacing.value(), above_ground=self.above.value(), k_factor=self.k_factor.value(),
                               bridge_dips=self.dips.isChecked(), dip_width=self.dip_width.value(),
                               dip_depth=self.dip_depth.value(), dip_clearance=self.dip_clearance.value(),
                               controls=controls)


class ProfileDesignPanel(QWidget):
    changed = pyqtSignal()                 # the design changed (the dock redraws)
    editingToggled = pyqtSignal(bool)
    stationRequested = pyqtSignal(float)
    saved = pyqtSignal(str, str, str)      # path, alignment, profile name
    nextStep = pyqtSignal(str, str, str)   # path, alignment, profile name: go on to sections and corridor
    featureRequested = pyqtSignal(str, dict)   # alignment, a Section Editor feature answering an advisory

    def __init__(self, parent=None):
        super().__init__(parent)
        self.design = None
        self.document = None
        self.path = None
        self.alignment = None
        self.ground = None
        self.designs = []
        self.station_range = None
        self.selected = None
        self.target = None                 # the copy this design is saved into
        self.written = set()               # copies written in this session (may be overwritten without asking)
        self.sources = set()               # files opened that this session did not write: never written
        self.saved_revision = None
        self.saved_at = None
        self.notes = []                    # what the optimiser could not meet
        self._filling = False
        self._build()

    # ---------------------------------------------------------- layout
    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        start = QHBoxLayout()
        self.optimise_button = QPushButton("Optimised design…")
        self.optimise_button.setToolTip("A first design fitted to the ground: PVIs, grades within the limit, curves from "
                                        "the standard's K for the design speed, dips passed over, your control levels "
                                        "met. Edit it as you like afterwards.")
        self.new_button = QPushButton("From ground")
        self.new_button.setToolTip("Start a design on the existing ground: PVIs at both ends, and every 'PVIs every' "
                                   "(averaged over that length) when it is set.")
        self.spacing_spin = QDoubleSpinBox()
        self.spacing_spin.setRange(0.0, 100000.0)
        self.spacing_spin.setDecimals(0)
        self.spacing_spin.setSingleStep(50.0)
        self.spacing_spin.setValue(200.0)
        self.spacing_spin.setSpecialValueText("ends only")
        self.spacing_spin.setPrefix("PVIs every ")
        self.copy_combo = QComboBox()
        self.copy_combo.setToolTip("An existing design profile to start from.")
        self.copy_button = QPushButton("Copy")
        for widget in (self.optimise_button, QLabel(" or "), self.new_button, self.spacing_spin, QLabel(" or "),
                       self.copy_combo, self.copy_button):
            start.addWidget(widget)
        start.addStretch(1)
        self.help_button = QToolButton()
        self.help_button.setText("Help")
        self.help_button.setToolTip("Open the user guide at 'Designing a profile' (works offline)")
        self.help_button.clicked.connect(self._help)
        start.addWidget(self.help_button)
        layout.addLayout(start)

        edit = QHBoxLayout()
        self.name_edit = QLineEdit("Design FRL")
        self.name_edit.setToolTip("Name of the profile in the LandXML (a profile of the same name is replaced).")
        self.edit_button = QToolButton()
        self.edit_button.setText("Edit on chart")
        self.edit_button.setCheckable(True)
        self.edit_button.setToolTip("Drag a PVI (Shift: up and down only). Click a curve or a PVI to select it; "
                                    "right-click the design line to add a PVI or edit a curve there; double-click to "
                                    "add a PVI; Delete removes the selected PVI.")
        self.undo_button = QToolButton()
        self.undo_button.setText("Undo")
        self.redo_button = QToolButton()
        self.redo_button.setText("Redo")
        self.save_button = QPushButton("Save")
        self.save_button.setToolTip("Save the design into its LandXML copy (the first save asks where; the source file is "
                                    "never changed).")
        save_menu = QMenu(self.save_button)
        save_menu.addAction("Save", lambda: self.save())
        save_menu.addAction("Save as a new copy…", lambda: self.save(ask=True))
        self.save_more = QToolButton()
        self.save_more.setText("▾")
        self.save_more.setMenu(save_menu)
        self.save_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.state_label = QLabel("")
        self.state_label.setToolTip("Whether the design on the chart is saved to LandXML")
        self.next_button = QPushButton("Sections and corridor →")
        self.next_button.setToolTip("Save the design and open it in the Corridor Section Editor (assemblies, regions, "
                                    "features, build).")
        for widget in (QLabel("Name"), self.name_edit, self.edit_button, self.undo_button, self.redo_button,
                       self.save_button, self.save_more, self.state_label, self.next_button):
            edit.addWidget(widget)
        layout.addLayout(edit)

        check = QGridLayout()
        self.standard_combo = QComboBox()
        self.standard_combo.addItem("(no standard)", None)
        for identifier, name, _path in list_standards():
            self.standard_combo.addItem(name, identifier)
        self.speed_spin = QDoubleSpinBox()
        self.speed_spin.setRange(0.0, 200.0)
        self.speed_spin.setDecimals(0)
        self.speed_spin.setValue(80.0)
        self.speed_spin.setSpecialValueText("no speed")
        self.grade_spin = QDoubleSpinBox()
        self.grade_spin.setRange(0.0, 30.0)
        self.grade_spin.setDecimals(1)
        self.grade_spin.setValue(0.0)
        self.grade_spin.setSuffix(" %")
        self.grade_spin.setSpecialValueText("no limit")
        check.addWidget(QLabel("Standard"), 0, 0)
        check.addWidget(self.standard_combo, 0, 1)
        check.addWidget(QLabel("Design speed"), 0, 2)
        check.addWidget(self.speed_spin, 0, 3)
        check.addWidget(QLabel("Max grade"), 0, 4)
        check.addWidget(self.grade_spin, 0, 5)
        check.setColumnStretch(1, 1)
        layout.addLayout(check)

        # the selected PVI and its curve
        self.inspector = QGroupBox("Selected PVI")
        grid = QGridLayout(self.inspector)
        self.pvi_station = _spin(-1e9, 1e9, 2, step=1.0)
        self.pvi_level = _spin(-1e5, 1e5, 3, step=0.1)
        self.pvi_length = _spin(0.0, 1e6, 1, step=10.0)
        self.pvi_k = _spin(0.0, 1e6, 1, step=1.0)
        self.pvi_info = QLabel("")
        self.pvi_info.setWordWrap(True)
        self.min_k_button = QPushButton("Standard K")
        self.min_k_button.setToolTip("Set the curve to the standard's K for the design speed (at least its minimum length)")
        self.no_curve_button = QPushButton("Remove curve")
        self.delete_button = QPushButton("Delete PVI")
        for column, (label, widget) in enumerate((("Station", self.pvi_station), ("Level", self.pvi_level),
                                                  ("Curve length", self.pvi_length), ("K", self.pvi_k))):
            grid.addWidget(QLabel(label), 0, 2 * column)
            grid.addWidget(widget, 0, 2 * column + 1)
        buttons = QHBoxLayout()
        for widget in (self.min_k_button, self.no_curve_button, self.delete_button):
            buttons.addWidget(widget)
        buttons.addStretch(1)
        grid.addWidget(self.pvi_info, 1, 0, 1, 5)
        grid.addLayout(buttons, 1, 5, 1, 3)
        layout.addWidget(self.inspector)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setToolTip("Type a station, level, curve length or K to set it exactly.")
        split.addWidget(self.table)
        self.checks_list = QListWidget()
        self.checks_list.setWordWrap(True)
        self.checks_list.setToolTip("Checks against the standard and advisories (climbing and descending lanes, escape "
                                    "ramps, high fills, deep cuts). Click one to show it on the chart.")
        split.addWidget(self.checks_list)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        layout.addWidget(split, 1)
        self.status = QLabel("Choose an alignment with a ground profile, then start a design.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.optimise_button.clicked.connect(lambda: self.optimise())
        self.new_button.clicked.connect(lambda: self.new_from_ground())
        self.copy_button.clicked.connect(lambda: self.copy_design())
        self.edit_button.toggled.connect(self._toggle_editing)
        self.undo_button.clicked.connect(lambda: self._history(self.design.undo))
        self.redo_button.clicked.connect(lambda: self._history(self.design.redo))
        self.save_button.clicked.connect(lambda: self.save())
        self.next_button.clicked.connect(lambda: self.go_next())
        self.name_edit.editingFinished.connect(self._rename)
        self.standard_combo.currentIndexChanged.connect(lambda *_a: self.sync())
        for widget in (self.speed_spin, self.grade_spin):
            widget.valueChanged.connect(lambda *_a: self.sync())
        self.table.itemChanged.connect(self._cell_edited)
        self.table.itemSelectionChanged.connect(self._row_selected)
        self.checks_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.checks_list.customContextMenuRequested.connect(self._checks_menu)
        self.checks_list.itemClicked.connect(lambda item: self.stationRequested.emit(float(item.data(Qt.ItemDataRole.UserRole))))
        self.pvi_station.valueChanged.connect(lambda v: self._inspect("station", v))
        self.pvi_level.valueChanged.connect(lambda v: self._inspect("level", v))
        self.pvi_length.valueChanged.connect(lambda v: self._inspect("curve", v))
        self.pvi_k.valueChanged.connect(lambda v: self._inspect("k", v))
        self.min_k_button.clicked.connect(lambda: self.apply_menu(self.selected, "standard"))
        self.no_curve_button.clicked.connect(lambda: self.apply_menu(self.selected, "remove"))
        self.delete_button.clicked.connect(lambda: self.apply_menu(self.selected, "delete"))
        self._enable()

    def _help(self):
        from ..project_settings import open_guide

        open_guide("profile-design")

    # ---------------------------------------------------------- context
    def set_context(self, document, path, alignment, profiles, ground, station_range):
        """The alignment being viewed: its profiles, the chosen ground profile and its station range."""
        changed = alignment != self.alignment or path != self.path
        self.document, self.path, self.alignment, self.ground = document, path, alignment, ground
        if path and os.path.abspath(path) not in {os.path.abspath(p) for p in self.written}:
            self.sources.add(os.path.abspath(path))
        self.station_range = station_range
        self.designs = [p for p in profiles if p.kind == "design" and p.element is not None]
        self.copy_combo.clear()
        for profile in self.designs:
            self.copy_combo.addItem(profile.name)
        if changed:
            self.design = None
            self.selected = None
            self.notes = []
            self.target = path if path in self.written else None
            self.saved_revision = None
            self.edit_button.setChecked(False)
        self.sync()

    def keep_design(self, design, saved=True):
        """Carry ``design`` over to the context just set (the copy it was saved to, reopened)."""
        self.design = design
        if saved:
            self.saved_revision = design.revision
        self.name_edit.setText(design.name)
        self.edit_button.setChecked(True)
        self.sync()

    @property
    def editing(self):
        return self.design is not None and self.edit_button.isChecked()

    @property
    def dirty(self):
        return self.design is not None and self.design.revision != self.saved_revision

    # ---------------------------------------------------------- starting
    def _ground_points(self):
        if self.ground is None or self.station_range is None:
            self.status.setText("Choose an existing-ground profile first (Existing, above).")
            return None
        return [p for part in self.ground.parts for p in part]

    def new_from_ground(self):
        points = self._ground_points()
        if points is None:
            return
        start, end = self.station_range
        try:
            self.design = ProfileDesign.from_ground(points, start, end, self.spacing_spin.value(), self.name_edit.text() or "Design FRL")
        except ValueError as error:
            self.status.setText(str(error))
            return
        self.notes = []
        self._started()

    def optimise(self, options=None):
        """An optimised design (``options`` from the dialog when None). Returns the design or None."""
        points = self._ground_points()
        if points is None:
            return None
        criteria, note = self.criteria()
        if options is None:
            unit = "ft" if self.document is not None and "f" in (self.document.horizontal_unit or "m")[:1].lower() else "m"
            dialog = OptimiseDialog(self, self.grade_spin.value(), unit)
            if not dialog.exec():
                return None
            options = dialog.options(self.speed_spin.value())
            if not options.max_grade and self.grade_spin.value():
                options.max_grade = self.grade_spin.value()
        start, end = self.station_range
        try:
            self.design, self.notes = optimise_profile(points, start, end, criteria, options,
                                                       self.name_edit.text() or "Design FRL")
        except ValueError as error:
            self.status.setText(str(error))
            return None
        self._started()
        if note:
            self.status.setText(note)
        return self.design

    def default_options(self):
        """The optimiser's defaults with the panel's design speed and grade limit."""
        return OptimiseOptions(speed=self.speed_spin.value() or None, max_grade=self.grade_spin.value() or None)

    def copy_design(self):
        index = self.copy_combo.currentIndex()
        if index < 0 or index >= len(self.designs):
            return
        try:
            controls = read_profile_controls(self.designs[index].element)
            self.design = ProfileDesign.from_controls(controls, self.designs[index].name)
        except ValueError as error:
            self.status.setText(f"That profile cannot be edited: {error}")
            return
        self.name_edit.setText(self.design.name)
        self.notes = []
        self.saved_revision = self.design.revision if self.path in self.written else None
        self._started()

    def _started(self):
        self.selected = None
        self.edit_button.setChecked(True)
        self.sync()
        self.changed.emit()

    def _toggle_editing(self, on):
        self.editingToggled.emit(bool(on) and self.design is not None)
        self.changed.emit()

    # ---------------------------------------------------------- editing
    def _history(self, action):
        if self.design is not None and action():
            self.sync()
            self.changed.emit()

    def _rename(self):
        if self.design is not None and self.name_edit.text().strip() and self.design.name != self.name_edit.text().strip():
            self.design.name = self.name_edit.text().strip()
            self.design.revision += 1
            self._show_state()

    def _cell_edited(self, item):
        if self._filling or self.design is None:
            return
        row, column = item.row(), item.column()
        try:
            value = float(item.text().replace(",", "."))
            if column == 0:
                self.design.move(row, station=value)
            elif column == 1:
                self.design.move(row, level=value)
            elif column == 2:
                self.design.set_curve(row, value)
            elif column == 3:
                self.design.set_k(row, value)
        except ValueError as error:
            self.status.setText(str(error) if str(error) and not str(error).startswith("could not convert") else "Type a number.")
        self.sync()
        self.changed.emit()

    def _row_selected(self):
        rows = {index.row() for index in self.table.selectedIndexes()}
        if len(rows) == 1 and self.design is not None:
            row = rows.pop()
            self.selected = row
            self._fill_inspector()
            self.stationRequested.emit(self.design.pvis[row][0])

    def select_row(self, index):
        """A PVI was selected on the chart."""
        self.selected = index
        self.table.blockSignals(True)
        self.table.clearSelection()
        if index is not None and 0 <= index < self.table.rowCount():
            self.table.selectRow(index)
            self.table.scrollToItem(self.table.item(index, 0))
        self.table.blockSignals(False)
        self._fill_inspector()

    def dragged(self, index):
        """A PVI is being dragged on the chart: update its row and the inspector only (cheap)."""
        if self.design is None or not 0 <= index < len(self.design.pvis):
            return
        self.selected = index
        s, z, _l = self.design.pvis[index]
        self._filling = True
        for column, text in ((0, f"{s:.2f}"), (1, f"{z:.3f}")):
            item = self.table.item(index, column)
            if item is not None:
                item.setText(text)
        self._filling = False
        self._fill_inspector()
        self._show_state()

    def _fill_inspector(self):
        design, i = self.design, self.selected
        valid = design is not None and i is not None and 0 <= i < len(design.pvis)
        self.inspector.setEnabled(valid)
        if not valid:
            self.inspector.setTitle("Selected PVI (click a PVI or a curve on the chart)")
            self.pvi_info.setText("")
            return
        inner = 0 < i < len(design.pvis) - 1
        s, z, length = design.pvis[i]
        self.inspector.setTitle(f"Selected PVI {i + 1} of {len(design.pvis)}" + ("" if inner else " (an end)"))
        self._filling = True
        for spin, value in ((self.pvi_station, s), (self.pvi_level, z), (self.pvi_length, length)):
            spin.blockSignals(True)
            spin.setValue(value)
            spin.blockSignals(False)
        curve = next((c for c in design.curves() if c["index"] == i), None)
        self.pvi_k.blockSignals(True)
        self.pvi_k.setValue((curve["k"] or 0.0) if curve else 0.0)
        self.pvi_k.blockSignals(False)
        self._filling = False
        for widget in (self.pvi_station, self.pvi_length, self.pvi_k, self.min_k_button, self.no_curve_button,
                       self.delete_button):
            widget.setEnabled(inner)
        if not inner:
            self.pvi_info.setText(f"Grade {'out' if i == 0 else 'in'} {design.grade(0 if i == 0 else i - 1) * 100:+.3f} %")
            return
        criteria, _note = self.criteria()
        speed = self.speed_spin.value() or None
        need = design.required_k(i, criteria, speed)
        text = (f"{curve['kind'].capitalize()}, grades {design.grade(i - 1) * 100:+.3f} % → {design.grade(i) * 100:+.3f} % "
                f"(A {curve['change']:+.3f} %); room for a {design.room(i):.1f} curve")
        if need:
            text += f"; the standard wants K {need:.1f} ({need * abs(curve['change']):.1f} long) at {speed:g}"
        self.pvi_info.setText(text + ".")
        self.min_k_button.setEnabled(bool(need))

    def _inspect(self, field_, value):
        if self._filling or self.design is None or self.selected is None:
            return
        i = self.selected
        try:
            if field_ == "station":
                self.design.move(i, station=value)
            elif field_ == "level":
                self.design.move(i, level=value)
            elif field_ == "curve":
                self.design.set_curve(i, value)
            else:
                self.design.set_k(i, value)
        except ValueError as error:
            self.status.setText(str(error))
        self.sync()
        self.changed.emit()

    def show_menu(self, index, position):
        """The right-click menu of a PVI on the chart."""
        if self.design is None:
            return
        menu = QMenu(self)
        self._curve_actions(menu, index)
        chosen = menu.exec(position)
        if chosen is not None and chosen.data():
            self.apply_menu(index, chosen.data())

    def show_line_menu(self, station, level, position):
        """The right-click menu on the design line: add a PVI there, or edit the curve under the cursor."""
        if self.design is None:
            return
        menu = QMenu(self)
        add = menu.addAction(f"Add a PVI at {station:.1f}")
        add_curve = menu.addAction("Add a PVI with the standard curve here")
        curve = self.design.curve_at(station)
        if curve is not None:
            menu.addSection(f"Curve at PVI {curve + 1}")
            self._curve_actions(menu, curve)
        chosen = menu.exec(position)
        if chosen is None:
            return
        if chosen in (add, add_curve):
            self.add_pvi(station, level, chosen is add_curve)
        elif chosen.data():
            self.apply_menu(curve, chosen.data())

    def _curve_actions(self, menu, index):
        inner = 0 < index < len(self.design.pvis) - 1
        for text, data in (("Curve length…", "curve"), ("K value…", "k"), ("Standard K for the design speed", "standard"),
                           ("Remove curve", "remove"), (None, None), ("Delete PVI", "delete")):
            if text is None:
                menu.addSeparator()
                continue
            action = menu.addAction(text)
            action.setData(data)
            action.setEnabled(inner)

    def add_pvi(self, station, level=None, standard_curve=False):
        if self.design is None:
            return None
        try:
            index = self.design.add(round(station, 1), None if level is None else round(level, 3))
            if standard_curve:
                self._standard_curve(index)
        except ValueError as error:
            self.status.setText(str(error))
            return None
        self.selected = index
        self.sync()
        self.changed.emit()
        return index

    def _standard_curve(self, index):
        criteria, _note = self.criteria()
        speed = self.speed_spin.value() or None
        need = self.design.required_k(index, criteria, speed)
        if not need:
            raise ValueError("Choose a standard and a design speed for the standard curve.")
        change = abs((self.design.grade(index) - self.design.grade(index - 1)) * 100.0)
        shortest = criteria.min_vc_length(speed) if hasattr(criteria, "min_vc_length") else 0.0
        length = max(need * change, shortest or 0.0)
        room = self.design.room(index)
        if length > room:
            self.design.set_curve(index, room)
            raise ValueError(f"The standard curve ({length:.1f}) does not fit; set to the {room:.1f} that does: move "
                             f"the neighbouring PVIs apart.")
        self.design.set_curve(index, round(length + 0.0499, 1))

    def apply_menu(self, index, choice, value=None):
        if self.design is None or choice is None or index is None:
            return
        try:
            if choice == "delete":
                self.design.delete(index)
                self.selected = None
            elif choice == "remove":
                self.design.set_curve(index, 0.0)
            elif choice == "standard":
                self._standard_curve(index)
            elif choice in ("curve", "k"):
                if value is None:
                    current = self.design.pvis[index][2] if choice == "curve" else \
                        next((c["k"] or 0.0 for c in self.design.curves() if c["index"] == index), 0.0)
                    value, ok = QInputDialog.getDouble(self, "Vertical curve", "Curve length" if choice == "curve" else "K value",
                                                       current, 0.0, 100000.0, 2)
                    if not ok:
                        return
                (self.design.set_curve if choice == "curve" else self.design.set_k)(index, value)
        except ValueError as error:
            self.sync()
            self.changed.emit()
            self.status.setText(str(error))
            return
        self.sync()
        self.changed.emit()

    # ---------------------------------------------------------- showing
    def criteria(self):
        identifier = self.standard_combo.currentData()
        if not identifier:
            return None, ""
        try:
            criteria = load_criteria(identifier)
            if self.document is not None:
                criteria.set_linear_unit(self.document.horizontal_unit, self.document.vertical_unit)
            return criteria, ""
        except ValueError as error:
            return None, f"Standard not applied: {error}"

    def sync(self):
        """Refill the table, the inspector and the checks from the design."""
        self._enable()
        self._filling = True
        self.table.setRowCount(0)
        self.checks_list.clear()
        if self.design is None:
            self._filling = False
            self._fill_inspector()
            self._show_state()
            return
        curves = {c["index"]: c for c in self.design.curves()}
        pvis = self.design.pvis
        self.table.setRowCount(len(pvis))
        for row, (s, z, length) in enumerate(pvis):
            values = [f"{s:.2f}", f"{z:.3f}", f"{length:.1f}" if length else "",
                      f"{curves[row]['k']:.1f}" if row in curves and curves[row]["k"] else "",
                      f"{self.design.grade(row) * 100:+.3f}" if row < len(pvis) - 1 else ""]
            for column, text in enumerate(values):
                item = QTableWidgetItem(text)
                end = row in (0, len(pvis) - 1)
                editable = column == 1 or (column in (0, 2, 3) and not end)
                if not editable:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(row, column, item)
        if self.selected is not None and 0 <= self.selected < len(pvis):
            self.table.selectRow(self.selected)
        self._filling = False
        self._fill_inspector()
        criteria, note = self.criteria()
        speed = self.speed_spin.value() or None
        findings = self.design.checks(criteria, speed, self.grade_spin.value() or None)
        ground = self._ground_list()
        advice = profile_advisories(self.design, ground, criteria, speed)
        for found in sorted(findings + list(self.notes) + advice, key=lambda f: f[1]):
            severity, station, text = found[:3]
            feature = found[3] if len(found) > 3 else None
            label = {"advice": "Advice", "info": "Note"}.get(severity, "Check")
            item = QListWidgetItem(f"{station:.0f} · {label}: {text}" + (" ▸ right-click to add it" if feature else ""))
            item.setForeground(QColor(SEVERITY_COLOURS.get(severity, "#1d2430")))
            item.setData(Qt.ItemDataRole.UserRole, station)
            item.setData(Qt.ItemDataRole.UserRole + 1, feature)
            self.checks_list.addItem(item)
        self.status.setText(note or (f"{len(pvis)} PVIs, {len(findings)} check finding{'s' if len(findings) != 1 else ''}, "
                                     f"{len(advice)} advisor{'ies' if len(advice) != 1 else 'y'}"
                                     + (f" against {criteria.name} at {speed:g} {criteria.speed_unit}." if criteria and speed else ".")))
        self._show_state()

    FEATURE_NAMES = {"climbing_lane": "climbing lane", "descending_lane": "descending lane",
                     "escape_ramp": "truck escape ramp"}

    def _checks_menu(self, point):
        item = self.checks_list.itemAt(point)
        feature = item.data(Qt.ItemDataRole.UserRole + 1) if item is not None else None
        if not feature:
            return
        menu = QMenu(self)
        name = self.FEATURE_NAMES.get(feature["type"], feature["type"])
        add = menu.addAction(f"Add a {name} at {feature['at']:.0f} in the Section Editor")
        if menu.exec(self.checks_list.viewport().mapToGlobal(point)) is add:
            self.request_feature(feature)

    def request_feature(self, feature):
        """Hand an advisory's feature to the Section Editor (it is added to the open corridor on this alignment)."""
        if feature and self.alignment:
            self.featureRequested.emit(self.alignment, dict(feature))

    def _ground_list(self):
        if self.ground is None:
            return None
        return [p for part in self.ground.parts for p in part]

    def _show_state(self):
        if self.design is None:
            self.state_label.setText("")
            return
        if self.dirty:
            self.state_label.setText("<span style='color:#b26a00'>● Not saved</span>")
            self.state_label.setToolTip("The design on the chart has changes that are not in a LandXML yet.")
        else:
            when = time.strftime("%H:%M", time.localtime(self.saved_at)) if self.saved_at else ""
            self.state_label.setText(f"<span style='color:#2e7d32'>✓ Saved {when}</span>")
            self.state_label.setToolTip(f"Saved in {self.target or self.path}")
        self.undo_button.setEnabled(self.design.can_undo)
        self.redo_button.setEnabled(self.design.can_redo)

    def _enable(self):
        has = self.design is not None
        for widget in (self.edit_button, self.save_button, self.save_more, self.name_edit, self.next_button):
            widget.setEnabled(has)
        self.undo_button.setEnabled(has and self.design.can_undo)
        self.redo_button.setEnabled(has and self.design.can_redo)
        self.new_button.setEnabled(self.ground is not None)
        self.optimise_button.setEnabled(self.ground is not None)
        self.copy_button.setEnabled(bool(self.designs))

    # ---------------------------------------------------------- saving
    def save(self, path=None, ask=False):
        """Write the design into its LandXML copy; returns the path written, or None.

        Without ``path``: the copy saved to before (or the open file when this session wrote it), else a dialog.
        The source LandXML is never overwritten."""
        if not isinstance(path, str):            # a button's clicked(bool) must not become a path
            path = None
        if self.design is None or not self.path:
            return None
        self._rename()
        if path is None and not ask:
            path = self.target or (self.path if self.path in self.written else None)
        if path is None:
            base, _ext = os.path.splitext(self.path)
            suggestion = base if base.endswith("_design") else f"{base}_design"
            path, _filter = QFileDialog.getSaveFileName(self, "Save the design to a copy of the LandXML",
                                                        f"{suggestion}.xml", "LandXML (*.xml)")
            if not path:
                return None
        if os.path.abspath(path) in self.sources:
            self.status.setText("Choose a new file name: the source LandXML is never changed.")
            return None
        try:
            with open(self.path, encoding="utf-8-sig") as stream:
                text = stream.read()
            text = splice_profile(text, self.alignment, self.design.profile())
            with open(path, "w", encoding="utf-8") as stream:
                stream.write(text)
        except (OSError, ValueError, UnicodeDecodeError) as error:
            self.status.setText(f"Not saved: {error}")
            return None
        self.written.add(path)
        self.target = path
        self.saved_revision = self.design.revision
        self.saved_at = time.time()
        self.status.setText(f"Saved '{self.design.name}' on '{self.alignment}' to {path}.")
        self._show_state()
        self.saved.emit(path, self.alignment, self.design.name)
        return path

    def go_next(self):
        """Save when needed, then hand the design on to the Corridor Section Editor."""
        if self.design is None:
            return None
        path = self.target if not self.dirty and self.target else self.save()
        if path:
            self.nextStep.emit(path, self.alignment, self.design.name)
        return path
