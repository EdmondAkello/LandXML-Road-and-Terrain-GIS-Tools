"""Export 3D Scene and Viewer (Roads and Terrain): any LandXML surfaces, DEM rasters, contours and linework in an area."""

from __future__ import annotations

import math
import os

import numpy as np
from qgis.core import (
    QgsCoordinateTransform,
    QgsFeatureRequest,
    QgsGeometry,
    QgsPointXY,
    QgsProcessing,
    QgsProcessingContext,
    QgsProcessingException,
    QgsProcessingOutputFile,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterEnum,
    QgsProcessingParameterExtent,
    QgsProcessingParameterFeatureSource,
    QgsProcessingParameterFile,
    QgsProcessingParameterFolderDestination,
    QgsProcessingParameterMultipleLayers,
    QgsProcessingParameterNumber,
    QgsProcessingParameterString,
    QgsProject,
    QgsRectangle,
    QgsWkbTypes,
)

from .compat import mark_advanced
from .core import read_tin, transform_vertices
from .grading_algorithm import HORIZONTAL_UNITS
from .landxml import surface_style as ss
from .landxml.catalog import match_name, read_catalog
from .landxml.grading import _inside_many
from .landxml.plan_features import level_lines
from .landxml.quantity_units import LINEAR_UNITS, quantity_units
from .landxml.reports import station_label
from .landxml.scene import SceneWriter, extrude, ground_drive_path, parse_views, station_offset, water_mesh
from .landxml.scene_viewer import PHONE_TARGET, PHONE_TRIANGLES, write_viewer
from .landxml.tin_overlay import TinIndex, sample_tin
from .landxml import vegetation as veg
from .landxml.setup_summary import setup_summary
from .landxml import water as wtr
from .params import number_param
from .processing_widgets import name_param, names_param, style_param, surfaces_param
from .processing_common import coordinate_choices
from .project_settings import ProjectSettingsAlgorithm
from .road_features import _alignment_parts, _param_coordinates, centerlines_3d, merge_parts

GROUP = "7. Reports and sheets"
AUTO_MARGIN = 20.0       # surrounding terrain beyond a generated road's batter search (output units)
AUTO_CORRIDOR = 60.0     # Auto width either side of a scene-area alignment that is not a generated road
DEFAULT_VIEWS = "sw: -0.6, -0.8, 0.55; se: 0.8, -0.5, 0.6"
GROUP_ID = "reports"
# ground left under a design's edge is set this far below it (file units) rather than level with it, so the
# viewer never draws the two in the same place (which showed as dark triangles flickering on the road)
GROUND_CLEARANCE = 0.02


def structure_layer(tag):
    """The scene surface id of a group of generated structures ('Bridge deck' -> 'structures_bridge_deck')."""
    return "structures" if tag == "Structures (concept)" else "structures_" + tag.lower().replace(" ", "_")


BRIDGE_LAYERS = tuple(structure_layer(t) for t in ("Bridge deck", "Piers and abutments", "Pile caps"))
SURFACE_COLOURS = ["#cfd8c4", "#b8c7d9", "#d9c7b8", "#c4d8d3", "#d8d0c4"]
VERTICAL_UNITS = [("As declared in the file", None), ("Metre", "meter"), ("International foot", "foot"),
                  ("US survey foot", "USSurveyFoot")]


def parse_surface_list(text):
    """'EG = plain #cfd8c4; FG = depth over EG; Datum' → [(name, style text, existing name or '')]."""
    out = []
    for part in (text or "").split(";"):
        if not part.strip():
            continue
        name, _, style = part.partition("=")
        style = style.strip()
        over = ""
        if " over " in f" {style} ":
            style, _, over = style.partition(" over ")
        out.append((name.strip(), style.strip(), over.strip()))
    return out


def parse_intervals(text):
    """'EG = 1; FG = 0.5' → {'EG': 1.0, 'FG': 0.5}; a bare number applies to every surface ('*')."""
    out = {}
    for part in (text or "").split(";"):
        if not part.strip():
            continue
        name, sep, value = part.rpartition("=")
        try:
            out[name.strip() if sep else "*"] = float(value)
        except ValueError as exc:
            raise QgsProcessingException(f"A contour interval is 'surface = interval': {part.strip()}") from exc
    return out


def _inverse_box(box, method, params):
    """Stored-coordinate box of an output-coordinate box, for the simple interpretations (else None)."""
    x0, y0, x1, y1 = box
    dx, dy = float(params.get("dx", 0.0)), float(params.get("dy", 0.0))
    if method == "stored":
        return box
    if method == "swap":
        return (y0, x0, y1, x1)
    if method == "offset":
        return (x0 - dx, y0 - dy, x1 - dx, y1 - dy)
    if method == "swap_offset":
        return (y0 - dy, x0 - dx, y1 - dy, x1 - dx)
    return None



class _OutsideArea(QgsProcessingException):
    """A synthetic road with no part inside the scene area."""

class Area:
    """The area to render, in output coordinates: a box, optionally with polygon rings."""

    def __init__(self, box, rings=()):
        self.box = box
        self.rings = [np.asarray(r, float)[:, :2] for r in rings]

    def keep_faces(self, xyz, faces):
        centres = xyz[faces, :2].mean(axis=1)
        x0, y0, x1, y1 = self.box
        keep = (centres[:, 0] >= x0) & (centres[:, 0] <= x1) & (centres[:, 1] >= y0) & (centres[:, 1] <= y1)
        if self.rings and keep.any():
            inside = np.zeros(len(faces), bool)
            for ring in self.rings:
                inside[keep] ^= _inside_many(centres[keep], ring)
            keep &= inside
        return keep

    def keep_points(self, points):
        x0, y0, x1, y1 = self.box
        keep = (points[:, 0] >= x0) & (points[:, 0] <= x1) & (points[:, 1] >= y0) & (points[:, 1] <= y1)
        if self.rings and keep.any():
            inside = np.zeros(len(points), bool)
            for ring in self.rings:
                inside[keep] ^= _inside_many(points[keep, :2], ring)
            keep &= inside
        return keep


def _compact(xyz, faces):
    used = np.unique(faces)
    remap = np.full(len(xyz), -1, np.int64)
    remap[used] = np.arange(len(used))
    return xyz[used], remap[faces], used


def refine_near(xyz, faces, footprint, target, rounds=5):
    """Split ground triangles that touch ``footprint`` (a TIN) until their edges are at most ``target`` long,
    so a coarse DEM can be cut cleanly along a narrow road; the ground keeps its shape."""
    from .landxml.structures import refine

    return refine(np.asarray(xyz, float), np.asarray(faces, np.int64), footprint, target, rounds)


def edge_refinement_cap(budget, meshes, index, current):
    """Most triangles the ground mesh ``index`` may reach through edge refinement while the scene stays within the
    triangle ``budget``. A twentieth of the budget is always allowed, so cut edges stay clean even when the
    unrefined scene already fills the budget. ``None`` (no cap) without a budget."""
    if not budget:
        return None
    others = sum(len(m[4]) for k, m in enumerate(meshes) if k != index)
    return max(budget - others, current) + budget // 20


def refine_edges(xyz, faces, footprint, target=None, max_faces=None):
    """Split ground triangles that cross the edge of ``footprint`` (a design TIN) down to ``target``
    (default: half a metre or a 64th of the ground's typical triangle, whichever is larger), stopping short of
    ``max_faces`` triangles."""
    from .landxml.structures import refine

    xyz, faces = np.asarray(xyz, float), np.asarray(faces, np.int64)
    if not len(faces):
        return xyz, faces
    if target is None:
        tri = xyz[faces[: min(len(faces), 20000)]]
        typical = float(np.median(np.linalg.norm(tri[:, 1, :2] - tri[:, 0, :2], axis=1)))
        target = max(0.5, typical / 64.0)
    return refine(xyz, faces, footprint, target, rounds=7, boundary=True, max_faces=max_faces)


def _runs_inside(points, area):
    """Parts of a polyline inside the area (split where it leaves)."""
    inside = area.keep_points(points)
    out = []
    for run in np.split(np.arange(len(points)), np.flatnonzero(np.diff(inside.astype(int))) + 1):
        if inside[run[0]] and len(run) > 1:
            out.append(points[run])
    return out


def _densify(points, step):
    out = [points[0]]
    for a, b in zip(points[:-1], points[1:]):
        n = int(math.ceil(math.hypot(*(b[:2] - a[:2])) / step)) if step > 0 else 1
        for k in range(1, max(n, 1) + 1):
            out.append(a + (b - a) * k / max(n, 1))
    return np.asarray(out)


def _coverage_message(layer, crs, area):
    """Why a raster misses the scene area, with the extents, and a hint when swapped LandXML axes would fit."""
    extent = layer.extent()
    if layer.crs() != crs:
        extent = QgsCoordinateTransform(layer.crs(), crs, QgsProject.instance()).transformBoundingBox(extent)
    x0, y0, x1, y1 = area.box[:4]
    text = (f"Raster '{layer.name()}' does not cover the scene area. In the output CRS the area is "
            f"X {x0:,.0f}–{x1:,.0f}, Y {y0:,.0f}–{y1:,.0f}; the raster covers X {extent.xMinimum():,.0f}–"
            f"{extent.xMaximum():,.0f}, Y {extent.yMinimum():,.0f}–{extent.yMaximum():,.0f}.")
    swapped = QgsRectangle(y0, x0, y1, x1)
    if swapped.intersects(extent):
        text += (" With the LandXML's X and Y swapped the area would fall on the raster: choose Coordinate "
                 "interpretation 'Swap X / Y' (Civil 3D and OpenRoads usually store northing first).")
    else:
        text += " Check the raster's CRS and the scene's output CRS, or choose a raster that covers the design."
    return text


def raster_mesh(layer, crs, area, budget, feedback, vertical_unit=None, raster_unit=None):
    """(xyz, faces) of a single-band DEM raster in the output CRS, inside the area, thinned to ``budget`` triangles."""
    from osgeo import gdal, osr

    source = layer.source().split("|")[0]
    dataset = gdal.Open(source)
    if dataset is None:
        raise QgsProcessingException(f"Could not open raster '{layer.name()}'.")
    band = dataset.GetRasterBand(1)
    nodata = band.GetNoDataValue()
    declared = band.GetUnitType().strip().lower()
    aliases = {"m": "meter", "metres": "meter", "meters": "meter", "ft": "foot", "feet": "foot",
               "us_survey_foot": "ussurveyfoot", "ftus": "ussurveyfoot", "us survey foot": "ussurveyfoot"}
    source_unit = aliases.get(declared, declared) if declared else raster_unit
    if source_unit not in LINEAR_UNITS and (source_unit or "").lower() not in LINEAR_UNITS:
        raise QgsProcessingException(f"Raster '{layer.name()}' has unknown elevation units; choose Raster elevation unit explicitly.")
    if not vertical_unit or vertical_unit.lower() not in LINEAR_UNITS:
        raise QgsProcessingException("Choose the scene's vertical (elevation) unit explicitly.")
    elevation_factor = LINEAR_UNITS[source_unit.lower()][0] / LINEAR_UNITS[vertical_unit.lower()][0]
    gt = dataset.GetGeoTransform()
    if gt[2] or gt[4]:
        raise QgsProcessingException(f"Raster '{layer.name()}' is rotated; warp it to a north-up grid first.")
    to_raster = QgsCoordinateTransform(crs, layer.crs(), QgsProject.instance())
    box = to_raster.transformBoundingBox(QgsRectangle(*area.box[:2], *area.box[2:])) if layer.crs() != crs else \
        QgsRectangle(*area.box[:2], *area.box[2:])
    c0 = max(int((box.xMinimum() - gt[0]) / gt[1]) - 1, 0)
    c1 = min(int((box.xMaximum() - gt[0]) / gt[1]) + 2, dataset.RasterXSize)
    r0 = max(int((box.yMaximum() - gt[3]) / gt[5]) - 1, 0)
    r1 = min(int((box.yMinimum() - gt[3]) / gt[5]) + 2, dataset.RasterYSize)
    if c1 - c0 < 2 or r1 - r0 < 2:
        raise QgsProcessingException(_coverage_message(layer, crs, area))
    cells = (c1 - c0) * (r1 - r0)
    stride = max(1, int(math.ceil(math.sqrt(2 * cells / max(budget, 1000)))))
    if stride > 1:
        feedback.pushInfo(f"{layer.name()}: every {stride}th cell is used to stay within the triangle budget.")
    columns = np.arange(c0, c1, stride)
    rows = np.arange(r0, r1, stride)
    data = band.ReadAsArray(int(c0), int(r0), int(c1 - c0), int(r1 - r0)).astype(float)[::stride, ::stride]
    valid = np.isfinite(data)
    if nodata is not None:
        valid &= data != nodata
    X = gt[0] + (columns + 0.5) * gt[1]
    Y = gt[3] + (rows + 0.5) * gt[5]
    gx, gy = np.meshgrid(X, Y)
    xyz = np.column_stack([gx.ravel(), gy.ravel(), data.ravel() * elevation_factor])
    if layer.crs() != crs:
        source_srs, target_srs = osr.SpatialReference(), osr.SpatialReference()
        source_srs.ImportFromWkt(layer.crs().toWkt())
        target_srs.ImportFromWkt(crs.toWkt())
        for srs in (source_srs, target_srs):
            srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        moved = np.asarray(osr.CoordinateTransformation(source_srs, target_srs).TransformPoints(xyz[:, :2].tolist()))
        xyz[:, :2] = moved[:, :2]
    n_rows, n_cols = data.shape
    index = np.arange(n_rows * n_cols).reshape(n_rows, n_cols)
    a, b = index[:-1, :-1].ravel(), index[:-1, 1:].ravel()
    c, d = index[1:, :-1].ravel(), index[1:, 1:].ravel()
    faces = np.concatenate([np.column_stack([a, c, b]), np.column_stack([b, c, d])])
    ok = valid.ravel()
    faces = faces[ok[faces].all(axis=1)]
    faces = faces[area.keep_faces(xyz, faces)]
    if not len(faces):
        raise QgsProcessingException(f"Raster '{layer.name()}' has no data in the area.")
    xyz, faces, _used = _compact(xyz, faces)
    return xyz, faces


