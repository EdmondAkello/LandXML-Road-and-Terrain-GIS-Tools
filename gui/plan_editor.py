"""Plan editor: design a horizontal alignment on the map by its intersection points, with live curve fitting.

Click to add PIs, drag them, drag a curve's handle to change its radius; click a curve to select it; right-click a PI,
a curve or a leg for its menu (edit the curve, minimum radius, insert or delete a PI); radii and spirals are also typed
in the table. The fit is live (the writer's PI fitting); a change that cannot be fitted is
refused with the reason. Saves a new LandXML (with an optional ground profile from a DEM) and hands it to the Profile
Viewer's Design tab and the Corridor Section Editor.
"""

from __future__ import annotations

import math
import os

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeature,
    QgsField,
    QgsGeometry,
    QgsMapLayerProxyModel,
    QgsPointXY,
    QgsProject,
    QgsSettings,
    QgsUnitTypes,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.gui import (QgsDockWidget, QgsMapLayerComboBox, QgsMapTool, QgsProjectionSelectionWidget, QgsRubberBand,
                       QgsVertexMarker)
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..landxml.criteria import list_standards, load_criteria
from ..landxml.plan_design import PlanDesign
from ..landxml.writer import GroundProfile, write_landxml
from .crs_utils import Transformer, ask_crs, crs_fits, declared_epsg, pick
from .dock_utils import setup_dock

SETTINGS = "landxml_road_terrain/plan_editor"
AXIS = ["Axis order to write…", "Northing first (as Civil 3D writes)", "Easting first"]
UNITS = {QgsUnitTypes.DistanceUnit.DistanceMeters: "meter", QgsUnitTypes.DistanceUnit.DistanceFeet: "foot"} \
    if hasattr(QgsUnitTypes, "DistanceUnit") else {}


def _event_point(event):
    return event.mapPoint()


class PlanEditTool(QgsMapTool):
    """Add, drag and delete PIs; drag a curve handle to change its radius."""

    def __init__(self, dock):
        super().__init__(dock.canvas)
        self.dock = dock
        self.drag = None
        self.setCursor(Qt.CursorShape.CrossCursor)

    def _tolerance(self):
        return QgsMapTool.searchRadiusMU(self.canvas()) * 1.5

    def _pi_at(self, p):
        design = self.dock.design
        if design is None:
            return None
        best = None
        for i, (x, y) in enumerate(design.pis):
            q = self.dock.to_map(x, y)
            d = math.hypot(q.x() - p.x(), q.y() - p.y())
            if d <= self._tolerance() and (best is None or d < best[0]):
                best = (d, i)
        return best[1] if best else None

    def _design_tolerance(self, p):
        """The pick tolerance in design units (the map may be in another CRS)."""
        a = self.dock.to_design(p)
        b = self.dock.to_design(QgsPointXY(p.x() + self._tolerance(), p.y()))
        return max(math.hypot(b.x() - a.x(), b.y() - a.y()), 1e-6)

    def _handle_at(self, p):
        for i, (x, y) in self.dock.handles().items():
            q = self.dock.to_map(x, y)
            if math.hypot(q.x() - p.x(), q.y() - p.y()) <= self._tolerance():
                return i
        return None

    def canvasPressEvent(self, event):
        p = _event_point(event)                         # map coordinates, for picking
        d = self.dock.to_design(p) if self.dock.design_crs_ok(ask=True) else None
        if d is None:
            return
        design = self.dock.design
        if event.button() == Qt.MouseButton.RightButton:
            if design is None:
                return
            i = self._pi_at(p)
            if i is None:
                i = self._handle_at(p)
            where = None if i is not None else design.locate(d.x(), d.y(), self._design_tolerance(p))
            point = event.globalPosition().toPoint() if hasattr(event, "globalPosition") else event.globalPos()
            self.dock.context_menu(point, i, where, (d.x(), d.y()))
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if design is None:
            self.dock.start(d.x(), d.y())
            return
        handle = self._handle_at(p)
        if handle is not None:
            self.drag = ("radius", handle, design.mark())
            return
        i = self._pi_at(p)
        if i is not None:
            self.dock.select_pi(i)
            self.drag = ("pi", i, design.mark())
            return
        where = design.locate(d.x(), d.y(), self._design_tolerance(p))
        if where is not None and not event.modifiers() & (Qt.KeyboardModifier.ControlModifier |
                                                           Qt.KeyboardModifier.ShiftModifier):
            if where[0] == "curve":                  # a click on a curve selects it (its PI in the table)
                self.dock.select_pi(where[1])
            else:
                self.dock.status.setText("A leg: Ctrl+click or right-click to insert a PI here.")
            return
        if event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            self.dock.edit(lambda: design.insert_near(d.x(), d.y()))
        else:
            self.dock.edit(lambda: design.add(d.x(), d.y()))

    def canvasMoveEvent(self, event):
        if self.drag is None:
            return
        p = self.dock.to_design(_event_point(event))
        kind, i, _mark = self.drag
        design = self.dock.design
        try:
            if kind == "pi":
                design.move(i, p.x(), p.y())
            else:
                px, py = design.pis[i]
                external = math.hypot(p.x() - px, p.y() - py)
                half = math.radians(abs(design.deflection(i))) / 2
                if half > 1e-6:
                    radius = external / (1 / math.cos(half) - 1)
                    design.set_curve(i, radius=round(max(radius, 1.0), 1))
        except ValueError as error:
            self.dock.status.setText(str(error))
            return
        self.dock.redraw(table=False)

    def canvasReleaseEvent(self, _event):
        if self.drag is not None:
            self.dock.design.squash(self.drag[2])
            self.drag = None
            self.dock.redraw()
            self.dock.redraw()

    def deactivate(self):
        try:
            self.dock.tool_off()
        except (AttributeError, RuntimeError):          # the dock is already gone
            pass
        super().deactivate()


