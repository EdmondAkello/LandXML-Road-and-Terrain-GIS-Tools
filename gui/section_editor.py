"""Corridor Section Editor dock: design the cross-section on the real ground, by station, and build the corridor.

The editor works on an existing LandXML alignment and design profile. It never edits the source file: Build writes a
new LandXML (alignment copied unchanged, CrossSects, top and datum TINs, Civil 3D feature lines), an HTML report and,
optionally, a bill of quantities in Excel. Standards give defaults and advisory checks only; every value is editable.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import time

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsFeature,
    QgsGeometry,
    QgsLineString,
    QgsPoint,
    QgsPointXY,
    QgsProject,
    QgsRasterLayer,
    QgsSettings,
    QgsVectorLayer,
)
from qgis.gui import QgsDockWidget, QgsMapToolEmitPoint, QgsProjectionSelectionWidget, QgsVertexMarker
from .dock_utils import setup_dock
from qgis.PyQt.QtCore import QCoreApplication, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QProgressDialog,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..landxml import assembly as asm
from ..landxml import corridor_build as cb
from ..landxml import corridor_quantities as cq
from ..landxml import corridor_features as cf
from ..landxml.section_standards import list_section_standards, load_section_standard, save_user_standard
from .section_editor_chart import SectionEditorChart, TimelineStrip

SETTINGS = "landxml_road_terrain/section_editor"
AXIS_CHOICES = ["Choose the axis order of the file…", "Northing first (N E Z, as Civil 3D writes)", "Easting first (E N Z)"]
UNDO_LIMIT = 200


def parse_bands(text):
    """'1:4 to 1; 1:3 to 2; 1:1.5' -> [[1, 4], [2, 3], [None, 1.5]] (heights in file units, ratios H per 1 V)."""
    out = []
    for part in (text or "").replace(",", ";").split(";"):
        part = part.strip()
        if not part:
            continue
        ratio, _sep, height = part.partition("to")
        ratio = ratio.strip()
        value = float(ratio.split(":")[1]) if ":" in ratio else float(ratio)
        out.append([float(height) if height.strip() else None, value])
    return out


def bands_text(bands):
    return "; ".join(f"1:{r:g}" + (f" to {h:g}" if h is not None else "") for h, r in bands or [])


class SectionEditorDock(QgsDockWidget):
    built = pyqtSignal(str, str)                 # output LandXML path, alignment name
    design_profile = pyqtSignal(str, str)        # LandXML path, alignment: edit its profile in the Profile Viewer
    next_step = pyqtSignal(str, str)             # built corridor path, alignment: go on to reports and 3D

    def __init__(self, iface=None, parent=None):
        super().__init__("Corridor Section Editor", parent)
        self.setObjectName("LandXMLCorridorSectionEditor")
        self.iface = iface
        self.canvas = iface.mapCanvas() if iface is not None else None
        self.project = None
        self.context = None
        self.project_path = None
        self.station = 0.0
        self.side = "right"
        self.assembly_name = None
        self.selected = None
        self.undo_stack, self.redo_stack = [], []
        self.section = None
        self.marker = None
        self.tool = None
        self.preview_layer = None
        self._loading = False
        self._props_sig = None              # what the property form shows: (side, id, element JSON)
        self._feature_sig = None
        self._edit_dialog = None
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(1500)
        self._autosave_timer.timeout.connect(self._autosave)
        self._queue = []                    # edits applied after the event that made them (see _later)
        self._queue_timer = QTimer(self)    # owned by the dock: nothing runs after it is deleted
        self._queue_timer.setSingleShot(True)
        self._queue_timer.setInterval(0)
        self._queue_timer.timeout.connect(self._run_queue)
        self._alive = {"alive": True}       # False after cleanup (widgets of a closing dock may still emit)
        self._build()

    # ================================================================== layout
    def _build(self):
        body = QWidget()
        outer = QVBoxLayout(body)
        outer.setContentsMargins(4, 4, 4, 4)
        self.file_edit = QLineEdit()
        self.file_edit.setPlaceholderText("LandXML with the alignment and its design profile")
        browse = QToolButton()
        browse.setText("…")
        browse.clicked.connect(self.browse)
        self.alignment_combo = QComboBox()
        self.alignment_combo.currentIndexChanged.connect(self._alignment_changed)
        self.profile_combo = QComboBox()
        self.axis_combo = QComboBox()
        self.axis_combo.addItems(AXIS_CHOICES)
        self.vunit_combo = QComboBox()
        for text, unit in (("Elevations: as the file declares", ""), ("Elevations in metres", "meter"),
                           ("Elevations in feet", "foot"), ("Elevations in US survey feet", "USSurveyFoot")):
            self.vunit_combo.addItem(text, unit)
        self.vunit_combo.setToolTip("Civil 3D metric exports usually omit the elevation unit. State it here and the "
                                    "built corridor declares it, so the report, section, review and 3D tools take the "
                                    "file without asking (never inferred)")
        index = self.vunit_combo.findData(QgsSettings().value(f"{SETTINGS}/vertical_unit", ""))
        self.vunit_combo.setCurrentIndex(max(index, 0))
        self.ground_combo = QComboBox()
        self.ground_combo.setToolTip("Existing ground: a TIN surface in this file, a DEM or raster layer already in the "
                                     "project (any CRS: it is transformed into the design CRS), a surface in another "
                                     "LandXML, a DEM file, or none")
        self.ground_combo.setMinimumContentsLength(18)
        self.crs_widget = QgsProjectionSelectionWidget()
        try:
            self.crs_widget.setOptionVisible(QgsProjectionSelectionWidget.CrsOption.CrsNotSet, True)
            self.crs_widget.setNotSetText("Not set (choose)")
        except AttributeError:
            pass
        self.crs_widget.setToolTip("The CRS of the file's coordinates (the design CRS): from the file when it "
                                   "declares one that fits, otherwise chosen by you, never guessed. Used to place the "
                                   "section on the map and to transform a DEM in another CRS.")
        self.file_edit.editingFinished.connect(self._file_typed)
        load = QPushButton("Load")
        load.clicked.connect(self.load_context)
        rows = [QHBoxLayout() for _ in range(3)]
        for w, stretch in ((QLabel("LandXML"), 0), (self.file_edit, 4), (browse, 0), (QLabel("Alignment"), 0),
                           (self.alignment_combo, 2), (QLabel("Profile"), 0), (self.profile_combo, 2)):
            rows[0].addWidget(w, stretch)
        for w, stretch in ((self.axis_combo, 2), (self.vunit_combo, 2), (QLabel("Design CRS"), 0), (self.crs_widget, 3),
                           (QLabel("Ground"), 0), (self.ground_combo, 3), (load, 0)):
            rows[1].addWidget(w, stretch)
        for combo in (self.alignment_combo, self.profile_combo, self.ground_combo, self.axis_combo, self.vunit_combo):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(10)
        self.standard_combo = QComboBox()
        for sid, name, _path in list_section_standards():
            self.standard_combo.addItem(name, sid)
        remembered = QgsSettings().value(f"{SETTINGS}/standard", "kenya_rdm13_2025_sections")
        index = self.standard_combo.findData(remembered)
        if index >= 0:
            self.standard_combo.setCurrentIndex(index)
        self.standard_combo.currentIndexChanged.connect(self._standard_changed)
        self.speed_spin = QDoubleSpinBox()
        self.speed_spin.setRange(5, 200)
        self.speed_spin.setValue(80)
        self.speed_spin.setSuffix(" design speed")
        self.speed_spin.valueChanged.connect(lambda v: self._set_project("design_speed", float(v)) if self._live() else None)
        self.template_combo = QComboBox()
        QTimer.singleShot(0, self._standard_changed)           # the templates of the remembered standard
        add_tpl = QPushButton("New assembly from template")
        add_tpl.clicked.connect(self.add_template_assembly)
        buttons = QHBoxLayout()
        self.target_combo = QComboBox()
        self.target_combo.addItem("For Civil 3D", "civil3d")
        self.target_combo.addItem("For OpenRoads", "openroads")
        self.target_combo.setToolTip("How Build and Export write the feature lines: Civil 3D feature lines, or OpenRoads "
                                     "surface breaklines and plain PlanFeatures")
        self.export_button = QToolButton()
        self.export_button.setText("Export stage…")
        self.export_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        from qgis.PyQt.QtWidgets import QMenu
        menu = QMenu(self.export_button)
        for key, label in cb.STAGE_LABELS.items():
            menu.addAction(label, lambda key=key: self.export_stage(key))
        self.export_button.setMenu(menu)
        buttons.addWidget(self.target_combo)
        buttons.addWidget(self.export_button)
        for text, slot, tip in (("Open…", self.open_project, "Open a section project (JSON)"),
                                ("Save…", self.save_project, "Save the section project (JSON)"),
                                ("Undo", self.undo, "Undo (every edit and drag is one step)"),
                                ("Redo", self.redo, "Redo"),
                                ("Edit profile…", self._edit_profile,
                                 "Open this alignment on the Profile Viewer's Design tab; a profile saved there "
                                 "comes back here"),
                                ("Preview on map", self.preview_on_map, "Show the edges as a temporary map layer"),
                                ("Build…", self.build, "Write the corridor LandXML, report and bill of quantities"),
                                ("Reports and 3D →", self._go_next,
                                 "Go on with the built corridor: design report, review, section sheets, setting-out, "
                                 "3D scene (builds first when needed)"),
                                ("Guide", self._guide, "Open the user guide at the Section Editor")):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            buttons.addWidget(b)
        for w, stretch in ((QLabel("Standard"), 0), (self.standard_combo, 3), (self.speed_spin, 1),
                           (self.template_combo, 2), (add_tpl, 0)):
            rows[2].addWidget(w, stretch)
        for row in rows:
            outer.addLayout(row)
        outer.addLayout(buttons)

        split = QSplitter(Qt.Orientation.Horizontal)
        # ---- palette
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addWidget(QLabel("Elements (double-click to add after the selected one)"))
        self.palette = QListWidget()
        for kind in ("lane", "shoulder", "kerb", "sidewalk", "cycle_track", "verge", "side_drain", "barrier", "custom",
                     "daylight"):
            item = QListWidgetItem(asm.LABELS[kind])
            item.setData(Qt.ItemDataRole.UserRole, kind)
            self.palette.addItem(item)
        self.palette.itemDoubleClicked.connect(lambda item: self.add_element(item.data(Qt.ItemDataRole.UserRole)))
        lv.addWidget(self.palette)
        median_btn = QPushButton("Add / remove median")
        median_btn.clicked.connect(self.toggle_median)
        lv.addWidget(median_btn)
        mirror = QPushButton("Mirror right to left")
        mirror.clicked.connect(lambda: self.mirror(True))
        unmirror = QPushButton("Edit left separately")
        unmirror.clicked.connect(lambda: self.mirror(False))
        lv.addWidget(mirror)
        lv.addWidget(unmirror)
        save_std = QPushButton("Save as standard…")
        save_std.setToolTip("Save the current standard with this project's assemblies as templates and its build-ups")
        save_std.clicked.connect(self.save_as_standard)
        lv.addWidget(save_std)
        split.addWidget(left)
        # ---- centre: chart, station, timeline
        centre = QWidget()
        cv = QVBoxLayout(centre)
        cv.setContentsMargins(0, 0, 0, 0)
        self.chart = SectionEditorChart()
        self.chart.elementClicked.connect(self._element_clicked)
        self.chart.pointClicked.connect(self._point_clicked)
        self.chart.widthDragged.connect(lambda side, eid, w: self._drag_value(side, eid, "width", w))
        self.chart.fallDragged.connect(self._fall_dragged)
        self.chart.dragFinished.connect(self._drag_finished)
        self.chart.elementMenuRequested.connect(self.element_menu)
        self.chart.elementEditRequested.connect(self.edit_element_dialog)
        cv.addWidget(self.chart, 1)
        row = QHBoxLayout()
        prev = QToolButton()
        prev.setText("◀")
        prev.clicked.connect(lambda: self.step(-1))
        nxt = QToolButton()
        nxt.setText("▶")
        nxt.clicked.connect(lambda: self.step(1))
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 1000)
        self.slider.valueChanged.connect(self._slider_moved)
        self.station_spin = QDoubleSpinBox()
        self.station_spin.setDecimals(3)
        self.station_spin.setRange(-1e9, 1e9)
        self.station_spin.editingFinished.connect(lambda: self.set_station(self.station_spin.value()))
        self.exag_spin = QDoubleSpinBox()
        self.exag_spin.setRange(0.5, 50)
        self.exag_spin.setValue(2.0)
        self.exag_spin.setPrefix("V:H ")
        self.exag_spin.valueChanged.connect(self._exaggeration)
        fit = QToolButton()
        fit.setText("Fit")
        fit.clicked.connect(self.chart.fit)
        self.pick_button = QToolButton()
        self.pick_button.setText("Pick on map")
        self.pick_button.setCheckable(True)
        self.pick_button.toggled.connect(self.set_picking)
        for w in (prev, self.slider, nxt, self.station_spin, self.exag_spin, fit, self.pick_button):
            row.addWidget(w)
        cv.addLayout(row)
        self.timeline = TimelineStrip()
        self.timeline.stationPicked.connect(self.set_station)
        cv.addWidget(self.timeline)
        split.addWidget(centre)
        # ---- right: tabs
        self.tabs = QTabWidget()
        self.tabs.addTab(self._element_tab(), "Element")
        self.tabs.addTab(self._regions_tab(), "Regions")
        self.tabs.addTab(self._buildups_tab(), "Build-ups")
        self.tabs.addTab(self._features_tab(), "Features")
        self.tabs.addTab(self._settings_tab(), "Settings")
        self.checks_list = QListWidget()
        self.tabs.addTab(self.checks_list, "Checks")
        self.why_text = QPlainTextEdit()
        self.why_text.setReadOnly(True)
        self.why_text.setPlaceholderText("Click a point on the section to see why it is there.")
        self.tabs.addTab(self.why_text, "Why this point")
        self.qty_table = QTableWidget(0, 3)
        self.qty_table.setHorizontalHeaderLabels(["Quantity at this station", "Value", "Unit"])
        self.qty_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tabs.addTab(self.qty_table, "Per metre")
        split.addWidget(self.tabs)
        left.setMaximumWidth(200)
        self.tabs.setMinimumWidth(300)
        self.tabs.setMaximumWidth(460)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setStretchFactor(2, 0)
        split.setSizes([170, 900, 380])
        outer.addWidget(split, 1)
        self.restore_bar = QWidget()
        bar = QHBoxLayout(self.restore_bar)
        bar.setContentsMargins(6, 2, 6, 2)
        self.restore_label = QLabel("")
        self.restore_label.setWordWrap(True)
        restore = QPushButton("Restore")
        restore.clicked.connect(self.restore_autosave)
        discard = QPushButton("Start from the template")
        discard.clicked.connect(self.discard_autosave)
        bar.addWidget(self.restore_label, 1)
        bar.addWidget(restore)
        bar.addWidget(discard)
        self.restore_bar.setStyleSheet("background:#fff4d6; color:#3a2b00;")
        self.restore_bar.hide()
        outer.addWidget(self.restore_bar)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        outer.addWidget(self.status)
        setup_dock(self, body, "section_editor")

    def _element_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        row = QHBoxLayout()
        self.assembly_combo = QComboBox()
        self.assembly_combo.currentIndexChanged.connect(self._assembly_changed)
        rename = QToolButton()
        rename.setText("Rename")
        rename.clicked.connect(self.rename_assembly)
        dup = QToolButton()
        dup.setText("Copy")
        dup.clicked.connect(self.copy_assembly)
        row.addWidget(QLabel("Assembly"))
        row.addWidget(self.assembly_combo, 1)
        row.addWidget(rename)
        row.addWidget(dup)
        v.addLayout(row)
        row = QHBoxLayout()
        self.side_combo = QComboBox()
        self.side_combo.addItems(["Right", "Left", "Median"])
        self.side_combo.currentIndexChanged.connect(self._side_changed)
        row.addWidget(QLabel("Side"))
        row.addWidget(self.side_combo)
        for text, slot in (("▲", lambda: self.move_element(-1)), ("▼", lambda: self.move_element(1)),
                           ("Remove", self.remove_element)):
            b = QToolButton()
            b.setText(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        v.addLayout(row)
        self.element_list = QListWidget()
        self.element_list.currentRowChanged.connect(self._element_row)
        self.element_list.setMaximumHeight(170)
        v.addWidget(self.element_list)
        self.props_area = QScrollArea()
        self.props_area.setWidgetResizable(True)
        self.props_holder = QWidget()
        self.props_form = QFormLayout(self.props_holder)
        self.props_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.props_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.props_area.setWidget(self.props_holder)
        v.addWidget(self.props_area, 1)
        return w

    def _regions_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(QLabel("Assemblies by station range; a transition blends from the previous region's assembly "
                           "over its length (elements matched by id; new ones grow from zero width)."))
        self.region_table = QTableWidget(0, 4)
        self.region_table.setHorizontalHeaderLabels(["From", "To", "Assembly", "Transition"])
        self.region_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.region_table.itemChanged.connect(lambda item: self._later(self._regions_edited, None))
        v.addWidget(self.region_table)
        row = QHBoxLayout()
        add = QPushButton("Split at this station")
        add.clicked.connect(self.split_region)
        rem = QPushButton("Remove region")
        rem.clicked.connect(self.remove_region)
        row.addWidget(add)
        row.addWidget(rem)
        v.addLayout(row)
        return w

    def _buildups_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(QLabel("Named pavement build-ups: courses from the top down (thickness in file units; unit m2 or "
                           "m3 for the bill). Elements refer to a build-up by name."))
        self.buildup_table = QTableWidget(0, 5)
        self.buildup_table.setHorizontalHeaderLabels(["Build-up", "Course", "Material", "Thickness", "Unit"])
        self.buildup_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.buildup_table.itemChanged.connect(lambda item: self._later(self._buildups_edited, None))
        v.addWidget(self.buildup_table)
        row = QHBoxLayout()
        add = QPushButton("Add course")
        add.clicked.connect(self.add_course)
        rem = QPushButton("Remove course")
        rem.clicked.connect(self.remove_course)
        row.addWidget(add)
        row.addWidget(rem)
        v.addLayout(row)
        return w

    def _features_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(QLabel("Bays, lanes, ramps and junction pieces placed by chainage; they build themselves into the "
                           "sections (tapers, kerbs, narrowed lanes, drains stopped at mouths)."))
        row = QHBoxLayout()
        self.feature_type = QComboBox()
        self.feature_types = cf.load_feature_types()
        for key, spec in self.feature_types["types"].items():
            self.feature_type.addItem(spec["label"], key)
        add = QPushButton("Add at this station")
        add.clicked.connect(self.add_feature)
        row.addWidget(self.feature_type, 1)
        row.addWidget(add)
        v.addLayout(row)
        row = QHBoxLayout()
        self.keep_combo = QComboBox()
        self.keep_combo.addItem("Traffic keeps left", "left")
        self.keep_combo.addItem("Traffic keeps right", "right")
        self.keep_combo.currentIndexChanged.connect(
            lambda i: self._set_path(("traffic_keeps",), self.keep_combo.currentData()) if self._live(i) else None)
        rem = QPushButton("Remove feature")
        rem.clicked.connect(self.remove_feature)
        row.addWidget(self.keep_combo)
        row.addWidget(rem)
        v.addLayout(row)
        self.feature_list = QListWidget()
        self.feature_list.setMaximumHeight(140)
        self.feature_list.currentRowChanged.connect(self._feature_row)
        v.addWidget(self.feature_list)
        self.feature_remark = QLabel("")
        self.feature_remark.setWordWrap(True)
        v.addWidget(self.feature_remark)
        holder = QWidget()
        self.feature_form = QFormLayout(holder)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(holder)
        v.addWidget(area, 1)
        return w

    def add_feature(self):
        if self.project is None:
            return
        kind = self.feature_type.currentData()
        at = round(self.station, 1)

        def change(p):
            p.setdefault("features", []).append(cf.new_feature(kind, at, types=self.feature_types))
            cf.assign_ids(p["features"])
        self._apply(change)
        self.feature_list.setCurrentRow(self.feature_list.count() - 1)

    def remove_feature(self):
        row = self.feature_list.currentRow()
        if row >= 0:
            self._apply(lambda p: p["features"].pop(row))

    def _fill_features(self):
        row = self.feature_list.currentRow()
        self.feature_list.blockSignals(True)
        self.feature_list.clear()
        for f in (self.project or {}).get("features", []):
            spec = self.feature_types["types"].get(f["type"], {})
            self.feature_list.addItem(f"{spec.get('label', f['type'])} at {float(f['at']):.1f} ({f.get('side', '')})")
        self.feature_list.blockSignals(False)
        if 0 <= row < self.feature_list.count():
            self.feature_list.setCurrentRow(row)
        index = self.keep_combo.findData((self.project or {}).get("traffic_keeps", "left"))
        self.keep_combo.blockSignals(True)
        self.keep_combo.setCurrentIndex(max(index, 0))
        self.keep_combo.blockSignals(False)

    def _feature_row(self, row):
        features = (self.project or {}).get("features", [])
        sig = (row, json.dumps(features[row], sort_keys=True, default=str)) if 0 <= row < len(features) else None
        if sig is not None and sig == self._feature_sig:
            return                                  # the form already shows this feature (an edit made there)
        self._feature_sig = sig
        while self.feature_form.rowCount():
            self.feature_form.removeRow(0)
        if not 0 <= row < len(features):
            self.feature_remark.setText("")
            return
        f = features[row]
        spec = self.feature_types["types"].get(f["type"], {})
        self.feature_remark.setText(f"<b>{spec.get('label', '')}</b> ({spec.get('ref', '')}): {spec.get('remark', '')}")
        for key, value in f.items():
            if key in ("type", "id"):
                continue
            if key == "side":
                widget = QComboBox()
                options = ["left", "right", "uphill", "downhill"] if spec.get("insert") != "centre" else ["both"]
                widget.addItems(options)
                widget.setCurrentText(str(value))
                widget.currentTextChanged.connect(lambda v, r=row, k=key: self._later(self._set_feature, r, k, v) if v else None)
            elif isinstance(value, bool):
                widget = QCheckBox()
                widget.setChecked(value)
                widget.toggled.connect(lambda v, r=row, k=key: self._later(self._set_feature, r, k, bool(v)))
            elif isinstance(value, (int, float)):
                widget = QDoubleSpinBox()
                widget.setRange(-1e7, 1e7)
                widget.setDecimals(2)
                widget.setValue(float(value))
                widget.setKeyboardTracking(False)
                widget.editingFinished.connect(lambda w=widget, r=row, k=key: self._later(self._set_feature, r, k, float(w.value())))
            elif key == "material":
                widget = QComboBox()
                widget.addItems([m for m in self.feature_types.get("materials", {}) if m != "ref"])
                widget.setCurrentText(str(value))
                widget.currentTextChanged.connect(lambda v, r=row, k=key: self._later(self._set_feature, r, k, v) if v else None)
            else:
                widget = QLineEdit(str(value))
                widget.editingFinished.connect(lambda w=widget, r=row, k=key: self._later(self._set_feature, r, k, w.text()))
            self.feature_form.addRow(key.replace("_", " "), widget)

    def _set_feature(self, row, key, value):
        features = (self.project or {}).get("features", [])
        if 0 <= row < len(features) and features[row].get(key) != value:
            def change(p):
                p["features"][row][key] = value
                self._feature_sig = (row, json.dumps(p["features"][row], sort_keys=True, default=str))
            self._apply(change)
            if key == "at":
                self.set_station(float(value))

    def _settings_tab(self):
        w = QWidget()
        f = QFormLayout(w)
        self.set_widgets = {}

        def combo(key, items, path):
            c = QComboBox()
            for value, label in items:
                c.addItem(label, value)
            c.currentIndexChanged.connect(lambda i, c=c, path=path: self._set_path(path, c.currentData())
                                          if self._live(i) else None)
            self.set_widgets[path] = c
            f.addRow(key, c)

        def spin(key, path, low, high, decimals=3, suffix=""):
            s = QDoubleSpinBox()
            s.setRange(low, high)
            s.setDecimals(decimals)
            s.setSuffix(suffix)
            s.editingFinished.connect(lambda s=s, path=path: self._set_path(path, float(s.value())))
            self.set_widgets[path] = s
            f.addRow(key, s)

        combo("Superelevation", [("landxml", "From the LandXML"), ("standard", "Computed from the standard"),
                                 ("none", "None (normal crossfall)")], ("superelevation", "source"))
        spin("emax", ("superelevation", "emax"), 0, 20, 1, " %")
        spin("Normal crown", ("superelevation", "normal_crown"), 0, 10, 2, " %")
        combo("Rotation axis", [("centreline", "Centreline"), ("inside_edge", "Inside edge"),
                                ("outside_edge", "Outside edge")], ("superelevation", "rotation"))
        spin("Runoff on the tangent (no spiral)", ("superelevation", "runoff_on_tangent"), 0, 1, 2)
        combo("Shoulders on superelevation", [("own", "Keep their own crossfall"), ("follow_low", "Low side follows the lane"),
                                              ("breakover", "Breakover limit on the high side"), ("follow", "Follow the lane")],
              ("superelevation", "shoulder_rule"))
        spin("Breakover limit", ("superelevation", "breakover_max"), 0, 20, 1, " %")
        combo("Curve widening", [("standard", "From the standard"), ("none", "None")], ("widening", "source"))
        combo("Widening on", [("inside", "Inside of the curve"), ("both", "Both sides (half each)")], ("widening", "placement"))
        spin("Section interval", ("stations", "interval"), 0.5, 1000, 2)
        spin("Ground sampling step", ("ground_step",), 0.05, 20, 2)
        spin("Topsoil strip depth", ("earthworks", "topsoil"), 0, 5, 3)
        spin("Unsuitable material depth", ("earthworks", "unsuitable"), 0, 10, 3)
        combo("Unsuitable under", [("fill", "Fill only"), ("footprint", "The whole footprint")], ("earthworks", "unsuitable_under"))
        c = QCheckBox("Courses run out to the side slope")
        c.toggled.connect(lambda v: self._set_path(("course_daylight",), bool(v)))
        self.set_widgets[("course_daylight",)] = c
        f.addRow(c)
        return w

    # ================================================================== file / context
    def browse(self):
        start = QgsSettings().value(f"{SETTINGS}/folder", "")
        path, _ = QFileDialog.getOpenFileName(self, "LandXML", start, "LandXML (*.xml *.landxml)")
        if path:
            QgsSettings().setValue(f"{SETTINGS}/folder", os.path.dirname(path))
            self.set_file(path)

    def set_file(self, path):
        from ..core import list_surfaces
        from ..landxml.geometry import read_alignments

        self.file_edit.setText(path)
        self._loading = True
        try:
            records, _unsupported = read_alignments(path, segment_length=5.0)
            self.alignment_combo.clear()
            for r in records:
                self.alignment_combo.addItem(r["name"])
            self._fill_ground(path, list_surfaces(path))
            self._crs_from_file(path, records)
            self._recall_file(path)
        except (OSError, ValueError) as error:
            self._message(f"Cannot read the file: {error}", Qgis.MessageLevel.Warning)
        finally:
            self._loading = False
        self._alignment_changed()
        remembered = self._remembered(path)
        if remembered.get("alignment") and self.alignment_combo.findText(remembered["alignment"]) >= 0:
            self.alignment_combo.setCurrentText(remembered["alignment"])
            if remembered.get("profile") and self.profile_combo.findText(remembered["profile"]) >= 0:
                self.profile_combo.setCurrentText(remembered["profile"])

    # ---- what the user chose for each file (axis order, CRS, ground), so a file reopens ready to load
    @staticmethod
    def _file_key(path):
        return hashlib.md5(os.path.normcase(os.path.abspath(path)).encode("utf-8"), usedforsecurity=False).hexdigest()

    def _remembered(self, path):
        try:
            return json.loads(QgsSettings().value(f"{SETTINGS}/files/{self._file_key(path)}", "{}") or "{}")
        except (TypeError, ValueError):
            return {}

    def _remember_file(self, path, ground):
        crs = self._file_crs()
        record = {"axis": self.axis_combo.currentIndex(), "crs": crs.authid() or crs.toWkt() if crs else "",
                  "ground": ground, "alignment": self.alignment_combo.currentText(),
                  "profile": self.profile_combo.currentText(), "time": time.time()}
        QgsSettings().setValue(f"{SETTINGS}/files/{self._file_key(path)}", json.dumps(record))

    def _recall_file(self, path):
        """The axis order, design CRS and ground last used with this file (the user's own choices, not guesses)."""
        remembered = self._remembered(path)
        if not remembered:
            return
        if remembered.get("axis") in (1, 2) and self.axis_combo.currentIndex() == 0:
            self.axis_combo.setCurrentIndex(remembered["axis"])
        if remembered.get("crs") and self._file_crs() is None:
            crs = QgsCoordinateReferenceSystem(remembered["crs"])
            if crs.isValid():
                self.crs_widget.setCrs(crs)
        ground = remembered.get("ground") or {}
        self._offer_ground(ground)

    def _offer_ground(self, ground):
        """Select the remembered ground: its raster layer when loaded, else the remembered DEM or surface file."""
        kind = ground.get("type")
        if kind not in ("dem", "tin") or not ground.get("path"):
            return
        target = os.path.normcase(os.path.abspath(ground["path"]))
        for i in range(self.ground_combo.count()):
            item_kind, ref, name = self.ground_combo.itemData(i)
            if item_kind == "layer":
                layer = QgsProject.instance().mapLayer(ref)
                if layer is not None and os.path.normcase(os.path.abspath(layer.source().split("|")[0])) == target:
                    self.ground_combo.setCurrentIndex(i)
                    return
            if item_kind == "tin" and kind == "tin" and os.path.normcase(os.path.abspath(ref)) == target and \
                    name == ground.get("surface"):
                self.ground_combo.setCurrentIndex(i)
                return
        if not os.path.isfile(ground["path"]):
            return
        text = (f"DEM: {ground.get('name') or os.path.basename(ground['path'])} (used last time)" if kind == "dem" else
                f"Surface {ground.get('surface')} in {os.path.basename(ground['path'])} (used last time)")
        index = max(self.ground_combo.findData(("other", "", "")), 0)
        self.ground_combo.insertItem(index, text, ("spec", json.dumps(ground), ""))
        self.ground_combo.setCurrentIndex(index)

    def _file_typed(self):
        path = self.file_edit.text().strip()
        if path and os.path.isfile(path) and (self.project is None or self.project.get("landxml") != path):
            self.set_file(path)

    def _fill_ground(self, path, surfaces):
        """TIN surfaces in the file, raster layers in the project, another LandXML, a DEM file, none."""
        self.ground_combo.clear()
        for name, _node in surfaces:
            self.ground_combo.addItem(f"Surface in this file: {name}", ("tin", path, name))
        for layer in QgsProject.instance().mapLayers().values():
            if isinstance(layer, QgsRasterLayer):
                crs = layer.crs().authid() or "no CRS"
                self.ground_combo.addItem(f"Layer: {layer.name()} ({crs})", ("layer", layer.id(), layer.name()))
        self.ground_combo.addItem("Surface in another LandXML (Civil 3D or OpenRoads)…", ("other", "", ""))
        self.ground_combo.addItem("DEM file…", ("dem", "", ""))
        self.ground_combo.addItem("No ground", ("none", "", ""))
        # a surface in the file that looks like existing ground, else the first raster layer, else the first surface
        best = None
        for i in range(self.ground_combo.count()):
            kind, _p, name = self.ground_combo.itemData(i)
            if kind == "tin" and any(k in name.lower() for k in ("eg", "exist", "ground", "survey", "topo")):
                best = i
                break
        if best is None:
            for i in range(self.ground_combo.count()):
                if self.ground_combo.itemData(i)[0] == "layer":
                    best = i
                    break
        if best is None:                     # nothing to read the ground from: not a choice that opens a file dialog
            best = next((i for i in range(self.ground_combo.count())
                         if self.ground_combo.itemData(i)[0] in ("tin", "layer", "none")), 0)
        self.ground_combo.setCurrentIndex(best)

    def _crs_from_file(self, path, records):
        """The declared EPSG code when it fits the coordinates (either axis order), else left for the user."""
        from .crs_utils import crs_fits, declared_epsg

        code = declared_epsg(path)
        pts = [p for r in records for seg in r["segments"] for p in seg["points"]][:50]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        if code:
            crs = QgsCoordinateReferenceSystem(f"EPSG:{code}")
            if crs.isValid() and (not pts or (crs_fits(crs, xs, ys) and crs_fits(crs, ys, xs))) and not crs.isGeographic():
                self.crs_widget.setCrs(crs)
                return
            self._message(f"The file declares EPSG:{code}, which does not fit its coordinates: choose the design CRS.",
                          Qgis.MessageLevel.Warning)
        elif not self._file_crs():
            self._message("The file does not declare its CRS: choose the design CRS (needed to show the section on "
                          "the map and to use a DEM in another CRS).", Qgis.MessageLevel.Info)

    def _alignment_changed(self):
        if self._loading:
            return
        from ..landxml.parser import load_document

        self.profile_combo.clear()
        path = self.file_edit.text()
        if not path or not self.alignment_combo.currentText():
            return
        try:
            node = cb.alignment_element(load_document(path).root, self.alignment_combo.currentText())
            for p in cb.design_profiles(node):
                self.profile_combo.addItem(p.attrib.get("name", "?"))
        except ValueError as error:
            self._message(str(error), Qgis.MessageLevel.Warning)

    def _ground_spec(self):
        kind, path, name = self.ground_combo.currentData() or ("none", "", "")
        if kind == "spec":
            return json.loads(path)
        if kind == "layer":
            layer = QgsProject.instance().mapLayer(path)
            if layer is None:
                self._message("That raster layer is no longer in the project.", Qgis.MessageLevel.Warning)
                return None
            source = layer.source().split("|")[0]
            crs = layer.crs()
            return {"type": "dem", "path": source, "name": layer.name(),
                    "crs": crs.authid() or crs.toWkt() if crs.isValid() else None}
        if kind == "dem":
            dem, _ = QFileDialog.getOpenFileName(self, "DEM (its CRS is read from the file)", "",
                                                 "Rasters (*.tif *.tiff *.img *.vrt);;All (*)")
            if not dem:
                return None
            from osgeo import gdal
            ds = gdal.Open(dem)
            wkt = ds.GetProjection() if ds is not None else ""
            return {"type": "dem", "path": dem, "crs": wkt or None}
        if kind == "other":
            from ..core import list_surfaces

            other, _ = QFileDialog.getOpenFileName(self, "LandXML with the ground surface", "", "LandXML (*.xml *.landxml)")
            if not other:
                return None
            names = [n for n, _node in list_surfaces(other)]
            if not names:
                self._message("That file has no surface.", Qgis.MessageLevel.Warning)
                return None
            name, ok = QInputDialog.getItem(self, "Ground surface", "Surface", names, 0, False)
            return {"type": "tin", "path": other, "surface": name} if ok else None
        if kind == "tin":
            return {"type": "tin", "path": path, "surface": name}
        return {"type": "none"}

    def load_context(self):
        if self.axis_combo.currentIndex() == 0:
            self._message("Choose the axis order of the file (it is never guessed).", Qgis.MessageLevel.Warning)
            return
        path = self.file_edit.text()
        if not path:
            self._message("Choose the LandXML file.", Qgis.MessageLevel.Warning)
            return
        ground = self._ground_spec()
        if ground is None:
            return
        northing_first = self.axis_combo.currentIndex() == 1
        design_crs = self._file_crs()
        if ground.get("type") == "dem" and ground.get("crs") and design_crs is None:
            self._message("Choose the design CRS (File CRS) so the DEM can be transformed into it.",
                          Qgis.MessageLevel.Warning)
            return
        fresh = self.project is None or self.project.get("landxml") != path
        if fresh:
            std = self.standard_combo.currentData() or "generic_sections"
            template = self.template_combo.currentText() or None
            self.project = cb.new_project(path, self.alignment_combo.currentText(), self.profile_combo.currentText(), std,
                                          template, northing_first, self.speed_spin.value(), ground)
            self.undo_stack, self.redo_stack = [], []
        else:
            self.project.update(alignment=self.alignment_combo.currentText(), profile=self.profile_combo.currentText(),
                                northing_first=northing_first, ground=ground)
        if design_crs is not None:
            self.project["crs"] = design_crs.authid() or design_crs.toWkt()
        self.project["vertical_unit"] = self.vunit_combo.currentData() or None
        QgsSettings().setValue(f"{SETTINGS}/vertical_unit", self.vunit_combo.currentData() or "")
        self._remember_file(path, ground)
        self._prepare()
        if fresh and self.context is not None:
            self._offer_autosave()

    def _prepare(self):
        try:
            self.context = cb.prepare(self.project)
        except (OSError, ValueError) as error:
            self.context = None
            self._message(str(error), Qgis.MessageLevel.Warning)
            self.chart.message = str(error)
            self.chart.set_section(None)
            return
        frame = self.context["frame"]
        self.station = min(max(self.station, frame.start), frame.end) if self.station else frame.start
        self.station_spin.setRange(frame.start, frame.end)
        names = list(self.project["assemblies"])
        self.assembly_name = self.assembly_name if self.assembly_name in names else (names[0] if names else None)
        for w in self.context["warnings"]:
            self._message(w, Qgis.MessageLevel.Warning)
        self._sync_ui()
        self.redraw(keep_view=False)

    # ================================================================== project edits (undoable)
    def _snapshot(self):
        if self.project is not None:
            self.undo_stack.append(json.dumps(self.project))
            self.undo_stack = self.undo_stack[-UNDO_LIMIT:]
            self.redo_stack = []

    def _apply(self, change, refresh=True):
        """Run ``change(project)`` as one undo step, then refresh the context and redraw."""
        if self.project is None:
            return
        self._snapshot()
        change(self.project)
        self._autosave_timer.start()
        if refresh:
            self._refresh()

    def _refresh(self, keep_view=True):
        if self.context is None:
            return
        try:
            cb.refresh_context(self.context)
        except ValueError as error:
            self._message(str(error), Qgis.MessageLevel.Warning)
            return
        self._sync_ui(keep_props=True)
        self.redraw(keep_view=keep_view)

    def undo(self):
        if not self.undo_stack:
            return
        self.redo_stack.append(json.dumps(self.project))
        self._replace_project(json.loads(self.undo_stack.pop()))

    def redo(self):
        if not self.redo_stack:
            return
        self.undo_stack.append(json.dumps(self.project))
        self._replace_project(json.loads(self.redo_stack.pop()))

    def _replace_project(self, project):
        self.project.clear()
        self.project.update(project)
        self._autosave_timer.start()
        self.context["project"] = self.project
        self._refresh()

    def _set_project(self, key, value):
        if self.project is not None and self.project.get(key) != value:
            self._apply(lambda p: p.__setitem__(key, value))

    def _set_path(self, path, value):
        if self.project is None or self._loading:
            return
        target = self.project
        for key in path[:-1]:
            target = target.setdefault(key, {})
        if target.get(path[-1]) == value:
            return

        def change(p):
            t = p
            for key in path[:-1]:
                t = t.setdefault(key, {})
            t[path[-1]] = value
        self._apply(change)

    # ---- assemblies and elements
    def _assembly(self, project=None):
        project = project or self.project
        return project["assemblies"].get(self.assembly_name) if project and self.assembly_name else None

    def _items(self, project=None, side=None):
        a = self._assembly(project)
        side = side or self.side
        if a is None:
            return None
        if side == "median":
            return [a["median"]] if a.get("median") else []
        if side == "left" and a.get("left") in (None, "mirror"):
            return a["right"]
        return a.setdefault(side, [])

    def _ensure_ids(self, items):
        asm.assign_ids({"right": items})

    def _mirrored(self, project=None):
        a = self._assembly(project)
        return a is not None and a.get("left") in (None, "mirror")

    def _split_for(self, p, side):
        """Before a change to the elements of one side of a mirrored assembly: give the left side its own copy, so
        the change applies to ``side`` only. True when the sides were split."""
        a = self._assembly(p)
        if side in ("left", "right") and a is not None and a.get("left") in (None, "mirror"):
            a["left"] = copy.deepcopy(a["right"])
            asm.assign_ids(a)
            return True
        return False

    def _split_note(self, split, side):
        if split:
            self._message(f"Changed the {side} side only: left and right are now edited separately ('Mirror right to "
                          f"left' makes them equal again).")

    def add_element(self, kind):
        if self._assembly() is None or self.side == "median":
            return
        row = self.element_list.currentRow()
        items = self._items() or []
        after = items[row].get("id") if 0 <= row < len(items) else None
        position = self.add_element_at(self.side, after, kind, both=self._mirrored())    # mirrored: on both sides
        if position is not None:
            self.element_list.setCurrentRow(position)

    def add_element_at(self, side, after_id, kind, both=False):
        """Insert a new ``kind`` element after ``after_id`` (at the end when None) on ``side``; on both sides when
        ``both`` (or when mirrored and ``both``). Returns its position on ``side``."""
        if self._assembly() is None or side == "median":
            return None
        result = {}

        def change(p):
            split = False if both else self._split_for(p, side)
            result["split"] = split
            sides = [side] if not both or self._mirrored(p) else ["right", "left"]
            for one in sides:
                items = self._side_items(p, one)
                new = asm.element(kind)
                new["id"] = ""
                index = next((k for k, e in enumerate(items) if e.get("id") == after_id), None)
                position = index + 1 if index is not None else len(items)
                if kind != "daylight" and items and items[-1]["type"] == "daylight" and position >= len(items):
                    position = len(items) - 1                   # keep the daylight last
                items.insert(position, new)
                self._ensure_ids(items)
                if one == side:
                    result["position"] = position
        self._apply(change)
        self._split_note(result.get("split"), side)
        return result.get("position")

    def remove_element(self):
        row = self.element_list.currentRow()
        items = self._items() or []
        if not 0 <= row < len(items) or self.side == "median":
            return
        self.remove_element_at(self.side, items[row].get("id"))

    def remove_element_at(self, side, eid, both=False):
        """Remove element ``eid`` from ``side`` only (a mirrored assembly is split first), or from both sides."""
        if self._assembly() is None or side == "median":
            return
        result = {}

        def change(p):
            if both and not self._mirrored(p):          # this element, and its counterpart on the other side
                items = self._side_items(p, side)
                index = next((k for k, e in enumerate(items) if e.get("id") == eid), None)
                if index is None:
                    return
                kind = items.pop(index)["type"]
                other = self._side_items(p, "left" if side == "right" else "right")
                match = next((k for k, e in enumerate(other) if e.get("id") == eid), None)
                if match is None and index < len(other) and other[index]["type"] == kind:
                    match = index
                if match is not None:
                    other.pop(match)
                return
            result["split"] = False if both else self._split_for(p, side)
            items = self._side_items(p, side)
            match = next((k for k, e in enumerate(items) if e.get("id") == eid), None)
            if match is not None:
                items.pop(match)
        self._apply(change)
        self._split_note(result.get("split"), side)

    def move_element(self, step):
        row = self.element_list.currentRow()
        items = self._items() or []
        if not 0 <= row < len(items) or self.side == "median":
            return
        position = self.move_element_at(self.side, items[row].get("id"), step)
        if position is not None:
            self.element_list.setCurrentRow(position)

    def move_element_at(self, side, eid, step):
        """Move element ``eid`` on ``side`` ``step`` places outwards (+) or inwards (-). Returns its new position."""
        items = self._side_items(self.project, side) or []
        row = next((k for k, e in enumerate(items) if e.get("id") == eid), None)
        if row is None or not 0 <= row + step < len(items) or side == "median":
            return None
        result = {}

        def change(p):
            result["split"] = self._split_for(p, side)
            its = self._side_items(p, side)
            its[row], its[row + step] = its[row + step], its[row]
        self._apply(change)
        self._split_note(result.get("split"), side)
        return row + step

    def element_menu(self, side, eid, position):
        """The right-click menu of an element on the section: edit, insert, move, copy, remove."""
        from qgis.PyQt.QtWidgets import QMenu

        self._element_clicked(side, eid)
        items = self._side_items(self.project, side) or []
        element = next((e for e in items if e.get("id") == eid), None)
        if element is None:
            return
        label = element.get("name") or asm.LABELS.get(element["type"], element["type"])
        mirrored = self._mirrored()
        menu = QMenu(self)
        menu.addSection(f"{label} ({'both sides, mirrored' if mirrored and side != 'median' else side})")
        actions = {menu.addAction("Edit parameters…"): lambda: self.edit_element_dialog(side, eid)}
        if side != "median":
            for title, both in (("Insert after it (this side)", False), ("Insert after it (both sides)", True)):
                sub = menu.addMenu(title)
                for kind in ("lane", "shoulder", "kerb", "sidewalk", "cycle_track", "verge", "side_drain", "barrier",
                             "custom"):
                    actions[sub.addAction(asm.LABELS[kind])] = (lambda k=kind, b=both: self.add_element_at(side, eid, k, b))
            menu.addSeparator()
            index = next(k for k, e in enumerate(items) if e.get("id") == eid)
            out = menu.addAction("Move outwards")
            out.setEnabled(index + 1 < len(items) and items[index + 1]["type"] != "daylight")
            actions[out] = lambda: self.move_element_at(side, eid, 1)
            inward = menu.addAction("Move inwards")
            inward.setEnabled(index > 0)
            actions[inward] = lambda: self.move_element_at(side, eid, -1)
            if not mirrored:
                actions[menu.addAction(f"Copy to the {'left' if side == 'right' else 'right'} side")] = \
                    lambda: self.copy_to_other_side(side, eid)
            menu.addSeparator()
            actions[menu.addAction(f"Remove from the {side} side")] = lambda: self.remove_element_at(side, eid)
            actions[menu.addAction("Remove from both sides")] = lambda: self.remove_element_at(side, eid, both=True)
        else:
            actions[menu.addAction("Remove the median")] = self.toggle_median
        chosen = menu.exec(position)
        if chosen in actions:
            self._later(actions[chosen])

    def edit_element_dialog(self, side, eid):
        """A small window with the parameters of element ``eid`` on ``side`` (stays open while you edit)."""
        from qgis.PyQt.QtWidgets import QDialog, QDialogButtonBox

        items = self._side_items(self.project, side) or []
        element = next((e for e in items if e.get("id") == eid), None)
        if element is None:
            return None
        if self._edit_dialog is not None:
            self._edit_dialog.close()
        dialog = QDialog(self)
        dialog.setWindowTitle(f"{asm.LABELS.get(element['type'], element['type'])} – {side}")
        form = QFormLayout(dialog)
        where = "both sides (mirrored)" if side != "median" and self._mirrored() else side
        self._build_props(form, element, lambda k, v: self._later(self._set_element_at, side, eid, k, v), where)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.close)
        form.addRow(buttons)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.finished.connect(lambda *_a: setattr(self, "_edit_dialog", None))
        self._edit_dialog = dialog
        dialog.show()
        return dialog

    def copy_to_other_side(self, side, eid):
        """Copy element ``eid`` from ``side`` to the same place on the other side (sides edited separately)."""
        other = "left" if side == "right" else "right"
        items = self._side_items(self.project, side) or []
        row = next((k for k, e in enumerate(items) if e.get("id") == eid), None)
        if row is None or self._mirrored():
            return

        def change(p):
            source = next(e for e in self._side_items(p, side) if e.get("id") == eid)
            target = self._side_items(p, other)
            new = copy.deepcopy(source)
            new["id"] = ""
            position = min(row, len(target) - (1 if target and target[-1]["type"] == "daylight" else 0))
            target.insert(max(position, 0), new)
            self._ensure_ids(target)
        self._apply(change)

    def toggle_median(self):
        if self._assembly() is None:
            return

        def change(p):
            a = self._assembly(p)
            a["median"] = None if a.get("median") else asm.element("median", id="median")
            asm.assign_ids(a)
        self._apply(change)

    def mirror(self, on):
        if self._assembly() is None:
            return

        def change(p):
            a = self._assembly(p)
            a["left"] = "mirror" if on else copy.deepcopy(a["right"])
            asm.assign_ids(a)
        self._apply(change)

    def add_template_assembly(self):
        if self.project is None:
            self._message("Load the alignment first.", Qgis.MessageLevel.Warning)
            return
        name = self.template_combo.currentText()
        if not name:
            return
        std = load_section_standard(self.project["standard"])
        label = name
        k = 2
        while label in self.project["assemblies"]:
            label = f"{name} ({k})"
            k += 1
        self._apply(lambda p: cb.add_template(p, std, name, label))
        self.assembly_name = label
        self._sync_ui()

    def rename_assembly(self):
        if self.assembly_name is None:
            return
        name, ok = QInputDialog.getText(self, "Rename assembly", "Name", text=self.assembly_name)
        if not ok or not name or name in self.project["assemblies"]:
            return
        old = self.assembly_name

        def change(p):
            p["assemblies"][name] = p["assemblies"].pop(old)
            for r in p["regions"]:
                if r["assembly"] == old:
                    r["assembly"] = name
        self.assembly_name = name
        self._apply(change)

    def copy_assembly(self):
        if self.assembly_name is None:
            return
        name = f"{self.assembly_name} copy"
        self._apply(lambda p: p["assemblies"].__setitem__(name, copy.deepcopy(p["assemblies"][self.assembly_name])))
        self.assembly_name = name
        self._sync_ui()

    def _standard_changed(self):
        sid = self.standard_combo.currentData()
        if sid:
            QgsSettings().setValue(f"{SETTINGS}/standard", sid)
        try:
            std = load_section_standard(sid)
        except ValueError:
            return
        self.template_combo.clear()
        self.template_combo.addItems(list(std.templates()))
        if self.project is not None and self.project.get("standard") != sid and not self._loading:
            self._apply(lambda p: p.__setitem__("standard", sid))

    def save_as_standard(self):
        if self.project is None:
            return
        std = load_section_standard(self.project["standard"])
        data = std.as_dict()
        name, ok = QInputDialog.getText(self, "Save as standard", "Name of the new standard",
                                        text=f"{std.name} (my templates)")
        if not ok or not name:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save standard", "", "JSON (*.json)")
        if not path:
            return
        data["id"] = os.path.splitext(os.path.basename(path))[0]
        data["name"] = name
        data["buildups"] = copy.deepcopy(self.project.get("buildups", {}))
        for aname, a in self.project["assemblies"].items():
            data.setdefault("templates", {})[aname] = {"ref": "User template", "median": a.get("median"),
                                                       "right": a["right"], "left": a.get("left", "mirror")}
        save_user_standard(data, path)
        self._message(f"Saved the standard to {path}. Pick it with 'Open…' in a project or add the folder to the list.")

    # ---- element list and properties
    def _side_changed(self, index):
        self.side = ["right", "left", "median"][index]
        self._fill_elements()

    def _assembly_changed(self, _index):
        if self._loading:
            return
        self.assembly_name = self.assembly_combo.currentText() or None
        self._fill_elements()

    def _fill_elements(self, keep_row=False):
        row = self.element_list.currentRow()
        self.element_list.blockSignals(True)
        self.element_list.clear()
        for k, e in enumerate(self._items() or []):
            label = e.get("name") or asm.LABELS.get(e["type"], e["type"])
            extra = f"  {float(e['width']):g}" if "width" in e and e["type"] != "median" else ""
            self.element_list.addItem(f"{k + 1}. {label}{extra}")
        self.element_list.blockSignals(False)
        if keep_row and 0 <= row < self.element_list.count():
            self.element_list.setCurrentRow(row)
        elif self.element_list.count():
            self.element_list.setCurrentRow(0)
        else:
            self._fill_props(None)

    def _sig(self, side, element):
        return (side, element.get("id"), json.dumps(element, sort_keys=True, default=str)) if element else None

    def _element_row(self, row):
        items = self._items() or []
        element = items[row] if 0 <= row < len(items) else None
        self.selected = (self.side, element.get("id")) if element else None
        self.chart.selected = self.selected
        self.chart.update()
        sig = self._sig(self.side, element)
        if sig is not None and sig == self._props_sig:
            return                      # the form already shows this element as it is (an edit made in the form)
        self._fill_props(element)

    def _element_clicked(self, side, eid):
        index = {"right": 0, "left": 1, "median": 2}[side]
        if self.side_combo.currentIndex() != index:
            self.side_combo.setCurrentIndex(index)
        items = self._items() or []
        row = next((k for k, e in enumerate(items) if e.get("id") == eid), -1)
        if row >= 0:
            self.element_list.setCurrentRow(row)

    def _fill_props(self, element):
        while self.props_form.rowCount():
            self.props_form.removeRow(0)
        self._props_sig = self._sig(self.side, element)
        if element is None:
            return
        mirrored = self.side in ("left", "right") and (self._assembly() or {}).get("left") in (None, "mirror")
        self._build_props(self.props_form, element, lambda k, v: self._later(self._set_element, k, v),
                          "both sides (mirrored)" if mirrored else self.side)

    def _build_props(self, form, element, setter, where=""):
        """The property widgets of ``element`` in ``form``; ``setter(key, value)`` applies an edit (deferred, so the
        widget finishes its own event before the form is rebuilt)."""
        full = asm.complete(element)
        std = self.context["standard"] if self.context else None
        unit = "m" if not self.context or self.context["unit"] == "meter" else "ft"
        form.addRow(QLabel(f"<b>{asm.LABELS.get(element['type'], element['type'])}</b> "
                           f"(id {element.get('id', '')}{', ' + where if where else ''})"))
        for key, default, kind, label in asm.SCHEMA[element["type"]]:
            value = full.get(key, default)
            widget = None
            if kind in ("length", "percent", "ratio"):
                widget = QDoubleSpinBox()
                widget.setDecimals(3)
                widget.setRange(-1e6 if kind == "percent" else 0.0, 1e6)
                widget.setSuffix({"length": f" {unit}", "percent": " %", "ratio": " H:1V"}[kind])
                widget.setValue(float(value or 0.0))
                limit = std.limit(element["type"], key, full.get("kind")) if std else None
                if limit:
                    widget.setToolTip(f"{std.name}: {limit.get('min', '–')} to {limit.get('max', '–')} "
                                      f"({limit.get('ref', '')}). {limit.get('note', '')} Advisory only.")
                widget.setKeyboardTracking(False)
                widget.editingFinished.connect(lambda w=widget, k=key: setter(k, float(w.value())))
            elif kind == "bool":
                widget = QCheckBox()
                widget.setChecked(bool(value))
                widget.toggled.connect(lambda v, k=key: setter(k, bool(v)))
            elif kind == "text":
                widget = QLineEdit(str(value or ""))
                widget.editingFinished.connect(lambda w=widget, k=key: setter(k, w.text()))
            elif kind in ("buildup", "drain", "material", "profile") or isinstance(kind, list):
                widget = QComboBox()
                if isinstance(kind, list):
                    options = kind
                elif kind == "buildup":
                    options = [""] + list((self.project or {}).get("buildups", {}))
                elif kind == "drain":
                    options = [""] + (std.side_drain_names() if std else [])
                elif kind == "profile":
                    options = [""] + [self.profile_combo.itemText(i) for i in range(self.profile_combo.count())]
                else:
                    options = (std.materials() if std else []) or ["earth"]
                for o in options:
                    widget.addItem(o or "(none)", o)
                index = widget.findData(value)
                widget.setCurrentIndex(max(index, 0))
                widget.currentIndexChanged.connect(lambda i, w=widget, k=key: setter(k, w.currentData()) if i >= 0 else None)
            elif kind == "bands":
                widget = QLineEdit(bands_text(value))
                widget.setPlaceholderText("e.g. 1:4 to 1; 1:3 to 2; 1:1.5   (empty = the standard's bands)")
                widget.editingFinished.connect(lambda w=widget, k=key: self._bands_to(setter, k, w.text()))
            elif kind == "steps":
                widget = QLineEdit(json.dumps(value))
                widget.setToolTip("[[width, fall %, rise (or null), code], ...] - any shape you need")
                widget.editingFinished.connect(lambda w=widget, k=key: self._json_to(setter, k, w.text()))
            if widget is not None:
                form.addRow(label, widget)

    def _live(self, index=0):
        """False while the dock is being destroyed, or for the -1 index a combo box emits as it is cleared."""
        if not self._alive["alive"] or index < 0:
            return False
        try:
            from qgis.PyQt import sip

            return not sip.isdeleted(self._queue_timer)
        except ImportError:
            return True

    def _later(self, function, *args):
        """Run ``function(*args)`` once the current event is done (a widget must not be deleted inside its own
        signal: that crashed QGIS when Enter was pressed in a spin box)."""
        if not self._alive["alive"]:
            return
        try:
            from qgis.PyQt import sip

            if sip.isdeleted(self._queue_timer):
                return
        except ImportError:
            pass
        self._queue.append((function, args))
        self._queue_timer.start()

    def _run_queue(self):
        queue, self._queue = self._queue, []
        for function, args in queue:
            function(*args)

    def _bands_to(self, setter, key, text):
        try:
            setter(key, parse_bands(text))
        except ValueError:
            self._message("Bands are written like '1:4 to 1; 1:3 to 2; 1:1.5'.", Qgis.MessageLevel.Warning)

    def _json_to(self, setter, key, text):
        try:
            setter(key, json.loads(text))
        except ValueError:
            self._message("Not valid JSON.", Qgis.MessageLevel.Warning)

    def _set_element(self, key, value):
        row = self.element_list.currentRow()
        items = self._items() or []
        if not 0 <= row < len(items):
            return
        self._set_element_at(self.side, items[row].get("id"), key, value)

    def _side_items(self, project, side):
        """The element list of ``side`` in the current assembly of ``project`` (the right list when left mirrors it)."""
        a = self._assembly(project)
        if a is None:
            return None
        if side == "median":
            return [a["median"]] if a.get("median") else []
        if side == "left" and a.get("left") in (None, "mirror"):
            return a["right"]
        return a.setdefault(side, [])

    def _set_element_at(self, side, eid, key, value):
        """Set ``key`` of element ``eid`` on ``side`` (both sides when they are mirrored)."""
        items = self._side_items(self.project, side) or []
        element = next((e for e in items if e.get("id") == eid), None)
        if element is None or element.get(key) == value:
            return

        def change(p):
            target = next(e for e in self._side_items(p, side) if e.get("id") == eid)
            target[key] = value
            if target["type"] == "side_drain" and key in ("shape", "foreslope", "depth", "bottom", "backslope"):
                target[f"_set_{key}"] = True                  # a user value wins over the standard drain type
            if target["type"] == "side_drain" and key == "drain_type":
                for k in ("shape", "foreslope", "depth", "bottom", "backslope"):
                    target.pop(f"_set_{k}", None)
            if (side, eid) == (self.selected or (None, None)) or (self.side == side and self._props_sig and
                                                                   self._props_sig[1] == eid):
                self._props_sig = self._sig(self.side, target)       # the form shows the edit already: no rebuild
        self._apply(change)

    # ---- drags from the chart
    def _drag_value(self, side, eid, key, value):
        items = self._items(side=side if side != "median" else "median") or []
        if side == "left" and (self._assembly() or {}).get("left") in (None, "mirror"):
            items = self._assembly()["right"]
        element = next((e for e in items if e.get("id") == eid), None)
        if element is None or element.get(key) == value:
            return
        if not getattr(self, "_dragging", False):
            self._snapshot()                 # one undo step for the whole drag
            self._dragging = True
        element[key] = value
        self._refresh()

    def _fall_dragged(self, side, eid, fall):
        items = self._items(side=side) or []
        element = next((e for e in items if e.get("id") == eid), None)
        if element is None:
            return
        key = "slope" if element["type"] == "verge" else "crossfall"
        if element["type"] in ("sidewalk", "cycle_track"):
            fall = -fall
        self._drag_value(side, eid, key, fall)

    def _drag_finished(self):
        self._dragging = False
        self._autosave_timer.start()
        self._fill_elements(keep_row=True)

    # ---- regions
    def _fill_regions(self):
        self.region_table.blockSignals(True)
        self.region_table.setRowCount(0)
        for r in (self.project or {}).get("regions", []):
            row = self.region_table.rowCount()
            self.region_table.insertRow(row)
            for col, value in enumerate((r.get("start"), r.get("end"), r.get("assembly"), r.get("transition", 0))):
                text = "" if value is None else (f"{value:g}" if isinstance(value, (int, float)) else str(value))
                self.region_table.setItem(row, col, QTableWidgetItem(text))
        self.region_table.blockSignals(False)

    def _regions_edited(self, _item):
        regions = []
        try:
            for row in range(self.region_table.rowCount()):
                def cell(col):
                    item = self.region_table.item(row, col)
                    return item.text().strip() if item else ""
                start, end = cell(0), cell(1)
                regions.append({"start": float(start) if start else None, "end": float(end) if end else None,
                                "assembly": cell(2), "transition": float(cell(3) or 0)})
        except ValueError:
            self._message("Region stations and transitions must be numbers.", Qgis.MessageLevel.Warning)
            return
        self._apply(lambda p: p.__setitem__("regions", regions))

    def split_region(self):
        if self.context is None:
            return
        s = round(self.station, 3)

        def change(p):
            regions = cb.resolve_regions(p, self.context["frame"].start, self.context["frame"].end)
            out = []
            for r in regions:
                if r["start"] < s < r["end"]:
                    out.append(dict(r, end=s))
                    out.append(dict(r, start=s, transition=0.0))
                else:
                    out.append(r)
            p["regions"] = out
        self._apply(change)

    def remove_region(self):
        row = self.region_table.currentRow()
        if row < 0 or len(self.project.get("regions", [])) <= 1:
            return

        def change(p):
            removed = p["regions"].pop(row)
            if row > 0:
                p["regions"][row - 1]["end"] = removed["end"]
            elif p["regions"]:
                p["regions"][0]["start"] = removed["start"]
        self._apply(change)

    # ---- build-ups
    def _fill_buildups(self):
        self.buildup_table.blockSignals(True)
        self.buildup_table.setRowCount(0)
        for name, b in (self.project or {}).get("buildups", {}).items():
            for c in b.get("courses", []):
                row = self.buildup_table.rowCount()
                self.buildup_table.insertRow(row)
                for col, value in enumerate((name, c.get("name", ""), c.get("material", ""), c.get("thickness", 0),
                                             c.get("unit", "m3"))):
                    self.buildup_table.setItem(row, col, QTableWidgetItem(f"{value:g}" if isinstance(value, float) else str(value)))
        self.buildup_table.blockSignals(False)

    def _buildups_edited(self, _item):
        buildups = {}
        try:
            for row in range(self.buildup_table.rowCount()):
                def cell(col):
                    item = self.buildup_table.item(row, col)
                    return item.text().strip() if item else ""
                if not cell(0):
                    continue
                buildups.setdefault(cell(0), {"courses": []})["courses"].append(
                    {"name": cell(1) or "Course", "material": cell(2), "thickness": float(cell(3) or 0), "unit": cell(4) or "m3"})
        except ValueError:
            self._message("Thickness must be a number.", Qgis.MessageLevel.Warning)
            return
        self._apply(lambda p: p.__setitem__("buildups", buildups))

    def add_course(self):
        name = "Carriageway"
        row = self.buildup_table.currentRow()
        if row >= 0 and self.buildup_table.item(row, 0):
            name = self.buildup_table.item(row, 0).text()
        self._apply(lambda p: p.setdefault("buildups", {}).setdefault(name, {"courses": []})["courses"].append(
            {"name": "New course", "material": "", "thickness": 0.1, "unit": "m3"}))

    def remove_course(self):
        row = self.buildup_table.currentRow()
        if row < 0:
            return
        name = self.buildup_table.item(row, 0).text()
        course = self.buildup_table.item(row, 1).text()

        def change(p):
            b = p["buildups"].get(name, {"courses": []})
            b["courses"] = [c for c in b["courses"] if c.get("name") != course]
            if not b["courses"]:
                p["buildups"].pop(name, None)
        self._apply(change)

    # ================================================================== UI sync and drawing
    def _sync_ui(self, keep_props=False):
        if self.project is None:
            return
        self._loading = True
        try:
            index = self.standard_combo.findData(self.project.get("standard"))
            if index >= 0:
                self.standard_combo.setCurrentIndex(index)
            self.speed_spin.blockSignals(True)
            self.speed_spin.setValue(float(self.project.get("design_speed") or 80))
            self.speed_spin.blockSignals(False)
            self.assembly_combo.blockSignals(True)
            self.assembly_combo.clear()
            self.assembly_combo.addItems(list(self.project["assemblies"]))
            if self.assembly_name:
                self.assembly_combo.setCurrentText(self.assembly_name)
            self.assembly_combo.blockSignals(False)
            for path, widget in self.set_widgets.items():
                value = self.project
                for key in path:
                    value = (value or {}).get(key) if isinstance(value, dict) else None
                widget.blockSignals(True)
                if isinstance(widget, QComboBox):
                    i = widget.findData(value)
                    widget.setCurrentIndex(max(i, 0))
                elif isinstance(widget, QCheckBox):
                    widget.setChecked(bool(value))
                elif value is not None:
                    widget.setValue(float(value))
                widget.blockSignals(False)
        finally:
            self._loading = False
        self._fill_elements(keep_row=keep_props)
        self._fill_regions()
        self._fill_buildups()
        self._fill_features()
        if self.context:
            frame, sch = self.context["frame"], self.context["schedules"]
            self.timeline.set_data(frame.start, frame.end, self.context["regions"], sch.records, sch.widen,
                                   self.context.get("features", []))

    def redraw(self, keep_view=True):
        if self.context is None:
            return
        self.status.setText("")
        try:
            self.section = cb.section_at(self.context, self.station)
        except (ValueError, KeyError, IndexError) as error:
            self._message(f"Section at {self.station:.2f}: {error}", Qgis.MessageLevel.Warning)
            return
        self.chart.set_section(self.section, asm.element_spans(self.section), keep_view=keep_view)
        self.timeline.set_station(self.station)
        self.station_spin.blockSignals(True)
        self.station_spin.setValue(self.station)
        self.station_spin.blockSignals(False)
        frame = self.context["frame"]
        self.slider.blockSignals(True)
        self.slider.setValue(int(1000 * (self.station - frame.start) / max(frame.end - frame.start, 1e-9)))
        self.slider.blockSignals(False)
        self._update_checks()
        self._update_quantities()
        self._show_marker()

    def _update_checks(self):
        self.checks_list.clear()
        a = self.context["assemblies"].get(self.section["region"]["assembly"])
        for c in asm.check_assembly(a, self.context["standard"], self.project.get("design_speed")) if a else []:
            item = QListWidgetItem(f"{c['side']}: {c['message']}")
            item.setForeground(QColor("#9a5b00"))
            self.checks_list.addItem(item)
        for w in self.section["warnings"] + self.context.get("refresh_warnings", []):
            item = QListWidgetItem(w)
            item.setForeground(QColor("#a00000"))
            self.checks_list.addItem(item)
        if not self.checks_list.count():
            self.checks_list.addItem("No departures from the standard at this station.")
        self.tabs.setTabText(5, f"Checks ({self.checks_list.count()})" if self.checks_list.count() > 1 else "Checks")

    def _update_quantities(self):
        from ..landxml.earthworks import section_areas
        import numpy as np

        rows = []
        unit = "m" if self.context["unit"] == "meter" else "ft"
        g = self.section.get("ground")
        if g is not None:
            offs, zs = g
            ok = np.isfinite(zs)
            areas = section_areas(self.section["datum"], list(zip(offs[ok], zs[ok]))) if ok.sum() > 1 else None
            if areas:
                rows += [("Cut (to the datum)", areas[0], f"{unit}²"), ("Fill", areas[1], f"{unit}²")]
        totals = {}
        for s in self.section["shapes"]:
            key = f"{s['name']} ({s['element']}, {s['side']})"
            totals[key] = totals.get(key, 0.0) + s["area"]
        rows += [(k, v, f"{unit}²") for k, v in totals.items()]
        top = self.section["top"]
        rows.append(("Footprint width", top[-1].d - top[0].d, unit))
        for side in asm.SIDES:
            dl = self.section["sides"][side]["daylight"]
            if dl.get("type") not in (None, "none"):
                rows.append((f"{side.title()} {dl['type']} height", dl.get("height", 0.0), unit))
        self.qty_table.setRowCount(len(rows))
        for r, (name, value, u) in enumerate(rows):
            self.qty_table.setItem(r, 0, QTableWidgetItem(name))
            self.qty_table.setItem(r, 1, QTableWidgetItem(f"{value:,.3f}"))
            self.qty_table.setItem(r, 2, QTableWidgetItem(u))

    def _point_clicked(self, point):
        st = self.section["states"]
        side = "left" if point.d < 0 else "right"
        state = st[side]
        lines = [f"{point.code or 'Point'} at offset {point.d:.3f}, level {point.z:.3f} (station {self.station:.3f})",
                 "", point.why or "(baseline)", ""]
        region = self.section["region"]
        lines.append(f"Region: {region['assembly']} ({region['start']:.2f} to {region['end']:.2f})"
                     + (f", transition {self.section['transition'] * 100:.0f} %" if self.section.get("transition") is not None else ""))
        if state.super_active and state.lane_fall is not None:
            lines.append(f"Superelevation on the {side}: lane fall {state.lane_fall:.2f} % ({state.fall_source})")
        else:
            lines.append("Normal crossfall (no superelevation here).")
        if state.widening:
            lines.append(f"Curve widening on the {side}: {state.widening:.3f} ({state.widening_source})")
        dl = self.section["sides"][side]["daylight"]
        if dl.get("type") not in (None, "none"):
            lines.append(f"Daylight: {dl['type']}, height {dl.get('height', 0):.2f}, slope {dl.get('source', '')}")
        if self.section.get("shift"):
            lines.append(f"Rotation about an edge: section raised by {self.section['shift']:+.3f}")
        for f in self.section.get("features") or []:
            lines.append(f"Feature here: {f['label']} ({f['side']}, {f['ref']})")
        self.why_text.setPlainText("\n".join(lines))
        self.tabs.setCurrentIndex(6)

    # ---- station
    def set_station(self, station):
        if self.context is None:
            return
        frame = self.context["frame"]
        self.station = min(max(float(station), frame.start), frame.end)
        self.redraw()

    def step(self, direction):
        interval = float((self.project.get("stations") or {}).get("interval") or 20.0) if self.project else 20.0
        self.set_station(self.station + direction * interval)

    def _slider_moved(self, value):
        if self.context is None:
            return
        frame = self.context["frame"]
        self.set_station(frame.start + (frame.end - frame.start) * value / 1000.0)

    def _exaggeration(self, value):
        self.chart.exaggeration = float(value)
        self.chart.update()

    # ================================================================== map
    def _file_crs(self):
        crs = self.crs_widget.crs()
        return crs if crs.isValid() else None

    def _show_marker(self):
        if self.canvas is None or self.section is None:
            return
        crs = self._file_crs()
        if crs is None:
            return
        x, y = self.section["xy"]
        try:
            point = QgsCoordinateTransform(crs, self.canvas.mapSettings().destinationCrs(), QgsProject.instance()).transform(
                QgsPointXY(x, y))
        except QgsCsException:
            return
        if self.marker is None:
            self.marker = QgsVertexMarker(self.canvas)
            self.marker.setColor(QColor("#d81b60"))
            self.marker.setIconSize(14)
            self.marker.setPenWidth(3)
            self.marker.setIconType(QgsVertexMarker.IconType.ICON_CROSS)
        self.marker.setCenter(point)

    def set_picking(self, on):
        if self.canvas is None:
            return
        if on:
            if self._file_crs() is None:
                self._message("Choose the file CRS to pick stations on the map.", Qgis.MessageLevel.Warning)
                self.pick_button.setChecked(False)
                return
            self.tool = QgsMapToolEmitPoint(self.canvas)
            self.tool.canvasClicked.connect(self._map_clicked)
            self.canvas.setMapTool(self.tool)
        elif self.tool is not None:
            self.canvas.unsetMapTool(self.tool)
            self.tool = None

    def _map_clicked(self, point, _button):
        if self.context is None:
            return
        crs = self._file_crs()
        try:
            p = QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(), crs, QgsProject.instance()).transform(point)
        except QgsCsException:
            return
        station, offset = self.context["frame"].station_of(p.x(), p.y())
        self._message(f"Station {station:.2f}, offset {offset:+.2f}")
        self.set_station(station)

    # ---- builds: shown with progress (QGIS stays responsive) and kept until the corridor changes
    class _Cancelled(Exception):
        pass

    def _progress(self, title):
        dialog = QProgressDialog(title, "Cancel", 0, 100, self)
        dialog.setWindowTitle("Corridor Section Editor")
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setMinimumDuration(300)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.setValue(0)
        return dialog

    def _step(self, dialog, value, text):
        if dialog is None:
            return
        dialog.setLabelText(text)
        dialog.setValue(int(value))
        QCoreApplication.processEvents()
        if dialog.wasCanceled():
            raise self._Cancelled()

    def _build_key(self):
        project = {k: v for k, v in self.project.items() if not k.startswith("_")}
        return id(self.context), json.dumps(project, sort_keys=True, default=str)

    def _built(self, title="Building the corridor", progress=None):
        """The corridor of the current project: the last build when nothing has changed since (Preview, Build,
        Export and the next step share it), otherwise built with a progress dialog. None when cancelled."""
        key = self._build_key()
        cached = getattr(self, "_build_cache", None)
        if cached is not None and cached[0] == key:
            return cached[1]
        own = progress is None
        dialog = self._progress(title) if own else progress
        try:
            result = cb.build_corridor(self.project, context=self.context,
                                       progress=lambda v, m: self._step(dialog, v * 0.8 if not own else v, m))
        except self._Cancelled:
            self._message("Cancelled.")
            return None
        finally:
            if own:
                dialog.close()
        self._build_cache = (key, result)
        return result

    def preview_on_map(self):
        if self.context is None:
            return
        crs = self._file_crs()
        if crs is None:
            self._message("Choose the file CRS to preview the edges on the map.", Qgis.MessageLevel.Warning)
            return
        result = self._built("Previewing the corridor edges")
        if result is None:
            return
        layer = QgsVectorLayer(f"LineStringZ?crs={crs.authid()}&field=code:string&field=side:string&field=element:string",
                               "Section editor edges (preview)", "memory")
        features = []
        for line in cb.feature_lines(result):
            f = QgsFeature(layer.fields())
            f.setGeometry(QgsGeometry(QgsLineString([QgsPoint(*p) for p in line["points"]])))
            f.setAttributes([line["code"], line["side"], line["element"]])
            features.append(f)
        layer.dataProvider().addFeatures(features)
        if self.preview_layer is not None and QgsProject.instance().mapLayer(self.preview_layer):
            QgsProject.instance().removeMapLayer(self.preview_layer)
        QgsProject.instance().addMapLayer(layer)
        self.preview_layer = layer.id()
        self._message(f"Previewed {len(features)} edges from {len(result.sections)} sections.")

    # ================================================================== project files and build
    def adopt_profile(self, path, alignment, profile):
        """A design profile was saved (Profile Viewer): when it is for this project's alignment, switch the project to
        the new file and profile, keeping every assembly, region and feature (one undo step)."""
        if self.project is None or self.project.get("alignment") != alignment:
            return False

        def change(p):
            p["landxml"], p["profile"] = path, profile
            p["sha256"] = cb.file_sha256(path)
            if (p.get("ground") or {}).get("type") == "tin" and p["ground"].get("path") == self.file_edit.text():
                p["ground"]["path"] = p["ground"]["path"]          # the ground surface stays where it was
        self._snapshot()
        change(self.project)
        self.file_edit.setText(path)
        self._prepare()
        self._message(f"Now on profile '{profile}' from {os.path.basename(path)}.")
        return True

    def add_suggested_feature(self, alignment, feature):
        """A feature suggested by the Profile Viewer's advisories (climbing lane, descending lane, escape ramp), added to
        the open corridor when it is on that alignment. Returns True when added."""
        if self.project is None or self.project.get("alignment") != alignment:
            self._message(f"Open the corridor of '{alignment}' here first (Profile Viewer: 'Sections and corridor →'), "
                          f"then add the {feature.get('type', 'feature').replace('_', ' ')} again.",
                          Qgis.MessageLevel.Warning)
            return False
        spec = dict(feature)
        kind, at, side = spec.pop("type"), spec.pop("at"), spec.pop("side", None)

        def change(p):
            p.setdefault("features", []).append(cf.new_feature(kind, at, side, types=self.feature_types, **spec))
            cf.assign_ids(p["features"])
        self._apply(change)
        self.feature_list.setCurrentRow(self.feature_list.count() - 1)
        self._message(f"Added a {kind.replace('_', ' ')} at {at:.0f}; adjust it on the Features tab.")
        return True

    def _go_next(self):
        path = getattr(self, "built_path", None)
        if not path:
            self.build()
            path = getattr(self, "built_path", None)
        if path and self.project is not None:
            self.next_step.emit(path, self.project["alignment"])

    # ---- autosave: every change is kept, so a crash or a closed QGIS never loses the corridor
    AUTOSAVE_DIR = None              # tests point this at a temporary folder

    def _autosave_path(self, project=None):
        project = project or self.project
        if not project or not project.get("landxml"):
            return None
        folder = self.AUTOSAVE_DIR
        if folder is None:
            from qgis.core import QgsApplication

            folder = os.path.join(QgsApplication.qgisSettingsDirPath(), "landxml_autosave")
        key = hashlib.md5(f"{os.path.normcase(os.path.abspath(project['landxml']))}|{project.get('alignment', '')}"
                          .encode("utf-8"), usedforsecurity=False).hexdigest()
        return os.path.join(folder, f"corridor_{key}.json")

    def _autosave(self):
        path = self._autosave_path()
        if path is None:
            return
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            cb.save_project(dict(self.project, autosaved=time.time()), path)
        except (OSError, TypeError, ValueError):
            pass

    def _offer_autosave(self):
        """When a corridor on this file and alignment was autosaved, offer it back (a bar with Restore)."""
        path = self._autosave_path()
        self._pending_autosave = None
        if path is None or not os.path.isfile(path):
            self.restore_bar.hide()
            return
        try:
            saved = cb.load_project(path)
        except (OSError, ValueError):
            return
        when = time.strftime("%d %b %H:%M", time.localtime(saved.get("autosaved") or os.path.getmtime(path)))
        n = len(saved.get("assemblies", {}))
        self.restore_label.setText(f"Your corridor work on '{saved.get('alignment')}' was kept automatically ({when}: "
                                   f"{n} assembl{'ies' if n != 1 else 'y'}, {len(saved.get('regions', []))} region(s), "
                                   f"{len(saved.get('features', []))} feature(s)). Restore it?")
        self._pending_autosave = saved
        self.restore_bar.show()

    def restore_autosave(self):
        """Take the autosaved assemblies, regions, features and settings (the file, alignment, profile and ground
        chosen now are kept). Undo goes back to the template."""
        saved = getattr(self, "_pending_autosave", None)
        self.restore_bar.hide()
        if saved is None or self.project is None:
            return False
        keep = {k: self.project.get(k) for k in ("landxml", "sha256", "alignment", "profile", "northing_first", "ground",
                                                 "crs", "vertical_unit")}
        restored = dict(saved)
        restored.pop("autosaved", None)
        restored.update(keep)
        self._snapshot()
        self._replace_project(restored)
        names = list(self.project["assemblies"])
        self.assembly_name = names[0] if names else None
        self._sync_ui()
        self.redraw()
        self._message("Restored the autosaved corridor. Undo goes back to the template.")
        self._pending_autosave = None
        return True

    def discard_autosave(self):
        self.restore_bar.hide()
        self._pending_autosave = None
        self._autosave()                     # the fresh template becomes the autosave

    def open_design(self, path, alignment, profile):
        """Go on from the Profile Viewer: the saved design profile on its alignment. An open project on that alignment
        takes the new profile (keeping its assemblies, regions and features); otherwise the file is opened with the
        alignment and profile chosen, ready for assemblies."""
        if self.adopt_profile(path, alignment, profile):
            return True
        self.set_file(path)
        if self.alignment_combo.findText(alignment) >= 0:
            self.alignment_combo.setCurrentText(alignment)
        if self.profile_combo.findText(profile) >= 0:
            self.profile_combo.setCurrentText(profile)
        kind = (self.ground_combo.currentData() or ("none",))[0]
        if self.axis_combo.currentIndex() != 0 and kind not in ("other", "dem"):
            self.load_context()                 # straight to the section: nothing to ask
            if self.context is not None:
                self._message(f"Opened '{alignment}' with the design profile '{profile}'. Edit the assembly (click, "
                              f"drag or right-click an element), the regions and features, then Build.")
                return True
        missing = [w for w, bad in (("the axis order", self.axis_combo.currentIndex() == 0),
                                    ("the ground", kind in ("other", "dem"))) if bad]
        if missing:
            self._message(f"Opened '{alignment}' with the design profile '{profile}': choose {' and '.join(missing)} "
                          f"above, then Load.", Qgis.MessageLevel.Warning)
        return True

    def open_project(self):
        path, _ = QFileDialog.getOpenFileName(self, "Section project", QgsSettings().value(f"{SETTINGS}/folder", ""),
                                              "Section project (*.json)")
        if path:
            self.load_project_file(path)

    def load_project_file(self, path):
        try:
            project = cb.load_project(path)
        except (OSError, ValueError) as error:
            self._message(f"Cannot open the project: {error}", Qgis.MessageLevel.Warning)
            return
        self.project, self.project_path = project, path
        self.undo_stack, self.redo_stack = [], []
        self._loading = True
        self.file_edit.setText(project["landxml"])
        self.axis_combo.setCurrentIndex(1 if project.get("northing_first", True) else 2)
        self._loading = False
        self.set_file(project["landxml"])
        self.alignment_combo.setCurrentText(project["alignment"])
        self.profile_combo.setCurrentText(project.get("profile", ""))
        self._prepare()

    def save_project(self):
        if self.project is None:
            return
        path = self.project_path
        if not path:
            path, _ = QFileDialog.getSaveFileName(self, "Save section project", "", "Section project (*.json)")
            if not path:
                return
        cb.save_project(self.project, path)
        self.project_path = path
        self._message(f"Saved {path}")

    def build(self):
        if self.context is None:
            return
        start = os.path.splitext(self.project["landxml"])[0] + "_corridor.xml"
        path, _ = QFileDialog.getSaveFileName(self, "Write the corridor LandXML", start, "LandXML (*.xml)")
        if not path:
            return
        if os.path.abspath(path) == os.path.abspath(self.project["landxml"]):
            QMessageBox.warning(self, "Corridor Section Editor", "The source LandXML is never overwritten; choose a new file.")
            return
        progress = self._progress("Building the corridor")
        try:
            result = self._built("Building the corridor", progress)
            if result is None:
                return
            ground = (self.project.get("ground") or {}).get("type", "none") != "none"
            self._step(progress, 80, "Writing the corridor LandXML")
            cb.write_corridor_landxml(result, path, include_ground_surface=ground, target=self.target_combo.currentData())
            self._step(progress, 92, "Quantities and report")
            q = cq.quantities(result)
            base = os.path.splitext(path)[0]
            with open(base + "_report.html", "w", encoding="utf-8") as stream:
                stream.write(cq.report_html(result, q, title=f"{self.project['alignment']} corridor"))
            cq.write_boq(base + "_quantities.xlsx", q)
        except self._Cancelled:
            self._message("Cancelled; nothing was written.")
            return
        finally:
            progress.close()
        if self.project_path is None:
            cb.save_project(self.project, base + "_project.json")
            self.project_path = base + "_project.json"
        self._message(f"Wrote {os.path.basename(path)} ({len(result.sections)} sections), the report and the quantities "
                      f"workbook; {len(result.checks)} advisory departure(s).")
        self.built_path = path
        self.built.emit(path, self.project["alignment"])

    def export_stage(self, stage, path=None):
        """The design at ``stage`` for Civil 3D or OpenRoads (with the ground over the footprint)."""
        if self.context is None:
            return None
        if not path:
            start = os.path.splitext(self.project["landxml"])[0] + f"_{stage}_{self.target_combo.currentData()}.xml"
            path, _ = QFileDialog.getSaveFileName(self, "Export the design", start, "LandXML (*.xml)")
            if not path:
                return None
        if os.path.abspath(path) == os.path.abspath(self.project["landxml"]):
            self._message("The source LandXML is never overwritten; choose a new file.", Qgis.MessageLevel.Warning)
            return None
        progress = self._progress("Exporting the design")
        try:
            result = self._built("Building the corridor", progress)
            if result is None:
                return None
            self._step(progress, 80, "Writing the LandXML")
            cb.write_corridor_landxml(result, path, include_ground_surface=True, target=self.target_combo.currentData(),
                                      stage=stage)
        except self._Cancelled:
            self._message("Cancelled; nothing was written.")
            return None
        finally:
            progress.close()
        self._message(f"Exported the {stage} stage to {path}.")
        return path

    def _edit_profile(self):
        path, alignment = self.file_edit.text(), self.alignment_combo.currentText()
        if not path or not alignment:
            self._message("Open a LandXML file and choose the alignment first.", Qgis.MessageLevel.Warning)
            return
        self.design_profile.emit(path, alignment)

    def _guide(self):
        from ..project_settings import open_guide

        open_guide("section-editor")

    def _message(self, text, level=Qgis.MessageLevel.Info):
        self.status.setText(text)
        if self.iface is not None and level != Qgis.MessageLevel.Info:
            try:
                self.iface.messageBar().pushMessage("Section Editor", text, level, 6)
            except (AttributeError, RuntimeError):
                pass

    def cleanup(self):
        self._alive["alive"] = False
        self._queue = []
        self._queue_timer.stop()
        if self._autosave_timer.isActive():
            self._autosave_timer.stop()
            self._autosave()                 # a pending autosave is written before the dock goes
        self.set_picking(False)
        if self.marker is not None and self.canvas is not None:
            self.canvas.scene().removeItem(self.marker)
            self.marker = None


__all__ = ["SectionEditorDock", "parse_bands", "bands_text"]