class Scene3DAlgorithm(ProjectSettingsAlgorithm):
    def createInstance(self):
        return Scene3DAlgorithm()

    def name(self):
        return "landxml_3d_scene"

    def displayName(self):
        return "Export 3D Scene and Viewer (Roads and Terrain)"

    def group(self):
        return GROUP

    def groupId(self):
        return GROUP_ID

    def shortHelpString(self):
        return (
            "Builds a 3D scene of an area from LandXML surfaces, DEM rasters and linework, and writes it as an "
            "interactive viewer (viewer.html: opens offline in any current browser, nothing to install) with "
            "scene.json and PLY meshes for other renderers.\n\n"
            "Scene area: a map extent, a polygon layer, or an alignment and a terrain width each side (0 = Auto). "
            "This only limits what is shown; it never generates a road. Without one, the chosen surfaces' extent is "
            "used, or a strip along the generated roads.\n"
            "Surfaces: 'name = style; name = style', for example 'EG = plain #cfd8c4; FG = slope' or "
            "'FG = depth over EG' (cut and fill against another surface). Styles: elevation, slope, depth, aspect, "
            "'attribute: breaks | colours', 'elevation: equal 9 | terrain' or 'plain #rrggbb'.\n"
            "Contours: 'EG = 1; FG = 0.5' or one interval for every surface; every fifth is an index contour.\n"
            "Rasters: single-band DEMs, thinned to stay within the triangle budget.\n"
            "Linework: alignments (3D where a profile covers them, otherwise draped), station labels, LandXML "
            "feature lines and breaklines, and any QGIS line or polygon layers (their own Z, or draped on the first "
            "surface). A road style ('TOP = road: 7, 1.5, 2') is painted as a finished road and cuts the ground under it.\n"
            "Feasibility road: already have a proposed terrain? Add it under surfaces. Otherwise tick 'Generate a "
            "feasibility road' and choose alignments with a profile; a concept road is built "
            "on the profile (widths, crossfalls and slopes under Advanced) with side slopes run out to the chosen ground "
            "(surfaces or DEMs; the first wins). Structures come from a CSV schedule or typed entries such as "
            "'1+250 = box 3 x 2.0 x 2.0; 1+840 = pipe 2 x 0.9, skew 15; 1+364-2+293 = bridge, spans 7'. DEMs can be "
            "shifted or fitted to the alignment's surveyed ground profile.\n"
            "Views: 'name: dx, dy, dz; ...' (direction from the area towards the camera). Coordinates are in the "
            "output CRS relative to the scene origin.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFile("INPUT", "LandXML file (optional)", extension="xml", optional=True))
        self.addParameter(surfaces_param("SURFACES", "LandXML surfaces and styles"))
        self.addParameter(QgsProcessingParameterString("CONTOURS", "Contour intervals (source vertical units)", defaultValue="", optional=True))
        self.addParameter(QgsProcessingParameterMultipleLayers("RASTERS", "DEM rasters", QgsProcessing.SourceType.TypeRaster, optional=True))
        self.addParameter(style_param("RASTER_STYLE", "Raster style", default="elevation"))
        self.addParameter(QgsProcessingParameterNumber("RASTER_CONTOURS", "Raster contour interval (0 = none)",
                                                       QgsProcessingParameterNumber.Type.Double, 0.0, minValue=0.0))
        self.addParameter(QgsProcessingParameterExtent("AREA", "Area (map extent)", optional=True))
        self.addParameter(QgsProcessingParameterFeatureSource("AREA_LAYER", "Area (polygons)",
                                                              [QgsProcessing.SourceType.TypeVectorPolygon], optional=True))
        self.addParameter(name_param("CORRIDOR", "Limit scene area along alignment (scene coverage only; does not generate a road)", "alignments"))
        self.addParameter(number_param("CORRIDOR_WIDTH", "Surrounding terrain width each side (0 = Auto)", 0.0, 0.0, 1e5, decimals=1))
        self.addParameter(QgsProcessingParameterNumber("STATION_FROM", "Scene area from station (blank = start; also limits the first generated road)",
                                                       QgsProcessingParameterNumber.Type.Double, optional=True))
        self.addParameter(QgsProcessingParameterNumber("STATION_TO", "Scene area to station (blank = end)",
                                                       QgsProcessingParameterNumber.Type.Double, optional=True))
        for key, label, default in (("ALIGNMENTS", "Alignments", True), ("FEATURE_LINES", "LandXML feature lines and breaklines", True)):
            self.addParameter(QgsProcessingParameterBoolean(key, label, defaultValue=default))
        self.addParameter(number_param("STATION_LABELS", "Station labels every (0 = none)", 100.0, 0.0, 1e6, decimals=1))
        self.addParameter(QgsProcessingParameterMultipleLayers("VECTORS", "Other layers: lines draped, points as poles, polygons (DXF: one toggle per CAD layer)",
                                                               QgsProcessing.SourceType.TypeVectorAnyGeometry, optional=True))
        self.addParameter(QgsProcessingParameterMultipleLayers("VEGETATION", "Vegetation: polygons are planted with grass or shrubs, points are single plants",
                                                               QgsProcessing.SourceType.TypeVectorAnyGeometry, optional=True))
        self.addParameter(QgsProcessingParameterEnum("VEG_STYLE", "Vegetation: style", options=list(veg.STYLES), defaultValue=0))
        self.addParameter(number_param("VEG_SPACING", "Vegetation: spacing between plants", 4.0, 0.5, 500.0, decimals=1))
        self.addParameter(number_param("VEG_HEIGHT", "Vegetation: shrub height (0 = Auto: grass 0.8 m, shrubs 1.8 m)", 0.0, 0.0, 100.0, decimals=1))
        self.addParameter(number_param("VEG_CLEAR", "Vegetation: keep clear of roads and designs by", 6.0, 0.0, 500.0, decimals=1))
        self.addParameter(QgsProcessingParameterMultipleLayers(
            "EXTRA_LANDXML", "Other roads: more LandXML files (same coordinate system and axis order as the main file; "
            "alignments with a design profile follow it, others the smoothed ground)", QgsProcessing.SourceType.TypeFile, optional=True))
        self.addParameter(QgsProcessingParameterMultipleLayers("DRIVE_LINES", "Other roads: line layers built as roads on the smoothed ground",
                                                               QgsProcessing.SourceType.TypeVectorLine, optional=True))
        self.addParameter(QgsProcessingParameterMultipleLayers("WATERWAYS", "Water: line layers drawn as a river or channel ribbon (flowing downhill)",
                                                               QgsProcessing.SourceType.TypeVectorLine, optional=True))
        self.addParameter(number_param("WATER_WIDTH", "Water: ribbon width", 6.0, 0.1, 5000.0, decimals=1))
        self.addParameter(number_param("STRETCH", "Long corridors: a view every (stations; 0 = none)", 1000.0, 0.0, 1e6, decimals=0))
        self.addParameter(QgsProcessingParameterBoolean(
            "SYN_GENERATE", "Generate a feasibility road (already have a proposed terrain? Add it under surfaces instead)",
            defaultValue=False))
        self.addParameter(names_param(
            "SYNTHETIC", "Road alignment(s) to generate (a concept road on each profile)", "alignments", ";"))
        for key, label, default, lo, hi in (
                ("SYN_CARRIAGEWAY", "Road: total carriageway width", 7.0, 2.0, 60.0),
                ("SYN_SHOULDER", "Road: shoulder width each side", 1.5, 0.0, 10.0),
                ("SYN_LANES", "Road: lanes (markings inside the carriageway)", 2.0, 1.0, 8.0),
                ("SYN_CAMBER", "Road: carriageway crossfall (%)", 2.5, 0.0, 10.0),
                ("SYN_SHOULDER_FALL", "Road: shoulder crossfall (%)", 4.0, 0.0, 15.0),
                ("SYN_CUT_SLOPE", "Road: cut slope (H per 1 V)", 1.5, 0.1, 10.0),
                ("SYN_FILL_SLOPE", "Road: fill slope (H per 1 V)", 2.0, 0.1, 10.0),
                ("SYN_MAX_WIDTH", "Road: maximum batter search distance", 40.0, 1.0, 500.0)):
            self.addParameter(number_param(key, label, default, lo, hi, decimals=2))
        self.addParameter(names_param(
            "SYN_GROUND", "Ground surface for road tie-ins (first wins; blank = first surface)",
            "surfaces", ",", layers_param="RASTERS"))
        self.addParameter(QgsProcessingParameterBoolean(
            "SYN_BRIDGES", "Road: bridges where slopes miss the ground", defaultValue=True))
        self.addParameter(QgsProcessingParameterBoolean(
            "SYN_AT_GRADE", "Road: alignments without a profile follow the ground (smoothed; context roads)",
            defaultValue=False))
        self.addParameter(number_param("SYN_BRIDGE_SPAN", "Road: bridge span", 25.0, 5.0, 200.0, decimals=1))
        self.addParameter(QgsProcessingParameterFile(
            "SYN_STRUCTURES_CSV", "Road structures: culvert, bridge and pier schedule (CSV)", extension="csv", optional=True))
        self.addParameter(QgsProcessingParameterString(
            "SYN_STRUCTURES", "Road structures typed in (1+250 = box 3 x 2 x 2)",
            defaultValue="", optional=True))
        self.addParameter(QgsProcessingParameterBoolean(
            "SYN_FIT_PROFILE", "Road DEM correction: fit DEMs to the surveyed ground profile",
            defaultValue=False))
        self.addParameter(number_param("SYN_FIT_WIDTH", "Road DEM correction: profile fit fades out over", 60.0, 5.0, 1000.0,
                                       decimals=1))
        self.addParameter(QgsProcessingParameterBoolean(
            "SYN_CHANNELS", "Road: cut a channel at each culvert", defaultValue=True))
        self.addParameter(QgsProcessingParameterBoolean(
            "SYN_MATCH_PROFILE", "Road DEM correction: shift DEMs to the surveyed ground profile", defaultValue=False))
        self.addParameter(QgsProcessingParameterString("WATER", "Water levels ('surface = level; ...')", defaultValue="", optional=True))
        self.addParameter(QgsProcessingParameterString("EXTRUDE_FIELD", "Raise polygons by this height field", defaultValue="", optional=True))
        self.addParameter(number_param("EXTRUDE_HEIGHT", "Or raise all polygons by (0 = outlines only)", 0.0, 0.0, 1000.0, decimals=2))
        self.addParameter(QgsProcessingParameterEnum("RASTER_VERTICAL_UNIT", "Raster elevation unit (only for DEMs without a declared band unit)",
                                                     options=[n for n, _u in VERTICAL_UNITS], defaultValue=0))
        self.addParameter(number_param("MAX_TRIANGLES", "Triangle budget (all surfaces)", 2_000_000, 10_000, 5e7, decimals=0))
        self.addParameter(number_param("EXAGGERATION", "Suggested vertical exaggeration", 1.5, 0.1, 20.0, decimals=2))
        self.addParameter(QgsProcessingParameterString("VIEWS", "Camera views (a corridor gets side and along views by default)",
                                                       defaultValue=DEFAULT_VIEWS))
        self.addParameter(QgsProcessingParameterString("TITLE", "Title", defaultValue="", optional=True))
        _param_coordinates(self)
        self.addParameter(QgsProcessingParameterEnum("VERTICAL_UNIT", "Vertical unit (when the file does not declare it)",
                                                     options=[n for n, _u in VERTICAL_UNITS], defaultValue=0))
        self.addParameter(QgsProcessingParameterFolderDestination("OUTPUT_FOLDER", "Scene folder"))
        self.addOutput(QgsProcessingOutputFile("SCENE", "scene.json"))
        self.addOutput(QgsProcessingOutputFile("VIEWER", "Interactive 3D viewer (HTML)"))

    # ------------------------------------------------------------------ helpers
        mark_advanced(self, ("RASTER_CONTOURS", "STRETCH", "SYN_LANES", "SYN_CAMBER", "SYN_SHOULDER_FALL", "SYN_CUT_SLOPE",
                             "SYN_FILL_SLOPE", "SYN_MAX_WIDTH", "SYN_BRIDGES", "SYN_AT_GRADE", "SYN_BRIDGE_SPAN", "SYN_FIT_WIDTH",
                             "SYN_CHANNELS", "SYN_MATCH_PROFILE", "WATER", "EXTRUDE_FIELD", "EXTRUDE_HEIGHT", "VEG_HEIGHT", "VEG_CLEAR", "WATER_WIDTH",
                             "MAX_TRIANGLES", "EXAGGERATION", "VIEWS", "TITLE"))

    def _crs_and_method(self, p, c, fb, path):
        if path:
            method, crs, _src, params, doc = coordinate_choices(self, p, c, fb, path)
            return method, crs, params, doc
        if p.get("OUTPUT_CRS") in (None, ""):
            raise QgsProcessingException("Choose an output CRS.")
        return "stored", self.parameterAsCrs(p, "OUTPUT_CRS", c), {}, None

    # ------------------------------------------------------------------ dialog
    ROAD_INPUTS = ("SYNTHETIC", "SYN_GROUND", "SYN_CARRIAGEWAY", "SYN_SHOULDER", "SYN_LANES", "SYN_CAMBER",
                   "SYN_SHOULDER_FALL", "SYN_CUT_SLOPE", "SYN_FILL_SLOPE", "SYN_MAX_WIDTH", "SYN_BRIDGES",
                   "SYN_AT_GRADE", "SYN_BRIDGE_SPAN", "SYN_STRUCTURES_CSV", "SYN_STRUCTURES", "SYN_FIT_PROFILE",
                   "SYN_FIT_WIDTH", "SYN_CHANNELS", "SYN_MATCH_PROFILE")

    def dialog_parameters(self, values):
        """History and saved settings from before 'Generate a feasibility road' still build their road."""
        if "SYN_GENERATE" not in values and str(values.get("SYNTHETIC") or "").strip():
            return dict(values, SYN_GENERATE=True)
        return values

    def connect_dialog(self, dialog):
        """Grey out the road inputs while road generation is off; their values are kept."""
        from .compat import panel_wrappers
        wrappers = panel_wrappers(dialog.mainWidget())
        switch = wrappers.get("SYN_GENERATE")
        if switch is None:
            return

        def parts(wrapper):
            found = []
            for getter, attribute in (("wrappedWidget", "widget"), ("wrappedLabel", "label")):
                item = getattr(wrapper, getter)() if hasattr(wrapper, getter) else None
                if item is None:                       # Python wrappers (the name pickers) keep their own
                    item = getattr(wrapper, attribute, None)
                if item is not None and hasattr(item, "setEnabled"):
                    found.append(item)
            return found

        box = parts(switch)[0] if parts(switch) else None
        base = box.text() if box is not None and hasattr(box, "text") else ""

        def refresh(*_args):
            on = bool(switch.parameterValue())
            for name in self.ROAD_INPUTS:
                if name in wrappers:
                    for item in parts(wrappers[name]):
                        item.setEnabled(on)
            if box is not None and hasattr(box, "setText") and base:
                box.setText(base if on else f"{base} (off: terrain scene only, no road will be generated)")

        width = wrappers.get("CORRIDOR_WIDTH")
        spin = (width.wrappedWidget() if hasattr(width, "wrappedWidget") else None) if width is not None else None
        if spin is not None and hasattr(spin, "setSpecialValueText"):
            spin.setSpecialValueText("Auto")             # 0 shows as Auto; any other value is used as given
        switch.widgetValueHasChanged.connect(refresh)
        refresh()
        dialog._road_refresh = refresh          # kept alive with the dialog; tests call it after setParameters
        self._add_groups_and_summary(dialog, wrappers, parts)

    GROUPS = (("Road", ROAD_INPUTS + ("EXTRA_LANDXML", "DRIVE_LINES"), True),
              ("Plants and water", ("VEGETATION", "VEG_STYLE", "VEG_SPACING", "VEG_HEIGHT", "VEG_CLEAR", "WATERWAYS", "WATER_WIDTH", "WATER"), False),
              ("Models", ("VECTORS", "EXTRUDE_FIELD", "EXTRUDE_HEIGHT"), False))

    def _add_groups_and_summary(self, dialog, wrappers, parts):
        """Show/hide buttons for the long optional groups (hidden inputs keep their values) and a live setup summary.

        Both sit on a bar at the top of the parameters when the dialog's layout allows it; otherwise nothing is added."""
        from qgis.PyQt.QtWidgets import QLabel, QToolButton, QVBoxLayout, QWidget

        panel = dialog.mainWidget()
        layout = panel.layout() if hasattr(panel, "layout") else None
        if layout is None or not hasattr(layout, "insertWidget"):
            return
        bar = QWidget()
        column = QVBoxLayout(bar)
        column.setContentsMargins(0, 0, 0, 4)
        summary = QLabel()
        summary.setWordWrap(True)
        summary.setStyleSheet("padding:4px; border:1px solid palette(mid); border-radius:3px;")
        column.addWidget(summary)
        row = QWidget()
        from qgis.PyQt.QtWidgets import QHBoxLayout
        buttons = QHBoxLayout(row)
        buttons.setContentsMargins(0, 0, 0, 0)

        def show(names, visible):
            for name in names:
                if name in wrappers:
                    for item in parts(wrappers[name]):
                        item.setVisible(visible)

        for title, names, opened in self.GROUPS:
            button = QToolButton()
            button.setText(title)
            button.setCheckable(True)
            button.setChecked(opened)
            button.setToolTip(f"Show or hide the {title.lower()} inputs. Their values are kept either way.")
            button.toggled.connect(lambda checked, n=names: show(n, checked))
            buttons.addWidget(button)
            show(names, opened)
        if "SYN_STRUCTURES" in wrappers:
            edit = QToolButton()
            edit.setText("Structures table…")
            edit.setToolTip("Edit the typed road structures (culverts, bridges, piers) in a table.")

            def open_table():
                from .compat import panel_context
                from .structures_dialog import edit_structures
                wrapper = wrappers["SYN_STRUCTURES"]
                new = edit_structures(dialog, str(wrapper.parameterValue() or ""))
                if new is not None:
                    wrapper.setParameterValue(new, panel_context(panel) or QgsProcessingContext())

            edit.clicked.connect(lambda _checked=False: open_table())
            buttons.addStretch(1)
            buttons.addWidget(edit)                     # at the right, apart from the show/hide buttons
        else:
            buttons.addStretch(1)
        column.addWidget(row)

        def refresh_summary(*_args):
            values = {}
            for name, wrapper in wrappers.items():
                try:
                    values[name] = wrapper.parameterValue()
                except (RuntimeError, TypeError, ValueError):     # a widget part-way through an update has no value yet
                    values[name] = None
            values["SYN_GENERATE"] = bool(values.get("SYN_GENERATE"))
            text = "\n".join(setup_summary(values, unit=getattr(dialog, "_length_unit", "m")))
            summary.setText(text or "Choose surfaces to render.")

        for wrapper in wrappers.values():
            if hasattr(wrapper, "widgetValueHasChanged"):
                wrapper.widgetValueHasChanged.connect(refresh_summary)
        layout.insertWidget(0, bar)
        refresh_summary()
        dialog._setup_summary = refresh_summary          # kept alive with the dialog; tests call it after setParameters

    def _road_half(self, p, c):
        """Half the road section plus the batter search: the ground a generated road can reach on each side."""
        return (self.parameterAsDouble(p, "SYN_CARRIAGEWAY", c) / 2 + self.parameterAsDouble(p, "SYN_SHOULDER", c)
                + self.parameterAsDouble(p, "SYN_MAX_WIDTH", c))

    def _road_names(self, p, c, fb=None):
        """The alignments to build feasibility roads on, honouring 'Generate a feasibility road'.

        Scripts, models and history from before the switch have no SYN_GENERATE: a nonblank selection still
        builds its road. An explicit tick with nothing chosen is an incomplete setup, not a terrain-only scene."""
        names = [n.strip() for n in self.parameterAsString(p, "SYNTHETIC", c).split(";") if n.strip()]
        if "SYN_GENERATE" not in p or p.get("SYN_GENERATE") is None:
            return names
        if not self.parameterAsBool(p, "SYN_GENERATE", c):
            if names and fb is not None:
                fb.pushInfo("'Generate a feasibility road' is off: " + ", ".join(f"'{n}'" for n in names)
                            + " not generated (terrain scene only).")
            return []
        if not names:
            raise QgsProcessingException("'Generate a feasibility road' is ticked but no road alignment is chosen: pick "
                                         "the alignment(s) under 'Road alignment(s) to generate', or untick it for a "
                                         "terrain-only scene.")
        return names

    def _check_room(self, p, c, fb, path, method, params, box, rings, roads, half):
        """Warn where a chosen extent, polygon or corridor leaves a road less ground than its batters may need.

        The area is never widened: a deliberate restriction stays as chosen."""
        area = None
        if rings:
            polygons = [QgsGeometry.fromPolygonXY([[QgsPointXY(float(x), float(y)) for x, y in ring]]) for ring in rings]
            area = QgsGeometry.unaryUnion([g for g in polygons if not g.isEmpty()])
        if box is not None:
            rect = QgsGeometry.fromRect(QgsRectangle(*box))
            area = rect if area is None else area.intersection(rect)
        if area is None or area.isEmpty():
            return
        inner = area.buffer(-half, 8)                   # where a road's centre has its whole reach inside
        catalog = read_catalog(path).alignments
        for wanted in roads:
            try:
                name = match_name(catalog, wanted, "alignment")
            except QgsProcessingException:
                continue
            parts = _alignment_parts(path, 2.0, name)
            points = merge_parts(parts[0][4]) if parts else []
            if len(points) < 2:
                continue
            raw = np.array(points, float)
            start = float(parts[0][2]) if parts[0][2] not in (None, "") else 0.0
            along = start + np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(raw[:, :2], axis=0).T))])
            stations = np.unique(np.concatenate([along, np.arange(along[0], along[-1], 5.0)]))   # a check every 5
            raw = np.column_stack([np.interp(stations, along, raw[:, 0]), np.interp(stations, along, raw[:, 1])])
            plan = transform_vertices(np.column_stack([raw[:, :2], np.zeros(len(raw))]), method=method, **params)
            here = [QgsPointXY(float(x), float(y)) for x, y, _z in plan]
            inside = np.array([area.contains(pt) for pt in here])
            if inside.sum() < 2:
                continue                                  # off the area: reported later as outside
            roomy = np.array([not inner.isEmpty() and inner.contains(pt) for pt in here])
            short = inside & ~roomy
            if short.any():
                hit = stations[short]
                fb.pushWarning(f"'{name}': the chosen area leaves less than {half:g} either side (half the section plus "
                               f"the batter search) between {hit.min():.0f} and {hit.max():.0f}; side slopes there may "
                               "stop at the area edge. The area is not widened: enlarge it, or set the terrain width to "
                               "0 (Auto) with no extent or polygon.")

    def _area(self, p, c, path, method, params, crs, fb):
        rings = []
        box = None
        if p.get("AREA"):
            rect = self.parameterAsExtent(p, "AREA", c, crs)
            if not rect.isEmpty():
                box = (rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum())
        source = self.parameterAsSource(p, "AREA_LAYER", c) if p.get("AREA_LAYER") else None
        if source is not None:
            transform = QgsCoordinateTransform(source.sourceCrs(), crs, QgsProject.instance())
            for feature in source.getFeatures():
                geometry = QgsGeometry(feature.geometry())
                geometry.transform(transform)
                for polygon in (geometry.asMultiPolygon() if geometry.isMultipart() else [geometry.asPolygon()]):
                    rings += [[(pt.x(), pt.y()) for pt in ring] for ring in polygon]
        corridor = self.parameterAsString(p, "CORRIDOR", c).strip()
        if corridor:
            if not path:
                raise QgsProcessingException("A corridor needs the LandXML file with its alignment.")
            name = match_name(read_catalog(path).alignments, corridor, "alignment")
            self._corridor_name = name
            parts = _alignment_parts(path, 2.0, name)
            points = merge_parts(parts[0][4]) if parts else []
            if not points:
                raise QgsProcessingException(f"Alignment '{name}' has no geometry.")
            raw = np.array(points, float)
            start = float(parts[0][2]) if parts[0][2] not in (None, "") else 0.0
            stations = start + np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(raw[:, :2], axis=0).T))])
            low = p.get("STATION_FROM")
            high = p.get("STATION_TO")
            low = stations[0] if low in (None, "") else float(low)
            high = stations[-1] if high in (None, "") else float(high)
            if high <= low:
                raise QgsProcessingException("The corridor end station must be after its start station.")
            chosen = np.unique(np.concatenate([[low, high], stations[(stations > low) & (stations < high)]]))
            chosen = chosen[(chosen >= stations[0]) & (chosen <= stations[-1])]
            if len(chosen) < 2:
                raise QgsProcessingException(f"The stations are outside alignment '{name}'.")
            points = np.column_stack([np.interp(chosen, stations, raw[:, 0]), np.interp(chosen, stations, raw[:, 1])])
            plan = transform_vertices(np.column_stack([points, np.zeros(len(points))]), method=method, **params)
            chord = plan[-1, :2] - plan[0, :2]
            self._axis = chord / max(np.hypot(*chord), 1e-9)
            width = self.parameterAsDouble(p, "CORRIDOR_WIDTH", c)
            if width <= 0:                                   # Auto: the road envelope when it is a generated road
                is_road = any(name.lower() == r.lower() or name.lower().startswith(r.lower()) for r in self._road_names(p, c))
                width = self._road_half(p, c) + AUTO_MARGIN if is_road else AUTO_CORRIDOR
                fb.pushInfo(f"Scene area: {width:g} either side of '{name}' (Auto"
                            + (", the generated road's section, batter search and margin)." if is_road else ")."))
            buffer = QgsGeometry.fromPolylineXY([QgsPointXY(float(x), float(y)) for x, y, _z in plan]).buffer(width, 8)
            for polygon in (buffer.asMultiPolygon() if buffer.isMultipart() else [buffer.asPolygon()]):
                rings += [[(pt.x(), pt.y()) for pt in ring] for ring in polygon]
        roads = self._road_names(p, c)
        explicit = bool(rings) or box is not None
        half_auto = self._road_half(p, c)
        if not rings and box is None and roads and path:
            # generated roads and no area chosen: a strip along the roads, not the whole DEM (issue #81)
            manual = self.parameterAsDouble(p, "CORRIDOR_WIDTH", c)
            half = manual if manual > 0 else half_auto + AUTO_MARGIN
            catalog = read_catalog(path).alignments
            buffers = []
            low, high = p.get("STATION_FROM"), p.get("STATION_TO")
            for order, wanted in enumerate(roads):
                name = match_name(catalog, wanted, "alignment")
                parts = _alignment_parts(path, 2.0, name)
                points = merge_parts(parts[0][4]) if parts else []
                if len(points) < 2:
                    continue
                raw = np.array(points, float)
                if order == 0 and (low not in (None, "") or high not in (None, "")):
                    start = float(parts[0][2]) if parts[0][2] not in (None, "") else 0.0
                    stations = start + np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(raw[:, :2], axis=0).T))])
                    a = stations[0] if low in (None, "") else float(low)
                    b = stations[-1] if high in (None, "") else float(high)
                    keep = (stations >= a) & (stations <= b)
                    if keep.sum() >= 2:
                        raw = raw[keep]
                        fb.pushInfo(f"Stations {a:g}–{b:g} limit '{name}'.")
                plan = transform_vertices(np.column_stack([raw[:, :2], np.zeros(len(raw))]), method=method, **params)
                buffers.append(QgsGeometry.fromPolylineXY([QgsPointXY(float(x), float(y)) for x, y, _z in plan]).buffer(half, 8))
            if buffers:
                strip = QgsGeometry.unaryUnion(buffers)
                for polygon in (strip.asMultiPolygon() if strip.isMultipart() else [strip.asPolygon()]):
                    rings += [[(pt.x(), pt.y()) for pt in ring] for ring in polygon]
                fb.pushInfo(f"Scene area: a strip {half:.0f} either side of the generated road{'s' if len(buffers) > 1 else ''} "
                            f"({'manual width' if manual > 0 else 'Auto: half the section + batter search + ' + format(AUTO_MARGIN, 'g')}; "
                            "no corridor, extent or area polygon chosen).")
        if explicit and roads and path:
            self._check_room(p, c, fb, path, method, params, box, rings, roads, half_auto)
        if rings:
            stack = np.vstack([np.asarray(r) for r in rings])
            ring_box = (stack[:, 0].min(), stack[:, 1].min(), stack[:, 0].max(), stack[:, 1].max())
            box = ring_box if box is None else (max(box[0], ring_box[0]), max(box[1], ring_box[1]),
                                                min(box[2], ring_box[2]), min(box[3], ring_box[3]))
        return Area(box, rings) if box else None

    def _road_path(self, path, method, params, fb):
        """(name, 3D points in output coordinates, stations) of the corridor alignment, or the first
        alignment with a profile."""
        wanted = self._corridor_name or ""
        for name, start, _end, stored in centerlines_3d(path, 2.0, None, fb.pushInfo, fb.isCanceled, max_step=5.0):
            if wanted and name != wanted:
                continue
            xyz = transform_vertices(stored, method=method, **params)
            raw = np.asarray(stored, float)
            stations = start + np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(raw[:, :2], axis=0).T))])
            return name, xyz, stations
        return None

    @staticmethod
    def _finished_cover(path, method, params, name, finished, fb, share=0.6):
        """The name of a finished road surface covering most of alignment ``name`` (None if none does)."""
        try:
            lines = centerlines_3d(path, 5.0, name, None, fb.isCanceled, max_step=10.0)
        except (ValueError, QgsProcessingException):
            return None
        if not lines:
            return None
        centre = transform_vertices(np.asarray(lines[0][3], float), method=method, **params)
        for mesh in finished:
            covered = np.isfinite(TinIndex(mesh[3], mesh[4]).sample(centre[:, :2]))
            if covered.mean() >= share:
                return mesh[1]
        return None

    @staticmethod
    def _design_paint(path, method, params, xyz, faces, station, offset, far, style, road_path, horizontal,
                      vertical_factor, fb):
        """A 'road' style without widths: the carriageway, shoulders and lanes read from the design (its coded
        feature lines, else the flat formation of the surface), the offsets remapped so the viewer paints them.
        Returns (offsets, style)."""
        from .landxml import road_paint as rp
        from .landxml.features import read_line_features
        from .landxml.parser import load_document

        metre = 1.0 / LINEAR_UNITS[horizontal.lower()][0]          # one metre in output units
        try:
            records, _warnings = read_line_features(load_document(path).root)
        except (OSError, ValueError):
            records = []
        lines = []
        for record in records:
            kind = rp.classify(record.feature_code, record.properties.get("code"), record.name, record.description)
            if kind is None or len(record.points) < 2:
                continue
            points = np.array([tuple(p[:2]) + (0.0,) for p in record.points], float)
            lines.append((kind, transform_vertices(points, method=method, **params)))
        path_xy, path_stations = road_path[1][:, :2], road_path[2]

        def project(xy):
            return station_offset(xy, path_xy, path_stations, max_distance=60.0 * metre)
        edges = rp.edges_from_lines(lines, project, max_distance=60.0 * metre) if lines else rp.Edges()
        if not edges:
            index = TinIndex(xyz, faces)
            edges = rp.edges_from_surface(lambda q: index.sample(q) * vertical_factor, path_xy, path_stations,
                                          step=5.0 * metre, reach=60.0 * metre, spacing=0.25 * metre)
        if not edges:
            fb.pushInfo(f"The road widths could not be read from the design: painted with the default "
                        f"{style['carriageway']:g} carriageway and {style['shoulder']:g} shoulders.")
            return offset, style
        mapped, carriageway, shoulder, lanes, note = rp.paint(station, np.where(far, np.nan, offset), edges,
                                                              default_shoulder=style["shoulder"],
                                                              default_lane=3.5 * metre)
        fb.pushInfo(note)
        mapped = np.where(far | ~np.isfinite(mapped), 1e6, mapped)
        painted = ss.road_style(carriageway, shoulder, lanes, design=True)
        painted["classes"][0]["label"] = f"Carriageway from the design, typically {carriageway:.2f}"
        painted["classes"][1]["label"] = f"Shoulders from the design, typically {shoulder:.2f}"
        return mapped, painted

    @staticmethod
    def _ground_profile(path, name):
        """f(stations) -> surveyed ground levels (NaN outside the profile), or None."""
        from .landxml.longsection import default_pair, read_alignment_profiles
        from .landxml.parser import load_document

        alignment = next((a for a in load_document(path).alignments() if (a.attrib.get("name") or "") == name), None)
        if alignment is None:
            return None
        _design, profile = default_pair(read_alignment_profiles(alignment, 5.0))
        if profile is None:
            return None
        parts = [np.asarray(part, float) for part in profile.parts]

        def levels(stations):
            out = np.full(len(stations), np.nan)
            for part in parts:
                inside = (stations >= part[:, 0].min()) & (stations <= part[:, 0].max())
                out[inside] = np.interp(stations[inside], part[:, 0], part[:, 1])
            return out
        return levels

    @staticmethod
    def _dem_offset(path, name, centre, stations, ground, fb):
        """Median (surveyed ground profile − DEM) along the alignment, or None without a ground profile."""
        from .landxml.longsection import default_pair, read_alignment_profiles
        from .landxml.parser import load_document
        from .landxml.tin_overlay import sample_tin

        alignment = next((a for a in load_document(path).alignments() if (a.attrib.get("name") or "") == name), None)
        if alignment is None:
            return None
        _design, profile = default_pair(read_alignment_profiles(alignment, 5.0))
        if profile is None:
            return None
        dem = sample_tin(ground, centre[:, :2])
        surveyed = np.full(len(stations), np.nan)
        for part in profile.parts:
            part = np.asarray(part, float)
            inside = (stations >= part[:, 0].min()) & (stations <= part[:, 0].max())
            surveyed[inside] = np.interp(stations[inside], part[:, 0], part[:, 1])
        difference = surveyed - dem
        difference = difference[np.isfinite(difference)]
        if len(difference) < 3:
            return None
        median = float(np.median(difference))
        spread = float(np.percentile(difference, 90) - np.percentile(difference, 10))
        message = (f"The DEM is {-median:+.2f} from the surveyed ground profile '{profile.name}' along the alignment "
                   f"(median; 10–90 % spread {spread:.2f}).")
        if abs(median) > 1.0:
            fb.pushWarning(message + " A vertical datum difference (for example ellipsoidal against local heights) "
                           "makes every cut and fill wrong by about that much; tick 'match the surveyed ground profile' "
                           "to shift the DEMs.")
        else:
            fb.pushInfo(message)
        return median

    def _synthetic(self, p, c, fb, path, method, params, area, meshes, unders, vertical_factor, wanted, first=True, horizontal_unit="meter", vertical_unit="meter", station_unit="meter",
                   source=None):
        """Add a synthetic finished road along an alignment's profile, cut into the ground meshes.

        ``source`` (name, centre, stations, at_grade) gives a centreline already in the output CRS instead of an alignment
        of the LandXML file: a road from another LandXML file or a line layer. ``at_grade`` builds it on the smoothed ground."""
        from .landxml.grading import volume_summary
        from .landxml.structures import (MeshBuilder, bridge, carve_channels, culvert, for_road, low_points,
                                         read_schedule_csv, read_schedule_text)
        from .landxml.synthetic_corridor import _normals as corridor_normals, synthetic_corridor
        from .landxml.tin_overlay import depth_tin

        if not path and source is None:
            raise QgsProcessingException("A synthetic corridor needs the LandXML file with the alignment and profile.")
        h = LINEAR_UNITS[horizontal_unit.lower()][0]
        v = LINEAR_UNITS[vertical_unit.lower()][0]
        if not station_unit or station_unit.lower() not in LINEAR_UNITS:
            raise QgsProcessingException("Synthetic roads require declared horizontal station units; supply them with Prepare LandXML.")
        station_metres = LINEAR_UNITS[station_unit.lower()][0]
        length_label = LINEAR_UNITS[horizontal_unit.lower()][1]
        depth_label = LINEAR_UNITS[vertical_unit.lower()][1]
        if source is not None:
            name, centre, stations, at_grade = source
            lines = None
        else:
            name = match_name(read_catalog(path).alignments, wanted, "alignment")
            lines = centerlines_3d(path, 2.0, name, fb.pushInfo, fb.isCanceled, max_step=2.0)
            at_grade = False
        if source is not None:
            pass
        elif lines:
            _n, start_station, _e, stored = lines[0]
        else:
            if not self.parameterAsBool(p, "SYN_AT_GRADE", c):
                raise QgsProcessingException(
                    f"Alignment '{name}' has no vertical profile; a synthetic corridor follows the profile. For an existing "
                    "or context road, tick 'Roads without a profile follow the ground' to draw it on the smoothed ground.")
            from .landxml.geometry import read_alignments
            found = [a for a in read_alignments(path, 2.0)[0] if a["name"] == name]
            if not found:
                raise QgsProcessingException(f"Alignment '{name}' has no plan geometry.")
            plan = np.asarray(found[0]["points"], float)[:, :2]
            plan = plan[np.r_[True, np.hypot(*np.diff(plan, axis=0).T) > 1e-6]]
            plan = _densify(plan, 2.0)                  # long straights come as two vertices
            stored = np.column_stack([plan, np.zeros(len(plan))])
            start_station = float(found[0].get("sta_start") or 0.0)
            at_grade = True
        if source is None:
            centre = transform_vertices(stored, method=method, **params)
            stations = start_station + np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(stored[:, :2], axis=0).T))])
        if area is not None:
            inside = area.keep_points(centre)
            if inside.sum() < 2:
                raise _OutsideArea(f"Alignment '{name}' is outside the area.")
            idx = np.flatnonzero(inside)
            centre, stations = centre[idx[0]:idx[-1] + 1], stations[idx[0]:idx[-1] + 1]
        grounds = [m for m in meshes if m[2] in ("surface", "raster")]
        if not grounds:
            raise QgsProcessingException("A synthetic corridor needs a ground surface or DEM to run its side slopes out to.")
        picked = []
        for chosen in (t.strip() for t in self.parameterAsString(p, "SYN_GROUND", c).split(",")):
            if not chosen:
                continue
            candidates = [m for m in meshes if not str(m[0]).startswith("syn")]       # designed surfaces may be named too
            named = [m for m in candidates if m[1].lower() == chosen.lower()] or \
                [m for m in candidates if m[1].lower().startswith(chosen.lower())]
            if not named:
                raise QgsProcessingException(f"Synthetic ground '{chosen}' is not among the scene's surfaces and DEMs: "
                                             + ", ".join(m[1] for m in meshes if not str(m[0]).startswith("syn")))
            picked.append(named[0])
        if picked:
            grounds = picked + [m for m in grounds if all(m is not k for k in picked)]
        def build_ground():
            """The first chosen ground, with later ones filling in where it does not reach (current meshes)."""
            current = {m[0]: m for m in meshes}
            order = [current[m[0]] for m in (picked or grounds[:1])]
            merged = (order[0][3], order[0][4])
            for extra_ground in order[1:]:
                covered = np.isfinite(TinIndex(*merged).sample(extra_ground[3][extra_ground[4]].mean(axis=1)))
                merged = (np.vstack([merged[0], extra_ground[3]]),
                          np.vstack([merged[1], extra_ground[4][~covered] + len(merged[0])]))
            return merged

        ground = build_ground()
        if first:
            fb.pushInfo("Synthetic corridors run their side slopes out to "
                        + " then ".join(f"'{m[1]}'" for m in (picked or grounds[:1])) + ".")
        if grounds[0][2] == "raster" and first and not at_grade and source is None:
            shift = self._dem_offset(path, name, centre, stations, ground, fb)
            if shift is not None and self.parameterAsBool(p, "SYN_MATCH_PROFILE", c):
                for index, mesh in enumerate(meshes):
                    if mesh[2] == "raster":
                        moved = mesh[3].copy()
                        moved[:, 2] += shift
                        meshes[index] = (*mesh[:3], moved, *mesh[4:])
                ground = build_ground()
                fb.pushInfo(f"DEMs raised by {shift:+.2f} to match the alignment's surveyed ground profile.")
        covered = np.isfinite(TinIndex(*ground).sample(centre[:, :2]))
        if covered.sum() < 2:
            raise QgsProcessingException(f"The ground does not cover alignment '{name}' in the area.")
        if not covered.all():
            idx = np.flatnonzero(covered)
            centre, stations = centre[idx[0]:idx[-1] + 1], stations[idx[0]:idx[-1] + 1]
            fb.pushInfo(f"Synthetic corridor limited to {stations[0]:.0f}–{stations[-1]:.0f}, where the ground covers the alignment.")
        # ---- the structure schedule (CSV and typed), only the items for this road
        schedule = []
        csv_path = self.parameterAsFile(p, "SYN_STRUCTURES_CSV", c)
        if csv_path:
            try:
                items, notes_csv = read_schedule_csv(csv_path, horizontal_unit, vertical_unit, station_unit)
            except (OSError, ValueError) as exc:
                raise QgsProcessingException(f"Structure schedule: {exc}") from exc
            if first:
                for note in notes_csv:
                    fb.pushInfo(note)
            schedule += items
        try:
            schedule += read_schedule_text(self.parameterAsString(p, "SYN_STRUCTURES", c), horizontal_unit, vertical_unit, station_unit)
        except ValueError as exc:
            raise QgsProcessingException(str(exc)) from exc
        schedule = for_road(schedule, name)
        if at_grade:
            level = TinIndex(*ground).sample(centre[:, :2])
            known = np.isfinite(level)
            level = np.interp(stations, stations[known], level[known])
            per_metre = 1.0 / LINEAR_UNITS[station_unit.lower()][0]
            window = 40.0 * per_metre                   # 40 m of smoothing, so the road does not follow every hummock
            csum = np.concatenate([[0.0], np.cumsum(level)])
            lo = np.searchsorted(stations, stations - window / 2)
            hi = np.searchsorted(stations, stations + window / 2, side="right")
            centre = centre.copy()
            centre[:, 2] = (csum[hi] - csum[lo]) / np.maximum(hi - lo, 1)
            fb.pushInfo(f"'{name}' has no profile: its levels follow the ground, smoothed over 40 m (a context "
                        "road, not a design).")
        for item in schedule:                           # fixed deck levels (an existing bridge on a context road)
            if item["kind"] != "bridge" or not item.get("deck_levels") or item["end"] is None:
                continue
            a, b = sorted((item["station"], item["end"]))
            z_a, z_b = item["deck_levels"] if item["station"] <= item["end"] else item["deck_levels"][::-1]
            span = (stations >= a) & (stations <= b)
            if not span.any():
                continue
            centre = centre.copy()
            centre[span, 2] = np.interp(stations[span], [a, b], [z_a, z_b])
            if at_grade:                                # the smoothed ground eases onto the deck over 40 either side
                for edge_station, edge_z in ((a, z_a), (b, z_b)):
                    blend = 40.0 / LINEAR_UNITS[station_unit.lower()][0]
                    near = (np.abs(stations - edge_station) <= blend) & ~span
                    weight = 1.0 - np.abs(stations[near] - edge_station) / blend
                    centre[near, 2] = centre[near, 2] * (1.0 - weight) + edge_z * weight
            fb.pushInfo(f"{item['id']}: deck from {z_a:g} to {z_b:g} between {a:.1f} and {b:.1f}.")
        if self.parameterAsBool(p, "SYN_FIT_PROFILE", c) and not at_grade and source is None:
            profile = self._ground_profile(path, name)
            if profile is None:
                fb.pushWarning(f"Alignment '{name}' has no surveyed ground profile; the ground is not fitted to it.")
            else:
                taper = self.parameterAsDouble(p, "SYN_FIT_WIDTH", c)
                normal0 = corridor_normals(centre[:, :2])
                ribbon = np.concatenate([np.column_stack([centre[:, :2] + normal0 * side * taper, centre[:, 2]])
                                         for side in (-1.0, 1.0)])
                n = len(centre)
                band_faces = np.concatenate([np.column_stack([np.arange(n - 1), np.arange(n - 1) + n, np.arange(n - 1) + 1]),
                                             np.column_stack([np.arange(n - 1) + 1, np.arange(n - 1) + n, np.arange(n - 1) + n + 1])])
                surveyed = profile(stations)
                for index, mesh in enumerate(meshes):
                    if mesh[2] != "raster":
                        continue
                    rxyz, rfaces = refine_near(mesh[3], mesh[4], (ribbon, band_faces), max(taper / 8.0, 2.0), rounds=4)
                    difference = surveyed - sample_tin((rxyz, rfaces), centre[:, :2])
                    known = np.isfinite(difference)
                    if known.sum() < 2:
                        continue
                    # station and offset of each ground point, read off the ribbon (station and offset as its "levels")
                    vs = sample_tin((np.column_stack([ribbon[:, :2], np.tile(stations, 2)]), band_faces), rxyz[:, :2])
                    vo = sample_tin((np.column_stack([ribbon[:, :2], np.repeat([-taper, taper], n)]), band_faces), rxyz[:, :2])
                    weight = np.clip(1.0 - np.abs(np.nan_to_num(vo, nan=taper)) / taper, 0.0, 1.0)
                    vs = np.nan_to_num(vs, nan=-np.inf)
                    covered = (vs >= stations[known][0]) & (vs <= stations[known][-1])
                    rxyz = rxyz.copy()
                    rxyz[:, 2] += np.where(covered, weight * np.interp(vs, stations[known], difference[known]), 0.0)
                    meshes[index] = (*mesh[:3], rxyz, rfaces, *mesh[5:])
                    fb.pushInfo(f"{mesh[1]}: fitted to the surveyed ground profile along the road (correction "
                                f"{np.nanmin(difference):+.1f} to {np.nanmax(difference):+.1f} on the centreline, fading out "
                                f"{taper:g} either side).")
                ground = build_ground()
        width = self.parameterAsDouble(p, "SYN_CARRIAGEWAY", c)
        shoulder = self.parameterAsDouble(p, "SYN_SHOULDER", c)
        lanes = int(self.parameterAsDouble(p, "SYN_LANES", c))
        ground_index = TinIndex(*ground)
        self._synthetic_paths.append((name, centre.copy(), np.asarray(stations, float).copy(), station_unit))
        xyz, faces, station, offset, daylight = synthetic_corridor(
            centre, stations, ground_index, width, shoulder,
            self.parameterAsDouble(p, "SYN_CAMBER", c) / 100.0, self.parameterAsDouble(p, "SYN_SHOULDER_FALL", c) / 100.0,
            self.parameterAsDouble(p, "SYN_CUT_SLOPE", c), self.parameterAsDouble(p, "SYN_FILL_SLOPE", c),
            self.parameterAsDouble(p, "SYN_MAX_WIDTH", c), step=0.5 / h, vertical_factor=vertical_factor)
        style = ss.road_style(width, shoulder, lanes)
        max_width = self.parameterAsDouble(p, "SYN_MAX_WIDTH", c)
        outer = xyz.reshape(len(centre), 7, 3)[:, [0, 6], :2].reshape(-1, 2)
        known = np.isfinite(ground_index.sample(outer)).reshape(len(centre), 2).all(axis=1)
        short = (daylight.max(axis=1) >= max_width - 1e-6) & known      # no daylight against ground that is there
        def ground_at(points):
            return ground_index.sample(np.asarray(points, float)[:, :2])
        normal = corridor_normals(centre[:, :2])
        edge = width / 2 + shoulder

        # ---- bridges: scheduled ones, and automatic ones over the stretches without daylight
        bridge_rows = np.zeros(len(centre), bool)
        auto = np.zeros(len(centre), bool)
        if self.parameterAsBool(p, "SYN_BRIDGES", c) and short.any() and not at_grade:
            edges = np.flatnonzero(np.diff(np.concatenate([[0], short.astype(int), [0]])))
            for first_row, after in zip(edges[::2], edges[1::2]):
                auto[max(first_row - 1, 0):min(after + 1, len(centre))] = True
        given = {}                          # first row of a scheduled bridge -> its item
        for item in schedule:
            if item["kind"] == "bridge":
                end = item["end"] if item["end"] is not None else item["station"]
                rows = (stations >= min(item["station"], end)) & (stations <= max(item["station"], end))
                if not rows.any():
                    continue
                # a scheduled bridge replaces the automatic one it overlaps
                labels = np.cumsum(np.diff(np.concatenate([[0], auto.astype(int)])) == 1) * auto
                for label in set(labels[rows & auto]) - {0}:
                    auto[labels == label] = False
                bridge_rows |= rows
                given[int(np.flatnonzero(rows)[0])] = item
        bridge_rows |= auto
        quads = len(faces) // 2
        quad_row = np.arange(quads) // 6
        quad_col = np.arange(quads) % 6
        quad_bridge = bridge_rows[quad_row] & bridge_rows[quad_row + 1]
        face_bridge = np.concatenate([quad_bridge, quad_bridge])
        face_slope = np.concatenate([quad_col, quad_col])
        face_slope = (face_slope == 0) | (face_slope == 5)
        road_faces = faces[~(face_bridge & face_slope)]          # the deck keeps the road, the slopes go
        earth_faces = faces[~face_bridge]                       # earthworks and ground cutting leave bridges out

        sid = f"syn{len(meshes) + 1}"
        meshes.append((sid, f"{name} (synthetic corridor)", "design", xyz, road_faces, style, None))
        self._synthetic_extra[sid] = {"station": station, "offset": offset}
        fb.pushInfo(f"Side slopes run out {np.median(daylight):.1f} (median), up to {daylight.max():.1f} beyond the shoulders.")

        builder = MeshBuilder()
        channels = []
        notes = []
        views = self._synthetic_views
        if bridge_rows.any():
            edges = np.flatnonzero(np.diff(np.concatenate([[0], bridge_rows.astype(int), [0]])))
            default_span = self.parameterAsDouble(p, "SYN_BRIDGE_SPAN", c)
            for first_row, after in zip(edges[::2], edges[1::2]):
                rows = np.arange(first_row, after)
                if len(rows) < 2:
                    continue
                item = next((given[k] for k in given if first_row <= k < after), None) or {}
                middle_row = rows[len(rows) // 2]
                self._synthetic_labels.append((f"Proposed bridge {stations[rows[0]]:.0f}–{stations[rows[-1]]:.0f}",
                                               tuple(centre[middle_row]), list(BRIDGE_LAYERS)))
                text, _piers = bridge(builder, centre, stations, normal, rows, item.get("deck_width") or 2 * edge + 1.0 / h,
                                      item.get("span") or default_span, ground_at, depth=item.get("deck_depth"),
                                      spans=item.get("spans"), piers=item.get("piers"),
                                      pier_specs=[k for k in schedule if k["kind"] == "pier"],
                                      horizontal_unit=horizontal_unit, vertical_unit=vertical_unit, station_unit=station_unit)
                notes.append(text)
                middle = rows[len(rows) // 2]
                n = normal[middle]
                views.append((f"Bridge {stations[rows[0]]:.0f}–{stations[rows[-1]]:.0f}", (n[0], n[1], 0.25),
                              centre[middle] - [0, 0, 5.0 / v], max(1.2 * (stations[rows[-1]] - stations[rows[0]]) * station_metres / h, 60.0 / h)))
        culverts = []
        for item in schedule:
            if item["kind"] == "bridge":
                continue
            s = item["station"]
            if item["kind"] == "pier":
                if item.get("road") and not (bridge_rows.any() and stations[0] <= s <= stations[-1]
                                             and bridge_rows[int(np.clip(np.searchsorted(stations, s), 0, len(stations) - 1))]):
                    notes.append(f"{item['id']} at {s:.1f} is not under a bridge on '{name}'; not drawn.")
                continue
            if not stations[0] <= s <= stations[-1]:
                notes.append(f"{item['id']} at {s:.0f} is outside the corridor; not drawn.")
                continue
            i = int(np.clip(np.searchsorted(stations, s), 1, len(stations) - 1))
            if bridge_rows[i - 1] and bridge_rows[i]:
                notes.append(f"{item['id']} at {s:.0f} is under a bridge; not drawn.")
                continue
            t = (s - stations[i - 1]) / max(stations[i] - stations[i - 1], 1e-9)
            point = centre[i - 1] + (centre[i] - centre[i - 1]) * t
            reach = daylight[i - 1] + (daylight[i] - daylight[i - 1]) * t
            try:
                notes.append(culvert(builder, item, point, normal[i - 1], edge + reach[0] + 0.5 / h, edge + reach[1] + 0.5 / h,
                                     ground_at, record=channels, horizontal_unit=horizontal_unit, vertical_unit=vertical_unit))
                size = (f"{item['cells']} x {item['span']:g} {length_label} pipe" if item["kind"] == "pipe"
                        else f"{item['cells']} x {item['span']:g} {length_label} x {item['rise']:g} {depth_label} box")
                self._synthetic_labels.append((f"Proposed {item['id']} {size}", (point[0], point[1], point[2]),
                                               ["structures"]))
                culverts.append(s)
                n = normal[i - 1]
                along = np.array([n[1], -n[0]])
                end = channels[-1]                              # look at the outlet end along the barrel
                outward = (end["right"] - end["left"]) / max(np.linalg.norm(end["right"] - end["left"]), 1e-9)
                views.append((f"{item['id']} ({s:.0f})",
                              (outward[0] + along[0] * 0.35, outward[1] + along[1] * 0.35, 0.4),
                              (end["right"][0], end["right"][1], end["z_right"] + 1.0 / v),
                              max(2.5 * end["width"], 30.0 / h)))
            except ValueError as exc:
                notes.append(str(exc))
        for note in notes:
            (fb.pushWarning if "does not fit" in note else fb.pushInfo)(note)
        sxyz, sfaces = builder.result()
        if len(sfaces):
            if self._synthetic_structures is not None:
                oxyz, ofaces = self._synthetic_structures
                sxyz, sfaces = np.vstack([oxyz, sxyz]), np.vstack([ofaces, sfaces + len(oxyz)])
            self._synthetic_structures = (sxyz, sfaces)
            groups = getattr(self, "_synthetic_groups", None)
            if groups is None:
                groups = self._synthetic_groups = {}
            for tag, (gxyz, gfaces) in builder.result_by_tag().items():
                if tag in groups:
                    oxyz, ofaces = groups[tag]
                    gxyz, gfaces = np.vstack([oxyz, gxyz]), np.vstack([ofaces, gfaces + len(oxyz)])
                groups[tag] = (gxyz, gfaces)
        if channels and self.parameterAsBool(p, "SYN_CHANNELS", c):
            for index, mesh in enumerate(meshes):
                if mesh[2] in ("surface", "raster"):
                    cxyz, cfaces, lowered = carve_channels(mesh[3], mesh[4], channels, horizontal_unit=horizontal_unit, vertical_unit=vertical_unit)
                    meshes[index] = (*mesh[:3], cxyz, cfaces, *mesh[5:])
            fb.pushInfo(f"Channels cut into the ground at {len(channels)} culvert{'s' if len(channels) > 1 else ''} "
                        "(barrel width, banks 1V:1.5H, beds rising 1:20 for 30 m beyond the headwalls).")
        self._synthetic_cuts.append((xyz, earth_faces, max(width / 4.0, 1.0)))
        # dips in the ground under fill with no structure near them
        road = centre[:, 2]
        surveyed = ground_at(centre)
        candidates = [s for s in low_points(stations, road, surveyed, min_fill=1.5 / v, window=50.0 / station_metres)
                      if not bridge_rows[int(np.clip(np.searchsorted(stations, s), 0, len(stations) - 1))]
                      and all(abs(s - k) > 50.0 / station_metres for k in culverts)]
        if candidates:
            fb.pushWarning("Possible crossings, not sized (ground low point under 1.5 m or more of fill with no culvert or "
                           "bridge within 50 m): " + ", ".join(f"{s:.0f}" for s in candidates[:20])
                           + (" …" if len(candidates) > 20 else "") + ". Check them in the drainage design.")

        def volumes(face_set):
            try:
                depth_xyz, depth_faces, _stats = depth_tin((xyz, face_set), ground)
                return quantity_units(horizontal_unit, vertical_unit, True).volumes(volume_summary(depth_xyz, depth_faces))
            except ValueError:
                return None

        if short.any():
            edges = np.flatnonzero(np.diff(np.concatenate([[0], short.astype(int), [0]])))
            runs = [f"{stations[a]:.0f}–{stations[b - 1]:.0f}" for a, b in zip(edges[::2], edges[1::2])]
            fb.pushWarning("Side slopes do not reach the ground within the longest slope at " + ", ".join(runs[:12])
                           + (" …" if len(runs) > 12 else "") + ": a deep crossing or high embankment, likely a structure "
                           "at design stage." + (" Left open: a road without a profile gets no automatic bridge." if at_grade
                                                  else " Drawn as bridges." if self.parameterAsBool(p, "SYN_BRIDGES", c) else ""))
        whole = volumes(earth_faces if bridge_rows.any() else faces)
        if whole:
            fb.pushInfo(f"Synthetic corridor {stations[0]:.0f}–{stations[-1]:.0f}: about {whole['cut_volume']:,.0f} cut and "
                        f"{whole['fill_volume']:,.0f} fill ({quantity_units(horizontal_unit, vertical_unit, True).volume}, concept section, no bulking"
                        + (", bridges left out" if bridge_rows.any() else "") + ").")
        if short.any() and not bridge_rows.any():
            rows = faces // 7
            earthworks = volumes(faces[~short[rows].any(axis=1)])
            if earthworks:
                fb.pushInfo(f"Leaving the stretches without daylight out: about {earthworks['cut_volume']:,.0f} cut and "
                            f"{earthworks['fill_volume']:,.0f} fill.")

    def _cut_synthetic(self, meshes, unders, budget=None, fb=None):
        """Cut the ground under every synthetic corridor, as for a designed surface drawn over it. The ground
        next to the roads is refined to about a quarter of the carriageway, coarser when that would overrun the
        triangle budget."""
        cuts = self._synthetic_cuts
        if not cuts:
            return
        if budget:
            ground_now = sum(len(m[4]) for m in meshes if m[2] in ("surface", "raster"))
            design_now = sum(len(m[4]) for m in meshes if m[2] not in ("surface", "raster"))
            room = max(budget - ground_now - design_now, budget // 10)
            area_sum = 0.0
            for xyz, faces, _t in cuts:
                tri = np.asarray(xyz, float)[np.asarray(faces)][:, :, :2]
                u, v = tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]
                area_sum += float(np.abs(u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0]).sum() / 2.0)
            floor = math.sqrt(2.0 * area_sum / room) if room > 0 else 0.0     # target edge that fits the room left
            if any(t < floor for _x, _f, t in cuts):
                cuts = [(x, f, max(t, floor)) for x, f, t in cuts]
                if fb:
                    fb.pushInfo(f"Ground next to the roads refined to about {floor:.1f} (triangle budget {budget:,}).")
        offsets = np.cumsum([0] + [len(x) for x, _f, _t in cuts[:-1]])
        footprint = (np.vstack([x for x, _f, _t in cuts]), np.vstack([f + o for (_x, f, _t), o in zip(cuts, offsets)]))
        footprint_index = TinIndex(*footprint)
        for index, mesh in enumerate(meshes):
            if mesh[2] not in ("surface", "raster"):
                continue
            gxyz, gfaces = mesh[3], mesh[4]
            original = (np.asarray(gxyz, float), np.asarray(gfaces, np.int64))
            cap = edge_refinement_cap(budget, meshes, index, len(gfaces))
            for xyz, faces, target in cuts:
                gxyz, gfaces = refine_near(gxyz, gfaces, (xyz, faces), target)
                gxyz, gfaces = refine_edges(gxyz, gfaces, (xyz, faces), max_faces=cap)
            under = footprint_index.sample(gxyz)
            inside = np.isfinite(under)
            removed = inside[gfaces].all(axis=1)
            snapped = gxyz.copy()
            snapped[inside, 2] = np.minimum(snapped[inside, 2], under[inside] - GROUND_CLEARANCE)
            meshes[index] = (*mesh[:3], snapped, gfaces, *mesh[5:])
            if removed.any():
                # the hidden "before" copy only has to show the ground under the roads: the original
                # triangles there, not the refinement the cut edges need (which can run to millions)
                oxyz, ofaces = original
                centroid = oxyz[ofaces].mean(axis=1)
                below = np.isfinite(footprint_index.sample(centroid[:, :2]))
                for corner in range(3):
                    below |= np.isfinite(footprint_index.sample(oxyz[ofaces[:, corner], :2]))
                uxyz, ufaces, _u = _compact(oxyz, ofaces[below])
                unders.append((mesh[0], mesh[1], uxyz, ufaces, mesh[5]))
                keep = gfaces[~removed]
                if len(keep):
                    kxyz, keep, _used = _compact(snapped, keep)
                    meshes[index] = (*mesh[:3], kxyz, keep, *mesh[5:])

    def _vegetation(self, p, c, fb, crs, area, meshes, extra_footprint=None):
        """Plants from the vegetation layers: polygons are planted on a jittered grid, points are single plants. They stay clear
        of the designs, stand on the ground and are thinned to a quarter of the triangle budget. Returns (xyz, heights,
        crowns) in output units, or None."""
        layers = self.parameterAsLayerList(p, "VEGETATION", c)
        if not layers:
            return None
        spacing = self.parameterAsDouble(p, "VEG_SPACING", c)
        height = self.parameterAsDouble(p, "VEG_HEIGHT", c)
        clear = self.parameterAsDouble(p, "VEG_CLEAR", c)
        style = self.parameterAsEnum(p, "VEG_STYLE", c) if "VEG_STYLE" in p else 0
        limit = veg.limit_for(int(self.parameterAsDouble(p, "MAX_TRIANGLES", c)), style)
        grounds = [TinIndex(m[3], m[4]) for m in meshes if m[2] in ("surface", "raster")]
        if not grounds:
            fb.pushWarning("Vegetation needs a ground surface to stand on; no plants drawn.")
            return None
        chunks, planted_by, seed = [], {}, 0
        for layer in layers:
            kind = QgsWkbTypes.geometryType(layer.wkbType())
            if kind not in (QgsWkbTypes.GeometryType.PolygonGeometry, QgsWkbTypes.GeometryType.PointGeometry):
                fb.pushWarning(f"Vegetation layer '{layer.name()}' is a line layer: use polygons (planted) or points (single plants).")
                continue
            transform = QgsCoordinateTransform(layer.crs(), crs, QgsProject.instance())
            rect = QgsCoordinateTransform(crs, layer.crs(), QgsProject.instance()).transformBoundingBox(QgsRectangle(*area.box[:2], *area.box[2:]))
            count = 0
            for feature in layer.getFeatures(QgsFeatureRequest().setFilterRect(rect)):
                geometry = QgsGeometry(feature.geometry())
                if geometry.isEmpty():
                    continue
                geometry.transform(transform)
                for part in geometry.constParts():
                    if kind == QgsWkbTypes.GeometryType.PointGeometry:
                        found = np.array([[part.x(), part.y()]], float)
                    else:
                        rings = [np.array([[v.x(), v.y()] for v in part.exteriorRing()], float)]
                        rings += [np.array([[v.x(), v.y()] for v in part.interiorRing(i)], float) for i in range(part.numInteriorRings())]
                        seed += 1
                        found = veg.scatter(rings, spacing, seed, area.box[:4])
                    if len(found):
                        chunks.append(found)
                        count += len(found)
            planted_by[layer.name()] = count
        points = np.vstack(chunks) if chunks else np.empty((0, 2))
        points = points[area.keep_points(points)] if len(points) else points
        planted = len(points)
        designs = [m for m in meshes if m[2] == "design"]
        if extra_footprint is not None:
            designs = designs + [(None, None, "design", extra_footprint[0], extra_footprint[1])]
        if designs and len(points):
            offsets = np.cumsum([0] + [len(m[3]) for m in designs[:-1]])
            footprint = TinIndex(np.vstack([m[3] for m in designs]), np.vstack([m[4] + o for m, o in zip(designs, offsets)]))
            points = points[veg.clear_of(points, footprint, clear)]
        near_designs = planted - len(points)
        z = np.full(len(points), np.nan)
        for ground in grounds:
            missing = np.isnan(z)
            if not missing.any():
                break
            z[missing] = sample_tin(ground, points[missing])
        standing = np.isfinite(z)
        points, z = points[standing], z[standing]
        off_ground = planted - near_designs - len(points)
        total = len(points)
        keep = veg.thin(total, limit, 1)
        points, z = points[keep], z[keep]
        kinds = veg.plant_kinds(len(points), style, 11)
        metres = LINEAR_UNITS[HORIZONTAL_UNITS.get(crs.mapUnits(), "meter").lower()][0]
        heights, crowns = veg.plant_sizes(kinds, spacing, height, 1.0 / metres if metres else 1.0, 7)
        detail = ", ".join(f"{name}: {n:,}" for name, n in planted_by.items())
        shrubs = int((kinds == veg.SHRUB).sum())
        fb.pushInfo(f"Vegetation ({veg.STYLES[style].lower()}): {len(points) - shrubs:,} grass clumps and {shrubs:,} shrubs ({detail}), kept {clear:g} clear of roads and designs"
                    + (f"; {near_designs:,} removed near them" if near_designs else "")
                    + (f"; {off_ground:,} outside the ground surface left out" if off_ground else "") + ".")
        if total > limit:
            fb.pushWarning(f"Vegetation thinned from {total:,} to {limit:,} plants (a quarter of the triangle budget; a grass clump is "
                           f"{veg.PLANT_TRIANGLES[veg.GRASS]} triangles, a shrub {veg.PLANT_TRIANGLES[veg.SHRUB]}). Raise the budget or the spacing to choose.")
        if not len(points):
            return None
        return np.column_stack([points, z]), heights, crowns, kinds

    def _other_roads(self, p, c, fb, crs, method, params, unit):
        """Centrelines (name, xyz in the output CRS, stations, at grade) of the roads from the other LandXML files and line
        layers. A LandXML alignment with a design profile keeps it; anything else is built on the smoothed ground."""
        from .landxml.geometry import read_alignments

        found = []
        for extra in [f for f in (self.parameterAsFileList(p, "EXTRA_LANDXML", c) or []) if f]:
            if not os.path.isfile(extra):
                raise QgsProcessingException(f"Other road file not found: {extra}")
            profiled = {}
            for name, start, _e, stored in centerlines_3d(extra, 2.0, None, fb.pushInfo, fb.isCanceled, max_step=2.0):
                profiled[name] = (start, stored)
            alignments, _unsupported = read_alignments(extra, 2.0)
            for item in alignments:
                name = item["name"]
                if name in profiled:
                    start, stored = profiled[name]
                    at_grade = False
                else:
                    plan = np.asarray(item["points"], float)[:, :2]
                    plan = _densify(plan[np.r_[True, np.hypot(*np.diff(plan, axis=0).T) > 1e-6]], 2.0)
                    stored = np.column_stack([plan, np.zeros(len(plan))])
                    start, at_grade = float(item.get("sta_start") or 0.0), True
                centre = transform_vertices(stored, method=method, **params)
                stations = start + np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(stored[:, :2], axis=0).T))])
                found.append((name, centre, stations, at_grade))
            fb.pushInfo(f"{os.path.basename(extra)}: {len(alignments)} alignment(s), {len(profiled)} with a design profile.")
        for layer in self.parameterAsLayerList(p, "DRIVE_LINES", c):
            if QgsWkbTypes.geometryType(layer.wkbType()) != QgsWkbTypes.GeometryType.LineGeometry:
                fb.pushWarning(f"Road layer '{layer.name()}' is not a line layer; skipped.")
                continue
            transform = QgsCoordinateTransform(layer.crs(), crs, QgsProject.instance())
            parts = []
            for feature in layer.getFeatures():
                geometry = QgsGeometry(feature.geometry())
                if geometry.isEmpty():
                    continue
                geometry.transform(transform)
                parts += [np.array([[v.x(), v.y()] for v in part], float) for part in geometry.constParts()]
            for k, plan in enumerate(parts):
                plan = plan[np.r_[True, np.hypot(*np.diff(plan, axis=0).T) > 1e-6]] if len(plan) > 1 else plan
                if len(plan) < 2:
                    continue
                plan = _densify(plan, 2.0)
                stations = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(plan, axis=0).T))])
                found.append((layer.name() if len(parts) == 1 else f"{layer.name()} {k + 1}",
                              np.column_stack([plan, np.zeros(len(plan))]), stations, True))
        return found

    def _waterways(self, p, c, fb, crs, area, meshes, writer, unit_label):
        """Ribbons along the waterway lines: each line is draped on the ground, the level never rises downstream (the
        line is digitised in the flow direction) and the strip is flat across."""
        layers = self.parameterAsLayerList(p, "WATERWAYS", c)
        if not layers:
            return
        width = self.parameterAsDouble(p, "WATER_WIDTH", c)
        grounds = [TinIndex(m[3], m[4]) for m in meshes if m[2] in ("surface", "raster")]
        if not grounds:
            fb.pushWarning("Waterways need a ground surface to follow; no water drawn.")
            return
        pieces, length, flipped = [], 0.0, 0
        for layer in layers:
            if QgsWkbTypes.geometryType(layer.wkbType()) != QgsWkbTypes.GeometryType.LineGeometry:
                fb.pushWarning(f"Waterway layer '{layer.name()}' is not a line layer; skipped.")
                continue
            transform = QgsCoordinateTransform(layer.crs(), crs, QgsProject.instance())
            rect = QgsCoordinateTransform(crs, layer.crs(), QgsProject.instance()).transformBoundingBox(QgsRectangle(*area.box[:2], *area.box[2:]))
            for feature in layer.getFeatures(QgsFeatureRequest().setFilterRect(rect)):
                geometry = QgsGeometry(feature.geometry())
                if geometry.isEmpty():
                    continue
                geometry.transform(transform)
                for part in geometry.constParts():
                    line = wtr.densify(np.array([[v.x(), v.y()] for v in part], float), max(width, 1.0))
                    if len(line) < 2:
                        continue
                    z = np.full(len(line), np.nan)
                    for ground in grounds:
                        missing = np.isnan(z)
                        if not missing.any():
                            break
                        z[missing] = sample_tin(ground, line[missing])
                    line, z, turned = wtr.orient_downhill(line, z)          # water runs downhill, whichever way the line was drawn
                    flipped += int(turned)
                    # only the stretches over the ground surface are drawn; a gap splits the river into pieces
                    on = np.isfinite(z)
                    start = 0
                    while start < len(line):
                        if not on[start]:
                            start += 1
                            continue
                        stop = start
                        while stop + 1 < len(line) and on[stop + 1]:
                            stop += 1
                        if stop > start:
                            seg = line[start:stop + 1]
                            xyz, faces = wtr.ribbon(seg, wtr.downstream_levels(z[start:stop + 1]), width)
                            if len(faces):
                                pieces.append((xyz, faces))
                                length += float(np.hypot(*np.diff(seg, axis=0).T).sum())
                        start = stop + 1
        if not pieces:
            fb.pushWarning("No waterway runs over the ground surface of the scene; no water drawn.")
            return
        offsets = np.cumsum([0] + [len(x) for x, _f in pieces[:-1]])
        xyz = np.vstack([x for x, _f in pieces])
        faces = np.vstack([f + o for (_x, f), o in zip(pieces, offsets)])
        style = ss.resolve(ss.parse_style("plain #4f9fd6"), None, unit_label)
        style["classes"][0]["label"] = "Waterway"
        writer.surface(f"water{len(writer.scene['surfaces'])}", "Waterway", "water", xyz, faces,
                       np.tile(np.array([0x4f, 0x9f, 0xd6], np.uint8), (len(xyz), 1)), style, opacity=0.78, lift=0.05)
        fb.pushInfo(f"Waterways: {length:,.0f} of line drawn as a {width:g} wide ribbon; the level never rises downstream"
                    + (f" ({flipped} line{'s' if flipped != 1 else ''} turned round to run downhill)." if flipped else "."))

    # ------------------------------------------------------------------ run
    def processAlgorithm(self, p, c, fb):
        path = self.parameterAsFile(p, "INPUT", c)
        if path and not os.path.isfile(path):
            raise QgsProcessingException("The LandXML file does not exist.")
        method, crs, params, doc = self._crs_and_method(p, c, fb, path)
        surfaces = parse_surface_list(self.parameterAsString(p, "SURFACES", c))
        rasters = self.parameterAsLayerList(p, "RASTERS", c)
        if not surfaces and not rasters:
            if path and read_catalog(path).surfaces:
                # nothing chosen: a finished design (ground and a top surface) is shown as ground and road
                from .landxml.road_paint import default_surfaces
                surfaces, note = default_surfaces(read_catalog(path).surfaces)
                if note and not any(read_catalog(path).design_profiles.values()):     # a road style needs a profile
                    surfaces = [(name, "", "") for name in read_catalog(path).surfaces]
                elif note:
                    fb.pushInfo(note)
            elif not path:
                raise QgsProcessingException("Choose LandXML surfaces or DEM rasters to render.")
        if surfaces and not path:
            raise QgsProcessingException("LandXML surfaces need the LandXML file.")
        horizontal = HORIZONTAL_UNITS.get(crs.mapUnits())
        if horizontal is None:
            raise QgsProcessingException("3D scenes need an output CRS in metres, feet or US survey feet.")
        chosen = VERTICAL_UNITS[self.parameterAsEnum(p, "VERTICAL_UNIT", c)][1]
        vertical = (doc.vertical_unit if doc is not None else None) or chosen
        if not vertical or vertical.lower() not in LINEAR_UNITS:
            raise QgsProcessingException("The elevation unit is unknown. Choose Vertical unit explicitly; it is never inferred from the CRS.")
        if doc and doc.vertical_unit and chosen and LINEAR_UNITS[chosen.lower()][0] != LINEAR_UNITS[vertical.lower()][0]:
            raise QgsProcessingException("The chosen vertical unit contradicts the LandXML declaration.")
        vertical_factor = (LINEAR_UNITS[vertical.lower()][0] / LINEAR_UNITS[horizontal.lower()][0]
                           if horizontal and vertical.lower() in LINEAR_UNITS else 1.0)
        unit_label = LINEAR_UNITS.get(vertical.lower(), (1, "m"))[1]
        intervals = parse_intervals(self.parameterAsString(p, "CONTOURS", c))
        self._axis = None
        self._corridor_name = None
        self._synthetic_extra = {}
        self._synthetic_structures = None
        self._synthetic_groups = {}
        self._synthetic_views = []
        self._synthetic_cuts = []
        self._synthetic_labels = []
        area = self._area(p, c, path, method, params, crs, fb)
        corridor_axis = self._axis
        budget = int(self.parameterAsDouble(p, "MAX_TRIANGLES", c))

        # ---- surfaces in output coordinates
        meshes = []        # (id, name, role, xyz, faces, style, depth)
        names = read_catalog(path).surfaces if path else []
        raw_box = _inverse_box(area.box, method, params) if area else None
        if raw_box:
            raw_box = (min(raw_box[0], raw_box[2]), min(raw_box[1], raw_box[3]), max(raw_box[0], raw_box[2]), max(raw_box[1], raw_box[3]))
        loaded = {}

        def load(name):
            if name not in loaded:
                try:
                    xyz, faces, meta = read_tin(path, name, cancel=fb.isCanceled, bounds=raw_box)
                except ValueError as exc:
                    raise QgsProcessingException(f"{name}: {exc}") from exc
                xyz = transform_vertices(xyz, method=method, **params)
                if area:
                    faces = faces[area.keep_faces(xyz, faces)]
                    if not len(faces):
                        raise QgsProcessingException(f"Surface '{name}' has no triangles in the area.")
                    xyz, faces, _used = _compact(xyz, faces)
                loaded[name] = (xyz, faces)
            return loaded[name]

        cutouts = {}      # existing surface → designs drawn over it
        road_without_ground = []   # finished roads with no 'over': they cut through every other LandXML surface
        # A finished road drawn without 'over' is set over the first other surface, so the ground is cut
        # away to its daylight lines instead of covering it in cuts.
        plain_names = [requested for requested, style_text, over in surfaces if not style_text.strip().lower().startswith("road")]
        surfaces = [(requested, style_text, over or (plain_names[0] if style_text.strip().lower().startswith("road") and plain_names else ""))
                    for requested, style_text, over in surfaces]
        for k, (requested, style_text, over) in enumerate(surfaces):
            name = match_name(names, requested, "surface")
            xyz, faces = load(name)
            try:
                style = ss.parse_style(style_text, "elevation") if style_text else \
                    {"attribute": "elevation", "breaks": [], "colors": [SURFACE_COLOURS[k % len(SURFACE_COLOURS)]], "labels": ["Surface"]}
            except ValueError as exc:
                raise QgsProcessingException(str(exc)) from exc
            depth = None
            if style["attribute"] == "depth" or over:
                if not over:
                    raise QgsProcessingException(f"'{requested} = depth' needs 'over <existing surface>'.")
                exyz, efaces = load(match_name(names, over, "surface"))
                depth = xyz[:, 2] - sample_tin((exyz, efaces), xyz)
            meshes.append((f"s{k + 1}", name, "design" if depth is not None or style["attribute"] == "road" else "surface",
                           xyz, faces, style, depth))
            if over:
                cutouts.setdefault(match_name(names, over, "surface"), []).append((xyz, faces))
            elif style["attribute"] == "road":
                road_without_ground.append((xyz, faces))

        # ground under a design drawn over it is left out, and ground points just inside the design's edge
        # take the design level, so the ground cannot show through the design
        for mesh in meshes:
            if mesh[5]["attribute"] != "road" and mesh[2] != "design":
                cutouts.setdefault(mesh[1], []).extend(road_without_ground)
        unders = []        # ground removed under designs, kept for the viewer's before/after switch
        for index, mesh in enumerate(meshes):
            if mesh[1] not in cutouts:
                continue
            base, faces = mesh[3], mesh[4]
            cap = edge_refinement_cap(budget, meshes, index, len(faces))
            for dxyz, dfaces in cutouts[mesh[1]]:          # ground triangles across a design's edge are split finely,
                base, faces = refine_edges(base, faces, (dxyz, dfaces), max_faces=cap)   # so the cut edge is not jagged, within the budget
            mesh = (*mesh[:3], base, faces, *mesh[5:])
            xyz = base.copy()
            removed = np.zeros(len(faces), bool)
            for dxyz, dfaces in cutouts[mesh[1]]:
                under = sample_tin((dxyz, dfaces), mesh[3])
                inside = np.isfinite(under)
                removed |= inside[faces].all(axis=1)
                # ground above the design comes down to it (so it cannot show through); ground below stays,
                # so a wall's foot does not pull the ground up into spikes
                xyz[inside, 2] = np.minimum(xyz[inside, 2], under[inside] - GROUND_CLEARANCE)
            if removed.any():
                uxyz, ufaces, _u = _compact(mesh[3], faces[removed])
                unders.append((mesh[0], mesh[1], uxyz, ufaces, mesh[5]))
            keep = faces[~removed]
            if len(keep):
                xyz, keep, _used = _compact(xyz, keep)
                meshes[index] = (*mesh[:3], xyz, keep, *mesh[5:])
        try:
            raster_style = ss.parse_style(self.parameterAsString(p, "RASTER_STYLE", c), "elevation")
        except ValueError as exc:
            raise QgsProcessingException(str(exc)) from exc
        for k, layer in enumerate(rasters):
            if area is None:
                e = QgsCoordinateTransform(layer.crs(), crs, QgsProject.instance()).transformBoundingBox(layer.extent())
                area = Area((e.xMinimum(), e.yMinimum(), e.xMaximum(), e.yMaximum()))
            xyz, faces = raster_mesh(layer, crs, area, max(budget // max(len(rasters) + len(meshes), 1), 10_000), fb, vertical, VERTICAL_UNITS[self.parameterAsEnum(p, "RASTER_VERTICAL_UNIT", c)][1])
            meshes.append((f"r{k + 1}", layer.name(), "raster", xyz, faces, raster_style, None))
        wanted_roads = self._road_names(p, c, fb)
        built, outside = 0, []
        self._built_roads = []
        self._synthetic_paths = []
        finished = [m for m in meshes if m[5].get("attribute") == "road"]       # finished roads from the file
        for synthetic_name in wanted_roads:
            covering = self._finished_cover(path, method, params, synthetic_name, finished, fb) if finished else None
            if covering:
                fb.pushInfo(f"'{synthetic_name}': the finished road '{covering}' already covers it, so no feasibility "
                            "road is generated there (two road surfaces in one place flicker in the viewer). Untick "
                            f"'Generate a feasibility road', or leave '{covering}' out, to choose one.")
                continue
            try:
                self._synthetic(p, c, fb, path, method, params, area, meshes, unders, vertical_factor, synthetic_name,
                                first=not built, horizontal_unit=horizontal, vertical_unit=vertical, station_unit=doc.horizontal_unit)
                built += 1
                self._built_roads.append(synthetic_name)
            except _OutsideArea as error:          # one of several roads may lie beyond a limited area
                outside.append(str(error))
        beyond = []
        others = self._other_roads(p, c, fb, crs, method, params, horizontal)
        for source in others:
            try:
                self._synthetic(p, c, fb, path, method, params, area, meshes, unders, vertical_factor, source[0],
                                first=not built, horizontal_unit=horizontal, vertical_unit=vertical,
                                station_unit=horizontal, source=source)
                built += 1
                self._built_roads.append(source[0])
            except _OutsideArea:                        # another road file can reach well beyond the scene
                beyond.append(source[0])
        if beyond:
            fb.pushInfo("Other roads outside the scene area, left out: " + ", ".join(f"'{n}'" for n in beyond) + ".")
        if not wanted_roads and not self._built_roads and path and read_catalog(path).alignments and not finished:
            fb.pushInfo("Terrain scene only: no feasibility road generated (tick 'Generate a feasibility road' and "
                        "choose its alignments to build one; the scene-area alignment only limits the area).")
        elif built:
            fb.pushInfo(f"Feasibility roads generated: {built} of {len(wanted_roads) + len(others)} ("
                        + ", ".join(f"'{n}'" for n in self._built_roads) + ").")
        if outside:
            if not built:
                raise QgsProcessingException(" ".join(outside) + " Widen the area, or check the coordinate order.")
            fb.pushWarning("Skipped: " + " ".join(outside) + " (the scene area is limited by the stations, "
                           "corridor or extent chosen).")
        self._cut_synthetic(meshes, unders, budget, fb)
        if not meshes:
            raise QgsProcessingException(
                "Nothing to render: the file has no TIN surface in the area, and no DEM or raster was given. Add the "
                "ground under 'Rasters' (a DEM layer), choose the corridor's LandXML (it carries its surfaces and EG), "
                "or turn on the synthetic corridor with a ground to run it over.")
        total = sum(len(m[4]) for m in meshes)
        if total > budget:
            fb.pushWarning(f"The scene has {total:,} triangles, above the budget of {budget:,}; the viewer may be slow. "
                           "Choose a smaller area.")

        all_xyz = np.vstack([m[3] for m in meshes])
        if area is None:
            area = Area((all_xyz[:, 0].min(), all_xyz[:, 1].min(), all_xyz[:, 0].max(), all_xyz[:, 1].max()))
        origin = [round(float(all_xyz[:, 0].mean())), round(float(all_xyz[:, 1].mean())), round(float(all_xyz[:, 2].min()))]
        folder = self.parameterAsString(p, "OUTPUT_FOLDER", c)
        title = self.parameterAsString(p, "TITLE", c).strip() or (os.path.splitext(os.path.basename(path))[0] if path else "3D scene")
        writer = SceneWriter(folder, origin, {"horizontal": horizontal or "", "vertical": vertical},
                             {"authid": crs.authid(), "wkt": crs.toWkt()},
                             {"file": os.path.basename(path) if path else "", "surfaces": [m[1] for m in meshes]},
                             self.parameterAsDouble(p, "EXAGGERATION", c))
        writer.scene["title"] = title
        writer.scene["station_unit"] = doc.horizontal_unit if doc else horizontal
        road_path = self._road_path(path, method, params, fb) if path and any(
            m[5]["attribute"] == "road" for m in meshes) else None
        if road_path is None and any(m[5]["attribute"] == "road" and m[0] not in getattr(self, "_synthetic_extra", {})
                                     for m in meshes):
            raise QgsProcessingException("A road style needs an alignment with a vertical profile in the LandXML file.")
        designs = [m[0] for m in meshes if m[2] == "design"]
        for surface_id, name, role, xyz, faces, style, depth in meshes:
            if style["attribute"] == "road" and surface_id in getattr(self, "_synthetic_extra", {}):
                extra = self._synthetic_extra[surface_id]
                station, offset = extra["station"], extra["offset"]
            elif style["attribute"] == "road":
                station, offset = station_offset(xyz, road_path[1][:, :2], road_path[2], max_distance=250.0)
                far = np.isnan(offset)                      # far from the road: verge colours
                station, offset = np.where(far, 0.0, station), np.where(far, 1e6, offset)
                if style.get("design"):
                    offset, style = self._design_paint(path, method, params, xyz, faces, station, offset, far, style,
                                                       road_path, horizontal, vertical_factor, fb)
            if style["attribute"] == "road":
                slope = np.zeros(len(xyz))
                np.maximum.at(slope, faces.ravel(), np.repeat(ss.triangle_values(xyz, faces, "slope", None, vertical_factor), 3))
                resolved = ss.resolve(style, None, LINEAR_UNITS[horizontal.lower()][1])
                writer.surface(surface_id, name, role, xyz, faces, ss.road_colors(offset, slope, style), resolved, depth,
                               extra={"station": station, "offset": offset})
                continue
            values = ss.triangle_values(xyz, faces, style["attribute"], depth, vertical_factor)
            resolved = ss.resolve(style, values, unit_label)
            mesh = ss.mesh_colors(xyz, faces, resolved, depth, vertical_factor)
            writer.surface(surface_id, name, role, *mesh[:3], resolved, mesh[3])
        merged = {}                       # one hidden "under" surface per ground, however many designs cut it
        for base_id, base_name, uxyz, ufaces, style in unders:
            if base_id in merged:
                _n, oxyz, ofaces, _s = merged[base_id]
                uxyz, ufaces = np.vstack([oxyz, uxyz]), np.vstack([ofaces, ufaces + len(oxyz)])
            merged[base_id] = (base_name, uxyz, ufaces, style)
        for base_id, (base_name, uxyz, ufaces, style) in merged.items():
            values = ss.triangle_values(uxyz, ufaces, style["attribute"], None, vertical_factor) \
                if style["attribute"] not in ("depth", "road") else None
            resolved = ss.resolve(style, values, unit_label) if values is not None else \
                ss.resolve(ss.parse_style("plain #cfd8c4"), None, unit_label)
            mesh = ss.mesh_colors(uxyz, ufaces, resolved, None, vertical_factor)
            writer.surface(f"{base_id}_under", f"{base_name} (under the design)", "existing_under", *mesh[:3], resolved,
                           visible=False, pair={"before": [f"{base_id}_under"], "after": designs})
        written_paths = set()

        # ---- contours
        for surface_id, name, role, xyz, faces, _style, _depth in meshes:
            interval = intervals.get(name, intervals.get("*", 0.0)) if role != "raster" else \
                self.parameterAsDouble(p, "RASTER_CONTOURS", c)
            if interval <= 0:
                continue
            low, high = xyz[:, 2].min(), xyz[:, 2].max()
            levels = np.arange(math.ceil(low / interval) * interval, high, interval)
            if len(levels) > 400:
                fb.pushWarning(f"{name}: {len(levels)} contour levels; the interval was doubled until there are at most 400.")
                while len(levels) > 400:
                    interval *= 2
                    levels = np.arange(math.ceil(low / interval) * interval, high, interval)
            for level in levels:
                index = abs(round(level / interval) % 5) == 0
                for line in level_lines(xyz, faces, float(level)):
                    writer.line("index_contour" if index else "contour", f"{name} {level:g}", line,
                                {"surface": name, "level": float(level)},
                                color="#6b5a45" if index else "#8f7f6a", width=2 if index else 1, lift=0.05)
        # drape onto the first surface
        # drape on the designs first, then the other surfaces in the order given
        drapes = [TinIndex(m[3], m[4]) for m in meshes if m[2] == "design"] + [TinIndex(m[3], m[4]) for m in meshes if m[2] != "design"]

        def drape_points(points):
            z = np.full(len(points), np.nan)
            for tin in drapes:
                missing = np.isnan(z)
                if not missing.any():
                    break
                z[missing] = sample_tin(tin, points[missing])
            if np.isnan(z).all():
                return None
            fill = np.nanmean(z) if np.isnan(z).any() else 0.0
            return np.column_stack([points[:, 0], points[:, 1], np.where(np.isnan(z), fill, z)])

        size = math.hypot(area.box[2] - area.box[0], area.box[3] - area.box[1])
        step = max(size / 800.0, 0.5)

        def over_surface(points):
            """Where a drive path has ground or a design under it: elsewhere the camera would hang in the air."""
            found = np.zeros(len(points), bool)
            for tin in drapes:
                found |= np.isfinite(sample_tin(tin, np.asarray(points)[:, :2]))
            return found

        # ---- LandXML linework
        if path and self.parameterAsBool(p, "ALIGNMENTS", c) and read_catalog(path).alignments:
            profiled = {name: (start_, stored) for name, start_, _e, stored in centerlines_3d(path, 2.0, None, fb.pushInfo, fb.isCanceled, max_step=5.0)}
            every = self.parameterAsDouble(p, "STATION_LABELS", c)
            for name, _desc, sta0, _sta1, parts, _unsupported, distances in _alignment_parts(path, 2.0):
                pts = merge_parts(parts)
                if len(pts) < 2:
                    continue
                if name in profiled:
                    first_station, stored = profiled[name]
                    line3 = transform_vertices(stored, method=method, **params)
                    along = first_station + np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(stored[:, :2], axis=0).T))])
                    inside = area.keep_points(line3) & over_surface(line3)
                    for run in np.split(np.arange(len(line3)), np.flatnonzero(np.diff(inside.astype(int))) + 1):
                        if inside[run[0]] and len(run) > 1:      # paths for the viewer's drive-through
                            writer.path(name, line3[run], along[run], doc.horizontal_unit)
                            written_paths.add(name)
                else:
                    plan = transform_vertices(np.array([[x, y, 0.0] for x, y in pts]), method=method, **params)
                    line3 = drape_points(_densify(plan, step))
                    if line3 is None:
                        continue
                for run in _runs_inside(line3, area):
                    writer.line("alignment", name, run, {"alignment": name, "profile": name in profiled},
                                color="#c2185b" if name in profiled else "#7a3b5e", width=3, lift=0.15)
                    if name not in profiled and name not in written_paths and len(run) > 1 \
                            and name not in {item[0] for item in getattr(self, "_synthetic_paths", [])}:
                        # a road without a profile can still be driven: on the ground, smoothed
                        points3, stations3 = ground_drive_path(run)
                        writer.path(f"{name} (on the ground)", points3, stations3, doc.horizontal_unit if doc else None)
                        written_paths.add(name)
                if every > 0 and sta0 not in (None, ""):
                    plan = transform_vertices(np.array([[x, y, 0.0] for x, y in pts]), method=method, **params)
                    start = float(sta0)
                    raw = np.array(pts, float)
                    cum = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(raw[:, :2], axis=0).T))])
                    first = math.ceil(start / every) * every
                    for station in np.arange(first, start + cum[-1] + 1e-9, every):
                        d = station - start
                        x = np.interp(d, cum, plan[:, 0])
                        y = np.interp(d, cum, plan[:, 1])
                        point = drape_points(np.array([[x, y]]))
                        if point is not None and area.keep_points(point[:, :2])[0]:
                            text = station_label(station, doc.horizontal_unit if doc else None)
                            writer.label(text[:-3] if text.endswith(".00") else text, point[0], 1.0, "station")
        if path and self.parameterAsBool(p, "FEATURE_LINES", c):
            from .landxml.features import read_line_features
            from .landxml.parser import load_document

            records, _warnings = read_line_features(load_document(path).root)
            for record in records:
                points = np.asarray(record.points, float)
                if points.ndim != 2 or len(points) < 2:
                    continue
                if points.shape[1] < 3:
                    points = np.column_stack([points, np.zeros(len(points))])
                    points = transform_vertices(points, method=method, **params)
                    points = drape_points(_densify(points, step))
                    if points is None:
                        continue
                else:
                    points = transform_vertices(points[:, :3], method=method, **params)
                kind = "breakline" if record.kind == "Breakline" else "feature_line"
                for run in _runs_inside(points, area):
                    writer.line(kind, record.name or kind, run, {"code": record.feature_code or ""},
                                color="#a6611a" if kind == "breakline" else "#00897b", width=2, lift=0.1)
        # ---- QGIS vector layers (polygons raised to solids when a height is given)
        extrude_field = self.parameterAsString(p, "EXTRUDE_FIELD", c).strip()
        default_height = self.parameterAsDouble(p, "EXTRUDE_HEIGHT", c)
        solids = []
        palette = ["#37474f", "#8d6e63", "#2e7d32", "#1565c0", "#c62828", "#6a1b9a", "#ef6c00", "#00838f", "#9e9d24", "#5d4037"]
        for layer_index, layer in enumerate(self.parameterAsLayerList(p, "VECTORS", c)):
            transform = QgsCoordinateTransform(layer.crs(), crs, QgsProject.instance())
            rect = QgsCoordinateTransform(crs, layer.crs(), QgsProject.instance()).transformBoundingBox(QgsRectangle(*area.box[:2], *area.box[2:]))
            has_z = QgsWkbTypes.hasZ(layer.wkbType())
            count = 0
            # a CAD layer field (DXF, DWG exports) splits the layer into its own toggles; colours from the QGIS style
            cad_field = next((f for f in layer.fields().names() if f.lower() == "layer"), None)
            colours = {}
            renderer = layer.renderer()
            try:
                if hasattr(renderer, "categories") and renderer.classAttribute() == cad_field:
                    colours = {str(cat.value()): cat.symbol().color().name() for cat in renderer.categories()}
                elif hasattr(renderer, "symbol") and renderer.symbol() is not None:
                    colours = {None: renderer.symbol().color().name()}
            except (AttributeError, TypeError):
                colours = {}
            seen = {}

            def layer_style(feature):
                value = str(feature[cad_field]) if cad_field else None
                name = f"{layer.name()}: {value}" if cad_field else layer.name()
                if name not in seen:
                    seen[name] = colours.get(value) or (None if cad_field else colours.get(None)) or palette[(layer_index + len(seen)) % len(palette)]
                return name, seen[name]

            for feature in layer.getFeatures(QgsFeatureRequest().setFilterRect(rect)):
                geometry = QgsGeometry(feature.geometry())
                if geometry.isEmpty():
                    continue
                geometry.transform(transform)
                kind = QgsWkbTypes.geometryType(geometry.wkbType())
                line_name, line_colour = layer_style(feature)
                parts = []
                if kind == QgsWkbTypes.GeometryType.LineGeometry:
                    parts = [list(part) for part in geometry.constParts()]
                elif kind == QgsWkbTypes.GeometryType.PolygonGeometry:
                    for part in geometry.constParts():
                        parts.append(list(part.exteriorRing()))
                        parts += [list(part.interiorRing(i)) for i in range(part.numInteriorRings())]
                height = default_height
                if extrude_field and extrude_field in feature.fields().names():
                    try:
                        height = float(feature[extrude_field])
                    except (TypeError, ValueError):
                        height = default_height
                if kind == QgsWkbTypes.GeometryType.PointGeometry:        # posts and poles
                    pole = height if height > 0 else 6.0
                    for point in geometry.constParts():
                        xy = np.array([[point.x(), point.y()]], float)
                        if not area.keep_points(xy)[0]:
                            continue
                        ground = drape_points(xy)
                        if ground is None:
                            continue
                        bxyz, bfaces = extrude(np.array([[-0.2, -0.2], [0.2, -0.2], [0.2, 0.2], [-0.2, 0.2]]) + xy, ground[0, 2], pole)
                        if len(bfaces):
                            solids.append((bxyz, bfaces + sum(len(x) for x, _f in solids)))
                            count += 1
                    continue
                if kind == QgsWkbTypes.GeometryType.PolygonGeometry and height > 0:
                    for part in geometry.constParts():
                        ring = np.array([[v.x(), v.y()] for v in part.exteriorRing()], float)
                        if not area.keep_points(ring).any():
                            continue
                        ground = drape_points(ring)
                        base = float(np.nanmin(ground[:, 2])) if ground is not None else origin[2]
                        bxyz, bfaces = extrude(ring, base, height)
                        if len(bfaces):
                            solids.append((bxyz, bfaces + sum(len(x) for x, _f in solids)))
                            count += 1
                    continue
                for vertices in parts:
                    points = np.array([[v.x(), v.y(), v.z() if has_z else 0.0] for v in vertices], float)
                    if len(points) < 2:
                        continue
                    if not has_z or np.isnan(points[:, 2]).all():
                        points = drape_points(_densify(points[:, :2], step))
                        if points is None:
                            continue
                    for run in _runs_inside(points, area):
                        writer.line(line_name if cad_field else "vector", line_name, run, {"layer": layer.name()},
                                    color=line_colour, width=2, lift=0.2)
                        count += 1
            fb.pushInfo(f"{layer.name()}: {count:,} lines or solids.")
        if solids:
            sxyz = np.vstack([x for x, _f in solids])
            sfaces = np.vstack([f for _x, f in solids])
            style = ss.resolve(ss.parse_style("plain #d9d4c7"), None, unit_label)
            style["classes"][0]["label"] = "Raised polygons and poles"
            writer.surface("solids", "Buildings and structures", "solid", sxyz, sfaces,
                           np.tile(np.array([0xd9, 0xd4, 0xc7], np.uint8), (len(sxyz), 1)), style)
        shades = {"Bridge deck": (0xc9, 0xc5, 0xbb), "Piers and abutments": (0xa7, 0xa2, 0x98), "Pile caps": (0x8a, 0x85, 0x7c),
                  "Structures (concept)": (0xbd, 0xb9, 0xb0)}
        for tag, (sxyz, sfaces) in (getattr(self, "_synthetic_groups", None) or {}).items():
            if not len(sfaces):
                continue
            shade = shades.get(tag, shades["Structures (concept)"])
            style = ss.resolve(ss.parse_style("plain #%02x%02x%02x" % shade), None, unit_label)
            style["classes"][0]["label"] = f"{tag} (proposed)"
            writer.surface(structure_layer(tag), f"{tag} (proposed)", "solid",
                           sxyz, sfaces, np.tile(np.array(shade, np.uint8), (len(sxyz), 1)), style)
            writer.scene["surfaces"][-1]["proposed"] = True
        trees = self._vegetation(p, c, fb, crs, area, meshes)
        if trees is not None:
            writer.vegetation(*trees)
        # ---- water at given levels
        for part in (self.parameterAsString(p, "WATER", c) or "").split(";"):
            if not part.strip():
                continue
            name, _sep, level_text = part.rpartition("=")
            try:
                level = float(level_text)
            except ValueError as exc:
                raise QgsProcessingException(f"A water level is 'surface = level': {part.strip()}") from exc
            target = next((m for m in meshes if m[1] == match_name([m[1] for m in meshes], name.strip(), "surface")), None)
            wxyz, wfaces = water_mesh(target[3], target[4], level)
            if not len(wfaces):
                fb.pushWarning(f"{target[1]} has no ground below {level:g}; no water drawn.")
                continue
            style = ss.resolve(ss.parse_style("plain #4f9fd6"), None, unit_label)
            style["classes"][0]["label"] = f"Water at {level:g}"
            writer.surface(f"water{len(writer.scene['surfaces'])}", f"Water {level:g} ({target[1]})", "water", wxyz, wfaces,
                           np.tile(np.array([0x4f, 0x9f, 0xd6], np.uint8), (len(wxyz), 1)), style, opacity=0.72, lift=0.02)

        for name, centre, stations, station_unit in getattr(self, "_synthetic_paths", []):
            if name not in written_paths and len(centre) > 1:         # roads built on the ground can be driven too
                keep = over_surface(centre)
                if keep.sum() > 1:
                    first, last = np.flatnonzero(keep)[[0, -1]]
                    writer.path(name, centre[first:last + 1], stations[first:last + 1], station_unit)
                    written_paths.add(name)
        self._waterways(p, c, fb, crs, area, meshes, writer, unit_label)

        view_text = self.parameterAsString(p, "VIEWS", c)
        focus = np.vstack([m[3] for m in meshes if m[2] == "design"] or [all_xyz])
        low, high = focus.min(axis=0), focus.max(axis=0)
        size = float(np.linalg.norm((high - low)[:2]))
        if corridor_axis is not None and view_text.strip() == DEFAULT_VIEWS:
            # a corridor is seen from its sides and along it, not from a fixed compass direction
            ax, ay = corridor_axis
            view_text = (f"left: {-ay:.3f}, {ax:.3f}, 0.45; right: {ay:.3f}, {-ax:.3f}, 0.45; "
                         f"along: {-ax:.3f}, {-ay:.3f}, 0.25")
            size = 1.3 * max(np.ptp(focus[:, 0] * ax + focus[:, 1] * ay), 1.0)
        if road_path is not None and road_path[0] not in written_paths:
            inside = area.keep_points(road_path[1]) & over_surface(road_path[1])
            if inside.sum() > 1:
                writer.path(road_path[0], road_path[1][inside], road_path[2][inside], doc.horizontal_unit)
        views = parse_views(view_text)
        writer.views(views, target=(low + high) / 2, size=size * (0.8 if corridor_axis is not None else 1.0))
        # long corridors: a side view of every stretch, so each part of the road can be reached in one click
        stretch = self.parameterAsDouble(p, "STRETCH", c)
        for drive_path in writer.scene.get("paths", []):
            if stretch <= 0 or corridor_axis is None:
                break
            stations = np.asarray(drive_path["stations"])
            points = np.asarray(drive_path["points"], float) + writer.origin
            if stations[-1] - stations[0] <= 1.5 * stretch:
                continue
            for a in np.arange(stations[0], stations[-1], stretch):
                b = min(a + stretch, stations[-1])
                chosen = (stations >= a) & (stations <= b)
                if chosen.sum() < 2:
                    continue
                part = points[chosen]
                chord = part[-1, :2] - part[0, :2]
                ax, ay = chord / max(np.hypot(*chord), 1e-9)
                centre = part.mean(axis=0)
                unit = doc.horizontal_unit if doc is not None else horizontal
                name = f"{station_label(a, unit, 2)[:-3]}–{station_label(b, unit, 2)[:-3]}"
                writer.view(name, (-ay, ax, 0.45), centre, 1.3 * max(np.hypot(*chord), 50.0))
        for view_name, direction, target, distance in self._synthetic_views:
            writer.view(view_name, direction, target, distance)
        for text, point, layers in self._synthetic_labels:    # structures get callouts like platforms do; a
            writer.label(text, point, 2.0, "structure", layers=layers)    # callout hides with its layers
        scene = writer.write()
        viewer = write_viewer(os.path.dirname(scene), writer.scene, title=title)
        fb.pushInfo(f"Scene: {len(writer.scene['surfaces'])} surfaces ({total:,} triangles), {len(writer.scene['lines']):,} lines, "
                    f"{len(writer.scene['labels'])} labels. Open {viewer} in a web browser.")
        if total > PHONE_TRIANGLES:
            phone = write_viewer(os.path.dirname(scene), writer.scene, path=os.path.join(os.path.dirname(scene), "viewer_phone.html"),
                                 title=title, max_triangles=PHONE_TARGET)
            fb.pushInfo(f"The scene is large ({total:,} triangles): {os.path.basename(phone)} has the ground thinned to about "
                        f"{PHONE_TARGET:,} triangles for phones and tablets. Designs, structures and water are kept whole.")
        return {"OUTPUT_FOLDER": os.path.dirname(scene), "SCENE": scene, "VIEWER": viewer}