class PlanEditorDock(QgsDockWidget):
    saved = pyqtSignal(str, str)                 # path, alignment name
    to_section_editor = pyqtSignal(str, str)
    design_profile = pyqtSignal(str, str)        # path, alignment: open the Profile Viewer's Design tab

    def __init__(self, iface=None, parent=None):
        super().__init__("Plan Editor (Horizontal Alignment)", parent)
        self.setObjectName("LandXMLPlanEditor")
        self.iface = iface
        self.canvas = iface.mapCanvas() if iface is not None else None
        self.design = None
        self.tool = None
        self.saved_path = None
        self.saved_state = None
        self.selected = None
        self.bands = []
        self.markers = []
        self._filling = False
        self.design_crs = QgsCoordinateReferenceSystem()
        self.transformer = None
        self.layers = {}
        self._build()
        if self.canvas is not None:
            self.canvas.destinationCrsChanged.connect(self._canvas_crs_changed)

    def _build(self):
        body = QWidget()
        v = QVBoxLayout(body)
        row = QHBoxLayout()
        self.name_edit = QLineEdit("Design alignment")
        self.draw_button = QPushButton("Draw / edit on map")
        self.draw_button.setCheckable(True)
        self.draw_button.setToolTip("Click: add a PI at the end. Ctrl/Shift+click: insert into the nearest leg. Drag a PI "
                                    "or a curve handle (the square on the arc). Click a curve to select it. Right-click "
                                    "a PI, a curve or a leg: edit the curve, minimum radius, insert or delete.")
        self.draw_button.toggled.connect(self.set_tool)
        self.draw_button.setStyleSheet("QPushButton:checked { background-color: #2e7d32; color: white; }")
        for text, slot in (("From selected line", self.from_layer), ("From LandXML…", self.from_landxml),
                           ("Undo", lambda: self._history(True)), ("Redo", lambda: self._history(False)),
                           ("Save LandXML…", self.save)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        row.insertWidget(0, self.draw_button)
        row.insertWidget(0, self.name_edit)
        v.addLayout(row)
        row = QHBoxLayout()
        self.criteria_combo = QComboBox()
        for sid, name, _p in list_standards():
            self.criteria_combo.addItem(name, sid)
        self.criteria_combo.currentIndexChanged.connect(lambda _i: self.redraw())
        self.speed = QDoubleSpinBox()
        self.speed.setRange(10, 200)
        self.speed.setValue(80)
        self.speed.setSuffix(" design speed")
        self.speed.valueChanged.connect(lambda _v: self.redraw())
        self.emax = QDoubleSpinBox()
        self.emax.setRange(2, 12)
        self.emax.setValue(6)
        self.emax.setPrefix("emax ")
        self.emax.setSuffix(" %")
        self.emax.valueChanged.connect(lambda _v: self.redraw())
        self.radius = QDoubleSpinBox()
        self.radius.setRange(5, 100000)
        self.radius.setValue(300)
        self.radius.setPrefix("new curves R ")
        self.axis = QComboBox()
        self.axis.addItems(AXIS)
        self.crs_widget = QgsProjectionSelectionWidget()
        self.crs_widget.setOptionVisible(QgsProjectionSelectionWidget.CrsOption.CrsNotSet, True)
        self.crs_widget.setNotSetText("Design CRS (not set)")
        self.crs_widget.setToolTip("The projected CRS the alignment is designed and saved in (metres or feet). Taken "
                                   "from the file or chosen by you, never guessed. The map can be in any CRS: the "
                                   "design is drawn over it with a transformation.")
        self.crs_widget.crsChanged.connect(self._crs_chosen)
        self.dem = QgsMapLayerComboBox()
        self.dem.setFilters(QgsMapLayerProxyModel.Filter.RasterLayer if hasattr(QgsMapLayerProxyModel, "Filter")
                            else QgsMapLayerProxyModel.RasterLayer)
        try:
            self.dem.setAllowEmptyLayer(True, "No ground profile")    # the empty choice, named (not a blank row)
        except TypeError:
            self.dem.setAllowEmptyLayer(True)
        self.dem.setToolTip("Optional: a DEM sampled into a ground profile, so the Profile Viewer Design tab can start "
                            "from it")
        self.vunit = QComboBox()
        for text, unit in (("levels in metres", "meter"), ("levels in feet", "foot"),
                           ("levels in US survey feet", "USSurveyFoot")):
            self.vunit.addItem(text, unit)
        self.vunit.setToolTip("The unit of the ground DEM's values (and the levels written): declared in the saved "
                              "LandXML so the other tools need not ask. A DEM does not record it: choose it.")
        index = self.vunit.findData(QgsSettings().value(f"{SETTINGS}/vertical_unit", "meter"))
        self.vunit.setCurrentIndex(max(index, 0))
        for w in (self.criteria_combo, self.speed, self.emax, self.radius, self.crs_widget, self.axis, QLabel("Ground"),
                  self.dem, self.vunit):
            row.addWidget(w)
        v.addLayout(row)
        split = QSplitter(Qt.Orientation.Horizontal)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["PI", "X", "Y", "Radius", "Spiral in", "Spiral out", "Deflection"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.itemChanged.connect(self._table_edited)
        self.table.itemSelectionChanged.connect(self._row_selected)
        split.addWidget(self.table)
        right = QWidget()
        rv = QVBoxLayout(right)
        self.elements = QTableWidget(0, 5)
        self.elements.setHorizontalHeaderLabels(["Element", "From", "To", "Length", "Radius"])
        self.elements.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        rv.addWidget(self.elements, 2)
        self.checks = QListWidget()
        rv.addWidget(self.checks, 1)
        hand = QHBoxLayout()
        for text, slot, tip in (
                ("Design the profile →", self._to_viewer,
                 "Save the alignment (with a ground profile from the Ground DEM) and open it on the Profile Viewer's "
                 "Design tab, with a design profile started from the ground"),
                ("Design the sections →", self._to_editor, "Save the alignment and open it in the Corridor Section Editor")):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            hand.addWidget(b)
        rv.addLayout(hand)
        split.addWidget(right)
        v.addWidget(split, 1)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        v.addWidget(self.status)
        setup_dock(self, body, "plan_editor")

    # ------------------------------------------------------------------ CRS
    def _crs_chosen(self, crs):
        if crs.isValid() and crs.isGeographic():
            self.status.setText(f"{crs.authid()} is geographic (degrees): choose a projected CRS for the design.")
            self.crs_widget.blockSignals(True)
            self.crs_widget.setCrs(self.design_crs)
            self.crs_widget.blockSignals(False)
            return
        if self.design is not None and self.design_crs.isValid() and crs != self.design_crs:
            self.status.setText("The design already has coordinates in " + self.design_crs.authid() +
                                "; start a new design to change its CRS.")
            self.crs_widget.blockSignals(True)
            self.crs_widget.setCrs(self.design_crs)
            self.crs_widget.blockSignals(False)
            return
        self.set_design_crs(crs)

    def set_design_crs(self, crs):
        self.design_crs = QgsCoordinateReferenceSystem(crs)
        self.crs_widget.blockSignals(True)
        self.crs_widget.setCrs(self.design_crs)
        self.crs_widget.blockSignals(False)
        self.transformer = Transformer(self.design_crs, self.canvas) if self.canvas is not None else None
        self.redraw(table=False)

    def _canvas_crs_changed(self):
        if self.transformer is not None:
            self.transformer.refresh()
        self.redraw(table=False)

    def design_crs_ok(self, ask=False):
        """The design CRS is set; when not, a projected project CRS is used, else (ask=True) the user chooses one."""
        if self.design_crs.isValid():
            return True
        project_crs = self.canvas.mapSettings().destinationCrs() if self.canvas is not None else None
        if project_crs is not None and project_crs.isValid() and not project_crs.isGeographic():
            self.set_design_crs(project_crs)
            self.status.setText(f"Designing in the project CRS, {project_crs.authid()}.")
            return True
        if not ask:
            return False
        crs = ask_crs(self, "The map is in a geographic CRS (degrees). Choose the projected CRS to design in "
                            "(metres or feet), for example the UTM zone of the site. The design is drawn over "
                            "the map in its CRS.")
        if crs is None:
            self.status.setText("Choose a design CRS to start drawing.")
            return False
        self.set_design_crs(crs)
        return True

    def to_map(self, x, y):
        if self.transformer is None:
            return QgsPointXY(x, y)
        return self.transformer.to_map(x, y)

    def to_design(self, point):
        if self.transformer is None:
            return QgsPointXY(point.x(), point.y())
        return self.transformer.to_design(point)

    # ------------------------------------------------------------------ design
    def start(self, x, y):
        self.design = PlanDesign([[x, y]], [], self.name_edit.text() or "Design alignment")
        self.design.default_radius = self.radius.value()
        self.status.setText("Click the next point.")
        self.redraw()

    def _editing_on(self):
        """After a design is created or loaded, the map tool is on so PIs can be dragged at once."""
        if self.canvas is not None and not self.draw_button.isChecked():
            self.draw_button.setChecked(True)

    def edit(self, change):
        if self.design is None:
            return
        self.design.default_radius = self.radius.value()
        if len(self.design.pis) == 1:                   # the second point of a new design
            try:
                change()
            except (ValueError, IndexError):
                pass
            self.redraw()
            return
        message = ""
        try:
            change()
        except ValueError as error:
            message = str(error)
        self.redraw()
        if message:
            self.status.setText(message)

    def select_pi(self, index):
        """Select PI ``index`` (its table row and its curve on the map)."""
        self.selected = index
        if 0 <= index < self.table.rowCount():
            self.table.blockSignals(True)
            self.table.selectRow(index)
            self.table.scrollToItem(self.table.item(index, 0))
            self.table.blockSignals(False)
        d = self.design
        if d is not None and 0 < index < len(d.pis) - 1 and d.curves[index - 1]:
            c = d.curves[index - 1]
            self.status.setText(f"PI {index + 1}: radius {c['radius']:g}, spirals {c['spiral_in']:g} / {c['spiral_out']:g}, "
                                f"deflection {d.deflection(index):.3f}°. Right-click for its menu, or type in the table.")
        self.redraw(table=False)

    def _criteria(self):
        try:
            return load_criteria(self.criteria_combo.currentData())
        except (ValueError, TypeError):
            return None

    def min_radius(self):
        criteria = self._criteria()
        if criteria is None:
            return None
        try:
            return criteria.min_radius(self.speed.value(), self.emax.value())
        except (TypeError, ValueError):
            return None

    def context_menu(self, position, pi=None, where=None, point=None):
        """The right-click menu on the map: for a PI (or the curve at it), or a leg, or empty map."""
        from qgis.PyQt.QtWidgets import QMenu

        d = self.design
        if d is None:
            return
        menu = QMenu(self)
        if pi is None and where is not None and where[0] == "curve":
            pi = where[1]
        actions = {}
        if pi is not None:
            self.select_pi(pi)
            interior = 0 < pi < len(d.pis) - 1
            menu.addSection(f"PI {pi + 1}")
            if interior:
                actions[menu.addAction("Edit curve (radius, spirals)…")] = lambda: self.edit_curve(pi)
                rmin = self.min_radius()
                if rmin:
                    actions[menu.addAction(f"Minimum radius for {self.speed.value():g} ({rmin:.0f})")] = \
                        lambda: self.edit(lambda: d.set_curve(pi, radius=round(rmin + 0.5)))
            actions[menu.addAction("Delete PI")] = lambda: self.edit(lambda: d.delete(pi))
        elif where is not None and point is not None:
            menu.addSection(f"Leg to PI {where[1] + 1} at {where[2]:.1f}")
            actions[menu.addAction("Insert a PI here")] = \
                lambda: self.edit(lambda: d.add(point[0], point[1], where[1]))
        elif point is not None:
            actions[menu.addAction("Add a PI at the end here")] = lambda: self.edit(lambda: d.add(point[0], point[1]))
        chosen = menu.exec(position)
        if chosen in actions:
            actions[chosen]()

    def edit_curve(self, pi):
        """A dialog for the curve at interior PI ``pi``: radius and spiral lengths, with the standard's minimum."""
        from qgis.PyQt.QtWidgets import QDialog, QDialogButtonBox, QFormLayout

        d = self.design
        c = d.curves[pi - 1] or {"radius": self.radius.value(), "spiral_in": 0.0, "spiral_out": 0.0}
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Curve at PI {pi + 1}")
        form = QFormLayout(dialog)
        spins = {}
        for key, label, value in (("radius", "Radius", c["radius"]), ("spiral_in", "Spiral in (length)", c["spiral_in"]),
                                  ("spiral_out", "Spiral out (length)", c["spiral_out"])):
            spin = QDoubleSpinBox()
            spin.setRange(0.0 if key != "radius" else 1.0, 1e6)
            spin.setDecimals(2)
            spin.setValue(value or 0.0)
            spins[key] = spin
            form.addRow(label, spin)
        rmin = self.min_radius()
        criteria = self._criteria()
        if rmin:
            info = QLabel(f"Deflection {d.deflection(pi):.3f}°. Minimum radius {rmin:.0f} at {self.speed.value():g} and "
                          f"emax {self.emax.value():g} % ({criteria.name if criteria else ''}).")
            info.setWordWrap(True)
            form.addRow(info)
            use = QPushButton("Use the minimum radius")
            use.clicked.connect(lambda: spins["radius"].setValue(round(rmin + 0.5)))
            form.addRow(use)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec():
            values = {k: s.value() for k, s in spins.items()}
            self.edit(lambda: d.set_curve(pi, **values))

    def _history(self, undo):
        if self.design is not None and (self.design.undo() if undo else self.design.redo()):
            self.redraw()

    def from_layer(self):
        layer = self.iface.activeLayer() if self.iface else None
        if layer is None or not hasattr(layer, "selectedFeatures") or layer.geometryType() != Qgis.GeometryType.Line:
            self.status.setText("Select one line feature in the active layer.")
            return
        features = layer.selectedFeatures()
        if len(features) != 1:
            self.status.setText("Select exactly one line feature.")
            return
        geom = QgsGeometry(features[0].geometry())
        if not self.design_crs.isValid():
            if layer.crs().isValid() and not layer.crs().isGeographic():
                self.set_design_crs(layer.crs())
            elif not self.design_crs_ok(ask=True):
                return
        if layer.crs().isValid() and layer.crs() != self.design_crs:
            from qgis.core import QgsCoordinateTransform
            geom.transform(QgsCoordinateTransform(layer.crs(), self.design_crs, QgsProject.instance()))
        line = geom.asMultiPolyline()[0] if geom.isMultipart() else geom.asPolyline()
        self.design = PlanDesign.from_polyline([(p.x(), p.y()) for p in line], self.radius.value(),
                                               self.name_edit.text() or "Design alignment")
        self.saved_path = None
        self.redraw(zoom=True)
        self._editing_on()

    def from_landxml(self):
        """Start from an alignment, or from a feature line or breakline (Civil 3D PlanFeatures, OpenRoads breaklines):
        the line's vertices become the PIs and its levels the design profile."""
        from ..landxml.features import read_line_features
        from ..landxml.geometry import read_alignments
        from ..landxml.parser import load_document

        path, _ = QFileDialog.getOpenFileName(self, "LandXML alignment or feature lines",
                                              QgsSettings().value(f"{SETTINGS}/folder", ""), "LandXML (*.xml *.landxml)")
        if not path:
            return
        QgsSettings().setValue(f"{SETTINGS}/folder", os.path.dirname(path))
        try:
            records, _bad = read_alignments(path, 2.0)
        except ValueError:                                   # no alignments: feature lines only
            records = []
        lines, _warn = read_line_features(load_document(path).root)
        lines = [f for f in lines if len(f.points) >= 2]
        if not records and not lines:
            self.status.setText("No alignments, feature lines or breaklines in that file.")
            return
        note = ""
        if not records:
            note = (f"This file has no alignments; it holds {len(lines)} feature lines or breaklines (for example a "
                    "corridor or Road Furniture Designer export). Pick one to start from, or open the file that has "
                    "the alignment.")
        groups = [("Alignments", [(r["name"], ("a", k)) for k, r in enumerate(records)]),
                  ("Feature lines and breaklines",
                   [(f"{f.name or 'unnamed'}  [{f.kind}, {len(f.points)} points]", ("f", k)) for k, f in enumerate(lines)])]
        key = pick(self, "Start from", groups, note)
        if key is None:
            return
        axis, ok = QInputDialog.getItem(self, "Axis order", "The file stores coordinates", AXIS[1:], 0, False)
        if not ok:
            return
        swap = axis == AXIS[1]
        if key[0] == "a":
            record = records[key[1]]
            segments = []
            for seg in record["segments"]:
                seg = dict(seg)
                if swap:
                    seg["points"] = [(p[1], p[0]) for p in seg["points"]]
                segments.append(seg)
            xs = [p[0] for seg in segments for p in seg["points"]]
            ys = [p[1] for seg in segments for p in seg["points"]]
            name = record["name"]
        else:
            from ..landxml.plan_design import simplify

            feature = lines[key[1]]
            pts = [((p[1], p[0]) if swap else (p[0], p[1])) + ((p[2],) if len(p) > 2 else ()) for p in feature.points]
            pts = simplify(pts, 0.25)
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            name = feature.name or "Feature line"
        if not self._crs_for_file(path, xs, ys):
            return
        if key[0] == "a":
            self.design = PlanDesign.from_segments(segments, name, float(record.get("sta_start") or 0.0))
            self.design.levels = None
        else:
            self.design = PlanDesign.from_polyline([p[:2] for p in pts], self.radius.value(), name)
            self.design.levels = [p for p in pts if len(p) == 3] or None
        self.name_edit.setText(name)
        self.saved_path = None
        self.redraw(zoom=True)
        self._editing_on()

    def _crs_for_file(self, path, xs, ys):
        """The design CRS for a file's coordinates: the declared EPSG code when it fits the coordinates, else asked."""
        code = declared_epsg(path)
        declared = QgsCoordinateReferenceSystem(f"EPSG:{code}") if code else None
        if declared is not None and declared.isValid() and crs_fits(declared, xs, ys) and not declared.isGeographic():
            self.design = None
            self.set_design_crs(declared)
            self.status.setText(f"The file declares {declared.authid()}; designing in it.")
            return True
        if declared is not None and declared.isValid():
            message = (f"The file declares {declared.authid()}, which does not fit its coordinates "
                       f"(for example {xs[0]:.1f}, {ys[0]:.1f}). Choose the CRS the coordinates are in.")
        else:
            message = "The file does not declare its coordinate system. Choose the CRS its coordinates are in."
        crs = ask_crs(self, message, self.design_crs if self.design_crs.isValid() else None)
        if crs is None:
            self.status.setText("No design CRS chosen; nothing loaded.")
            return False
        self.design = None
        self.set_design_crs(crs)
        return True

    # ------------------------------------------------------------------ drawing
    def handles(self):
        """{PI index: the alignment point nearest to the PI} - the middle of its curve, dragged to change the radius."""
        out = {}
        d = self.design
        if d is None or d.alignment is None:
            return out
        pts = d.alignment.points(max(d.alignment.length / 4000, 0.5))
        for i, c in enumerate(d.curves, start=1):
            if not c or abs(d.deflection(i)) < 1e-6:
                continue
            px, py = d.pis[i]
            x, y, _s = min(pts, key=lambda p: (p[0] - px) ** 2 + (p[1] - py) ** 2)
            out[i] = (x, y)
        return out

    def redraw(self, table=True, zoom=False):
        if self.canvas is None:
            if table:
                self._fill_tables()
            return
        for band in self.bands:
            self.canvas.scene().removeItem(band)
        for m in self.markers:
            self.canvas.scene().removeItem(m)
        self.bands, self.markers = [], []
        d = self.design
        if d is None:
            return
        legs = QgsRubberBand(self.canvas, QgsWkbTypes.GeometryType.LineGeometry)
        legs.setColor(QColor(120, 120, 120, 180))
        legs.setLineStyle(Qt.PenStyle.DashLine)
        legs.setWidth(1)
        for x, y in d.pis:
            legs.addPoint(self.to_map(x, y))
        self.bands.append(legs)
        if d.alignment is not None:
            line = QgsRubberBand(self.canvas, QgsWkbTypes.GeometryType.LineGeometry)
            line.setColor(QColor("#1565c0"))
            line.setWidth(3)
            for x, y, _s in d.alignment.points(max(d.alignment.length / 2000, 1.0)):
                line.addPoint(self.to_map(x, y))
            self.bands.append(line)
        for i, (x, y) in enumerate(d.pis):
            m = QgsVertexMarker(self.canvas)
            m.setCenter(self.to_map(x, y))
            m.setIconType(QgsVertexMarker.IconType.ICON_CIRCLE)
            m.setColor(QColor("#d81b60"))
            m.setIconSize(10)
            m.setPenWidth(2)
            self.markers.append(m)
        for _i, (x, y) in self.handles().items():
            m = QgsVertexMarker(self.canvas)
            m.setCenter(self.to_map(x, y))
            m.setIconType(QgsVertexMarker.IconType.ICON_BOX)
            m.setColor(QColor("#1565c0"))
            m.setIconSize(9)
            self.markers.append(m)
        selected = getattr(self, "selected", None)
        if selected is not None and d.alignment is not None:
            span = next(((a, b) for i, a, b in d.curve_spans() if i == selected), None)
            if span is not None:
                band = QgsRubberBand(self.canvas, QgsWkbTypes.GeometryType.LineGeometry)
                band.setColor(QColor(255, 143, 0, 170))
                band.setWidth(8)
                for x, y, st in d.alignment.points(max((span[1] - span[0]) / 60.0, 0.2)):
                    if span[0] - 1e-6 <= st <= span[1] + 1e-6:
                        band.addPoint(self.to_map(x, y))
                self.bands.append(band)
        if zoom and d.alignment is not None:
            pts = [self.to_map(p[0], p[1]) for p in d.alignment.points(10.0)]
            xs, ys = [p.x() for p in pts], [p.y() for p in pts]
            from qgis.core import QgsRectangle
            box = QgsRectangle(min(xs), min(ys), max(xs), max(ys))
            self.canvas.setExtent(box.buffered(max(box.width(), box.height()) * 0.05 or 50))
            self.canvas.refresh()
        if table:
            self._fill_tables()
            self.sync_layers()

    # ------------------------------------------------------------------ map layers
    def _layer(self, key, geometry, fields):
        """A memory layer of the design (kept in the project, re-created if removed), in the design CRS."""
        from qgis.PyQt.QtCore import QMetaType

        project = QgsProject.instance()
        layer = project.mapLayer(self.layers.get(key, ""))
        if layer is not None:
            return layer
        name = f"{self.design.name} – {'elements' if key == 'line' else 'PIs'}"
        layer = QgsVectorLayer(f"{geometry}?crs={self.design_crs.authid()}", name, "memory")
        types = {"s": QMetaType.Type.QString, "d": QMetaType.Type.Double, "i": QMetaType.Type.Int}
        layer.dataProvider().addAttributes([QgsField(n, types[t]) for n, t in fields])
        layer.updateFields()
        layer.setCustomProperty("landxml_plan_editor", key)
        root = project.layerTreeRoot()
        group = root.findGroup("Plan Editor") or root.insertGroup(0, "Plan Editor")
        project.addMapLayer(layer, False)
        group.addLayer(layer)
        if key == "line":
            symbol = layer.renderer().symbol()
            symbol.setColor(QColor("#1565c0"))
            symbol.setWidth(0.6)
        else:
            symbol = layer.renderer().symbol()
            symbol.setColor(QColor("#d81b60"))
        self.layers[key] = layer.id()
        return layer

    def sync_layers(self):
        """Alignment elements and PIs as map layers, updated after each edit (not during a drag)."""
        d = self.design
        if d is None or self.iface is None or not self.design_crs.isValid() or not hasattr(self.iface, "mainWindow"):
            return
        try:
            line = self._layer("line", "LineString", [("alignment", "s"), ("element", "s"), ("sta_from", "d"),
                                                      ("sta_to", "d"), ("length", "d"), ("radius", "d")])
            pis = self._layer("pi", "Point", [("alignment", "s"), ("pi", "i"), ("radius", "d"), ("spiral_in", "d"),
                                               ("spiral_out", "d"), ("deflection", "d")])
        except RuntimeError:
            return
        for layer in (line, pis):
            layer.dataProvider().truncate()
        feats = []
        if d.alignment is not None:
            pts = d.alignment.points(max(d.alignment.length / 4000, 0.5))
            for e in d.elements():
                part = [QgsPointXY(x, y) for x, y, st in pts if e["start"] - 1e-6 <= st <= e["end"] + 1e-6]
                if len(part) < 2:
                    continue
                f = QgsFeature(line.fields())
                f.setGeometry(QgsGeometry.fromPolylineXY(part))
                f.setAttributes([d.name, e["kind"], e["start"], e["end"], e["length"], e["radius"] or None])
                feats.append(f)
        line.dataProvider().addFeatures(feats)
        feats = []
        for i, (x, y) in enumerate(d.pis):
            c = d.curves[i - 1] if 0 < i < len(d.pis) - 1 else None
            f = QgsFeature(pis.fields())
            f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(x, y)))
            f.setAttributes([d.name, i + 1, c["radius"] if c else None, c["spiral_in"] if c else None,
                             c["spiral_out"] if c else None, d.deflection(i) if c else None])
            feats.append(f)
        pis.dataProvider().addFeatures(feats)
        for layer in (line, pis):
            layer.updateExtents()
            layer.triggerRepaint()

    def _fill_tables(self):
        d = self.design
        self._filling = True
        self.table.setRowCount(0)
        if d is not None:
            for i, (x, y) in enumerate(d.pis):
                self.table.insertRow(i)
                c = d.curves[i - 1] if 0 < i < len(d.pis) - 1 else None
                values = [str(i + 1), f"{x:.3f}", f"{y:.3f}", f"{c['radius']:g}" if c else "", f"{c['spiral_in']:g}" if c else "",
                          f"{c['spiral_out']:g}" if c else "",
                          f"{d.deflection(i):.3f}°" if 0 < i < len(d.pis) - 1 else ""]
                for col, text in enumerate(values):
                    item = QTableWidgetItem(text)
                    if col in (0, 6) or (col >= 3 and c is None):
                        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    self.table.setItem(i, col, item)
        self._filling = False
        self.elements.setRowCount(0)
        self.checks.clear()
        if d is None:
            return
        for k, e in enumerate(d.elements()):
            self.elements.insertRow(k)
            for col, text in enumerate((e["kind"], f"{e['start']:.3f}", f"{e['end']:.3f}", f"{e['length']:.3f}",
                                        f"{e['radius']:g}" if e["radius"] else "")):
                self.elements.setItem(k, col, QTableWidgetItem(text))
        if d.error:
            self.checks.addItem(d.error)
        try:
            criteria = load_criteria(self.criteria_combo.currentData())
        except ValueError:
            criteria = None
        for _level, message, ref in d.checks(criteria, self.speed.value(), self.emax.value()):
            self.checks.addItem(f"{message} ({ref}) - advisory")
        if d.alignment is not None:
            self.status.setText(f"{len(d.pis)} PIs, length {d.alignment.length:.3f}")

    def _row_selected(self):
        rows = {i.row() for i in self.table.selectedIndexes()}
        if len(rows) == 1 and self.design is not None and not self._filling:
            self.selected = rows.pop()
            self.redraw(table=False)

    def _table_edited(self, item):
        if self._filling or self.design is None:
            return
        row, col = item.row(), item.column()
        try:
            value = float(item.text())
        except ValueError:
            self.redraw()
            return
        d = self.design
        if col in (1, 2):
            x, y = d.pis[row]
            self.edit(lambda: d.move(row, value if col == 1 else x, value if col == 2 else y))
        elif col in (3, 4, 5):
            key = {3: "radius", 4: "spiral_in", 5: "spiral_out"}[col]
            self.edit(lambda: d.set_curve(row, **{key: value}))

    # ------------------------------------------------------------------ tool and save
    def set_tool(self, on):
        if self.canvas is None:
            return
        if on:
            if self.design is None and not self.design_crs_ok(ask=True):
                self.draw_button.blockSignals(True)
                self.draw_button.setChecked(False)
                self.draw_button.blockSignals(False)
                return
            self.tool = PlanEditTool(self)
            self.canvas.setMapTool(self.tool)
            self.status.setText("Editing on the map: click to add a PI at the end, Ctrl/Shift+click a leg to insert one, "
                                "drag a PI or a curve's square handle, click a curve to select it, right-click a PI, "
                                "curve or leg for its menu.")
        elif self.tool is not None:
            self.canvas.unsetMapTool(self.tool)
            self.tool = None

    def tool_off(self):
        self.draw_button.blockSignals(True)
        self.draw_button.setChecked(False)
        self.draw_button.blockSignals(False)

    def save(self, path=None):
        d = self.design
        if d is None or d.alignment is None:
            self.status.setText("Nothing to save: the design does not fit." if d else "Draw an alignment first.")
            return None
        if self.axis.currentIndex() == 0:
            self.status.setText("Choose the axis order to write (Civil 3D writes northing first).")
            return None
        if not path:
            path, _ = QFileDialog.getSaveFileName(self, "Save alignment", QgsSettings().value(f"{SETTINGS}/folder", ""),
                                                  "LandXML (*.xml)")
            if not path:
                return None
        QgsSettings().setValue(f"{SETTINGS}/folder", os.path.dirname(path))
        d.name = self.name_edit.text() or d.name
        d.refit()
        if not self.design_crs.isValid():
            self.status.setText("Set the design CRS first.")
            return None
        crs = self.design_crs
        unit = "meter"
        if crs is not None and crs.mapUnits() in UNITS:
            unit = UNITS[crs.mapUnits()]
        epsg = None
        if crs is not None and crs.authid().upper().startswith("EPSG:"):
            epsg = int(crs.authid().split(":")[1])
        profiles = []
        layer = self.dem.currentLayer()
        if layer is not None:
            provider = layer.dataProvider()
            pts = d.alignment.points(10.0)
            ground = []
            to_layer = None                      # design CRS → the DEM's CRS (with or without a map canvas)
            if layer.crs().isValid() and layer.crs() != crs:
                to_layer = QgsCoordinateTransform(crs, layer.crs(), QgsProject.instance())
            for x, y, s in pts:
                point = to_layer.transform(QgsPointXY(x, y)) if to_layer is not None else QgsPointXY(x, y)
                value, ok = provider.sample(point, 1)
                if ok and value is not None and math.isfinite(value):
                    ground.append((s, float(value)))
            if len(ground) >= 2:
                profiles.append(GroundProfile(f"{d.name} ground ({layer.name()})", ground))
            else:
                self.status.setText(f"The DEM '{layer.name()}' does not cover the alignment: no ground profile written.")
        if getattr(d, "levels", None) and len(d.levels) == len(d.pis):
            from ..landxml.plan_design import profile_from_points

            try:
                profiles.insert(0, profile_from_points(d.alignment, d.levels, 0.0, f"{d.name} FRL"))
            except ValueError as error:
                self.status.setText(f"Design profile from the feature line not written: {error}")
        d.alignment.design_speed = self.speed.value() or None       # the design speed the plan was checked at
        vertical = self.vunit.currentData() if profiles else None
        from ..landxml.writer import UNITS as WRITER_UNITS

        if vertical and WRITER_UNITS.get(vertical, ("",))[0] != WRITER_UNITS[unit][0]:
            self.status.setText(f"The levels are in {self.vunit.currentText()[10:]} but the design CRS is in {unit}: choose "
                                f"matching units.")
            return None
        QgsSettings().setValue(f"{SETTINGS}/vertical_unit", self.vunit.currentData())
        write_landxml(path, [(d.alignment, profiles)], linear_unit=unit, epsg=epsg,
                      northing_first=self.axis.currentIndex() == 1, vertical_unit=vertical)
        self.saved_path = path
        self.saved_state = d.state()
        self.status.setText(f"Saved {path}")
        self.saved.emit(path, d.name)
        return path

    def _saved_now(self):
        """The saved file, saved again first when the design changed since (into the same file)."""
        if self.design is None:
            return None
        if self.saved_path and self.saved_state == self.design.state() and self.design.name == self.name_edit.text():
            return self.saved_path
        return self.save(self.saved_path)

    def _to_viewer(self):
        path = self._saved_now()
        if path:
            self.design_profile.emit(path, self.design.name)

    def _to_editor(self):
        path = self._saved_now()
        if path:
            self.to_section_editor.emit(path, self.design.name)

    def cleanup(self):
        self.set_tool(False)
        if self.canvas is not None:
            for band in self.bands:
                self.canvas.scene().removeItem(band)
            for m in self.markers:
                self.canvas.scene().removeItem(m)
        self.bands, self.markers = [], []


__all__ = ["PlanEditorDock", "PlanEditTool"]
