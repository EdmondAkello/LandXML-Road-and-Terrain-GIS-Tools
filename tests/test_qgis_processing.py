"""QGIS 4 runtime checks for provider registration and engineering outputs."""

# ruff: noqa: E402 - bootstrap the plugin package from its checkout directory

from __future__ import annotations

import importlib.util
import gc
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
if "landxml_plugin" not in sys.modules:
    spec = importlib.util.spec_from_file_location(
        "landxml_plugin", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsProcessingContext,
    QgsProcessingException,
    QgsProcessingFeedback,
    QgsProcessingOutputLayerDefinition,
    QgsProcessingParameterDefinition,
    QgsProject,
    QgsWkbTypes,
)
from osgeo import gdal, ogr
from qgis.PyQt import sip
from qgis.testing import start_app

from landxml_plugin.landxml_tin_to_geotiff import LandXMLTinToGeoTIFFPlugin
from landxml_plugin.provider import LandXMLTinToGeoTIFFProvider
from landxml_plugin.core import rasterize_tin, surface_difference


OPENROADS = str(ROOT / "tests" / "fixtures" / "openroads" / "terrain_minimal.xml")
CIVIL3D = str(ROOT / "tests" / "fixtures" / "civil3d" / "road_minimal.xml")
CORRIDOR = str(ROOT / "tests" / "fixtures" / "civil3d" / "corridor_synthetic.xml")
ALIGNMENTS_ONLY = str(ROOT / "tests" / "fixtures" / "generic" / "alignments_only.xml")
COMPLETE_ROAD = str(ROOT / "tests" / "fixtures" / "generic" / "complete_road.xml")
GRADING = str(ROOT / "tests" / "fixtures" / "generic" / "grading_volume.xml")
PLATFORMS = str(ROOT / "tests" / "fixtures" / "generic" / "platforms.xml")
BASIN = str(ROOT / "tests" / "fixtures" / "generic" / "basin.xml")
BALANCE = str(ROOT / "tests" / "fixtures" / "generic" / "balance.xml")
EDGES = str(ROOT / "tests" / "fixtures" / "generic" / "edges.xml")


class QgisProcessingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = start_app()
        cls.provider = LandXMLTinToGeoTIFFProvider()
        cls.provider.loadAlgorithms()
        cls.algorithms = {
            algorithm.name(): algorithm for algorithm in cls.provider.algorithms()
        }

    def setUp(self):
        self.context = QgsProcessingContext()
        self.feedback = QgsProcessingFeedback()

    def _params(self, path, crs):
        return {
            "INPUT": path,
            "METHOD": 0,
            "OUTPUT_CRS": QgsCoordinateReferenceSystem(crs),
        }

    def test_provider_registers_all_algorithms(self):
        self.assertEqual(len(self.algorithms), 38)
        self.assertIn("inspect_landxml", self.algorithms)

    def test_every_tool_opens_its_section_of_the_bundled_guide(self):
        from landxml_plugin.project_settings import GUIDE_SECTIONS, guide_path

        self.assertIsNotNone(guide_path())
        guide = Path(guide_path()).read_text(encoding="utf-8")
        for algorithm in self.algorithms.values():
            section = GUIDE_SECTIONS.get(algorithm.name())
            self.assertIsNotNone(section, algorithm.name())
            self.assertIn(f'id="{section}"', guide)
            self.assertTrue(algorithm.helpUrl().startswith("file:") and algorithm.helpUrl().endswith("#" + section))
        scene = self.algorithms["landxml_3d_scene"]
        advanced = [d.name() for d in scene.parameterDefinitions() if int(d.flags()) & 2]
        self.assertIn("SYN_CAMBER", advanced)
        self.assertNotIn("SYNTHETIC", advanced)

    def test_section_project_and_corridor_build(self):
        from tests.test_section_editor import curved_road

        with tempfile.TemporaryDirectory() as directory:
            road = curved_road(os.path.join(directory, "road.xml"))
            create = self.algorithms["landxml_section_project"]
            with self.assertRaises(QgsProcessingException):          # the axis order is never guessed
                create.processAlgorithm({"INPUT": road, "AXIS": 0, "STANDARD": 0, "SPEED": 80, "SUPERELEVATION": 1,
                                         "INTERVAL": 20, "OUTPUT": os.path.join(directory, "x.json")},
                                        self.context, self.feedback)
            ids = [a[0] for a in __import__("landxml_plugin.landxml.section_standards", fromlist=["x"]).list_section_standards()]
            base = {"INPUT": road, "AXIS": 1, "STANDARD": ids.index("kenya_rdm13_2025_sections"), "SPEED": 80,
                    "SUPERELEVATION": 1, "GROUND_SURFACE": "EG", "INTERVAL": 20}
            a = create.processAlgorithm(dict(base, TEMPLATE="R5 single carriageway",
                                             OUTPUT=os.path.join(directory, "r5.json")), self.context, self.feedback)
            b = create.processAlgorithm(dict(base, TEMPLATE="R4 single carriageway",
                                             OUTPUT=os.path.join(directory, "r4.json")), self.context, self.feedback)
            items = os.path.join(directory, "items.csv")
            Path(items).write_text("item,description,unit,rate,quantity\n1,Excavation,m3,3.5,earthworks/cut\n"
                                   "2,Surfacing,m2,,area/Carriageway|Asphalt*\n", encoding="utf-8")
            build = self.algorithms["landxml_build_corridor"]
            out = build.processAlgorithm({"PROJECT": a["OUTPUT"], "VARIANT": b["OUTPUT"], "ITEMS": items,
                                          "FEATURE_LINES": True, "OUTPUT": os.path.join(directory, "corridor.xml"),
                                          "REPORT": os.path.join(directory, "report.html"),
                                          "BOQ": os.path.join(directory, "boq.xlsx")}, self.context, self.feedback)
            self.assertGreater(out["CUT"], 0)
            self.assertTrue(os.path.isfile(out["BOQ"]))
            self.assertIn("Variant comparison", Path(out["REPORT"]).read_text(encoding="utf-8"))
            quantities = self.algorithms["landxml_corridor_quantities"]
            self.assertIsNotNone(quantities)
            with self.assertRaises(QgsProcessingException):          # never over the source
                build.processAlgorithm({"PROJECT": a["OUTPUT"], "FEATURE_LINES": True, "OUTPUT": road},
                                       self.context, self.feedback)

    def test_export_roads_to_landxml(self):
        from qgis.core import QgsFeature, QgsGeometry, QgsVectorLayer
        from landxml_plugin.landxml.geometry import read_alignments
        from landxml_plugin.landxml.parser import load_document

        layer = QgsVectorLayer("LineStringZ?crs=EPSG:32737&field=name:string&field=radius:double", "roads", "memory")
        f = QgsFeature(layer.fields())
        f.setGeometry(QgsGeometry.fromWkt("LineStringZ (500000 9900000 1500, 500300 9900000 1506, 500500 9900250 1502, "
                                          "500800 9900250 1504)"))
        f.setAttributes(["Access road", 150.0])
        layer.dataProvider().addFeatures([f])
        algorithm = self.algorithms["landxml_export_roads"]
        with tempfile.TemporaryDirectory() as directory:
            out = os.path.join(directory, "roads.xml")
            with self.assertRaises(QgsProcessingException):
                algorithm.processAlgorithm({"INPUT": layer, "RADIUS": 300, "VC_LENGTH": 60, "STEP": 10, "AXIS": 0,
                                            "OUTPUT": out}, self.context, self.feedback)
            result = algorithm.processAlgorithm({"INPUT": layer, "RADIUS": 300, "VC_LENGTH": 60, "STEP": 10, "AXIS": 1,
                                                 "OUTPUT": out}, self.context, self.feedback)
            self.assertEqual(result["COUNT"], 1)
            records, _bad = read_alignments(out, 1.0)
            self.assertEqual(records[0]["name"], "Access road")
            self.assertAlmostEqual(records[0]["points"][0][0], 9900000.0, places=3)     # northing first
            text = Path(out).read_text(encoding="utf-8")
            self.assertIn('radius="150"', text)
            self.assertIn("Access road FRL", text)
            self.assertIn('epsgCode="32737"', text)
            self.assertIsNotNone(load_document(out))
            # the same file to DXF: the alignment in easting-northing order, station labels, the profile as text
            dxf = os.path.join(directory, "roads.dxf")
            dxf_tool = self.algorithms["landxml_export_dxf"]
            with self.assertRaises(QgsProcessingException):                            # axis order must be chosen
                dxf_tool.processAlgorithm({"INPUT": out, "AXIS_ORDER": 0, "SURFACES": True, "STATIONS": 100, "TEXT": 2.5,
                                           "OUTPUT": dxf}, self.context, self.feedback)
            done = dxf_tool.processAlgorithm({"INPUT": out, "AXIS_ORDER": 1, "SURFACES": True, "STATIONS": 100,
                                              "TEXT": 2.5, "OUTPUT": dxf}, self.context, self.feedback)
            self.assertEqual(done["ALIGNMENTS"], 1)
            from osgeo import ogr
            source = ogr.Open(dxf)
            features = [(f.GetField("Layer"), f.GetGeometryRef().Clone() if f.GetGeometryRef() else None)
                        for f in source.GetLayer(0)]
            names = {name for name, _g in features}
            self.assertIn("ALIGNMENT-Access_road", names)
            self.assertIn("STATIONS-Access_road", names)
            env = next(g for name, g in features if name == "ALIGNMENT-Access_road" and g is not None).GetEnvelope()
            # setting-out data from the same file
            so_tool = self.algorithms["landxml_setting_out"]
            with self.assertRaises(QgsProcessingException):
                so_tool.processAlgorithm({"INPUT": out, "ALIGNMENT": "Access road", "AXIS_ORDER": 0, "PROFILE": "",
                                          "INTERVAL": 25.0, "FEATURE_LINES": True, "DECIMALS": 1,
                                          "OUTPUT_XLSX": os.path.join(directory, "so.xlsx")}, self.context, self.feedback)
            done_so = so_tool.processAlgorithm({"INPUT": out, "ALIGNMENT": "Access road", "AXIS_ORDER": 1, "PROFILE": "",
                                                "INTERVAL": 25.0, "FEATURE_LINES": True, "DECIMALS": 1,
                                                "OUTPUT_XLSX": os.path.join(directory, "so.xlsx"),
                                                "REPORT": os.path.join(directory, "so.html"),
                                                "OUTPUT_CSV": os.path.join(directory, "so.csv")}, self.context, self.feedback)
            self.assertGreater(done_so["STATIONS"], 30)
            self.assertTrue(os.path.getsize(done_so["OUTPUT_XLSX"]) > 2000)
            first = Path(done_so["OUTPUT_CSV"]).read_text(encoding="utf-8").splitlines()[1].split(",")
            self.assertAlmostEqual(float(first[1]), 500000.0, places=3)                 # easting first in the outputs
            self.assertAlmostEqual(float(first[3]), 1500.0, places=2)                   # design level at the start
            self.assertAlmostEqual(env[0], 500000.0, places=2)                         # X = easting
            self.assertAlmostEqual(env[2], 9900000.0, places=2)

    def test_invalid_equations_warn_without_changing_surface_outputs(self):
        fixtures = ROOT / "tests/fixtures/generic"
        for tool in ("landxml_tin_to_geotiff", "landxml_surface_cut_fill"):
            with self.subTest(tool=tool), tempfile.TemporaryDirectory() as directory:
                invalid = fixtures / "invalid_station_equation.xml"
                valid = Path(directory) / "valid.xml"
                valid.write_text(invalid.read_text().replace(
                    '      <StaEquation staInternal="20" staBack="999" staAhead="100"/>\n', ''))
                rasters = []
                for source in (valid, invalid):
                    name = source.stem
                    params = self._params(str(source), "EPSG:32615")
                    params.update(SURFACE="EG", BASE_SURFACE="EG", COMPARE_SURFACE="Design",
                                  RESOLUTION=1, OUTPUT=str(Path(directory) / (name + ".tif")))
                    with patch.object(self.feedback, "pushWarning") as warning:
                        self.algorithms[tool].processAlgorithm(params, self.context, self.feedback)
                    if name == "invalid_station_equation":
                        messages = [args[0] for args, _ in warning.call_args_list]
                        self.assertTrue(any("staBack disagrees" in message and
                                            "Station-dependent outputs are unavailable" in message
                                            for message in messages))
                    dataset = gdal.Open(params["OUTPUT"])
                    self.assertIsNotNone(dataset)
                    rasters.append((dataset.GetGeoTransform(), dataset.GetProjection(), dataset.ReadAsArray()))
                    dataset = None
                self.assertEqual(rasters[0][:2], rasters[1][:2])
                np.testing.assert_array_equal(rasters[0][2], rasters[1][2])

    def test_invalid_equations_raise_processing_errors_for_station_tools(self):
        path = str(ROOT / "tests/fixtures/generic/invalid_station_equation.xml")
        for tool in ("landxml_station_points", "landxml_complete_road_design",
                     "landxml_profile_cut_fill", "landxml_corridor_quantities",
                     "landxml_design_review", "landxml_design_report", "landxml_cross_section_sheets"):
            with self.subTest(tool=tool), tempfile.TemporaryDirectory() as directory:
                params = self._params(path, "EPSG:32615")
                params.update(OUTPUT="memory:", OUTPUT_DIR=str(Path(directory) / "package"))
                with self.assertRaisesRegex(QgsProcessingException, "staBack disagrees"):
                    self.algorithms[tool].processAlgorithm(params, self.context, self.feedback)
                self.assertEqual(list(Path(directory).iterdir()), [])
                self.assertEqual(self.context.layersToLoadOnCompletion(), {})

    def test_equation_station_points_package_profiles_and_report(self):
        path = str(ROOT / "tests/fixtures/civil3d/station_equations.xml")
        params = self._params(path, "EPSG:32615")
        params.update(OUTPUT="memory:", INTERVAL=50)
        result = self.algorithms["landxml_station_points"].processAlgorithm(params, self.context, self.feedback)
        points = list(self.context.getMapLayer(result["OUTPUT"]).getFeatures())
        repeated = [p for p in points if p["engineering_station"] == 1950]
        self.assertEqual([p["station"] for p in repeated], [1950, 2050])
        self.assertEqual([p["station_region"] for p in repeated], [1, 2])
        self.assertEqual([p["distance_along"] for p in repeated], [950, 1050])
        self.assertEqual([p["station_label"] for p in repeated], ["1+950 R1", "1+950 R2"])
        with tempfile.TemporaryDirectory() as directory:
            params.update(OUTPUT_DIR=directory, INCLUDE_DEM=False, INCLUDE_CONTOURS=False, STATION_INTERVAL=50)
            package = self.algorithms["landxml_complete_road_design"].processAlgorithm(params, self.context, self.feedback)
            dataset = ogr.Open(str(Path(package["OUTPUT_DIR"]) / "station_equations_GIS.gpkg"))
            equations = dataset.GetLayerByName("station_equations")
            self.assertEqual(equations.GetFeatureCount(), 2)
            self.assertEqual(equations.GetNextFeature().GetField("station_ahead"), 1900)
            station_points = dataset.GetLayerByName("station_points")
            station_points.SetAttributeFilter('station = 2050')
            feature = station_points.GetNextFeature()
            self.assertEqual(feature.GetField("engineering_station"), 1950)
            self.assertEqual(feature.GetField("distance_along"), 1050)
            dataset = None
            report_path = str(Path(directory) / "report.html")
            result = self.algorithms["landxml_design_report"].processAlgorithm(
                {"INPUT": path, "OUTPUT": report_path}, self.context, self.feedback)
            self.assertEqual(result["ALIGNMENT_COUNT"], 1)
            report = Path(report_path).read_text()
            self.assertIn("Station equations", report)
            self.assertIn("continuous internal station", report)

    def test_toolbox_groups_follow_workflow(self):
        groups = sorted({algorithm.group() for algorithm in self.algorithms.values()})
        self.assertEqual(groups, [
            "1. Inspect and prepare", "2. Road design extraction", "3. Terrain conversion", "4. Surface extraction",
            "5. Earthworks and quantities", "6. Design review", "7. Reports and sheets",
            "8. Site grading (land development)", "9. Corridor design",
        ])
        for name in ("inspect_landxml", "prepare_landxml"):
            self.assertEqual(self.algorithms[name].group(), groups[0])
        for name in ("landxml_alignments_to_vector", "landxml_profiles_to_vector", "landxml_complete_road_design"):
            self.assertEqual(self.algorithms[name].groupId(), "road_design_extraction")
        self.assertEqual(self.algorithms["landxml_dem_to_tin"].groupId(), "terrain_conversion")
        self.assertEqual(self.algorithms["landxml_design_shapes"].groupId(), "site_grading")
        for name in ("landxml_design_report", "landxml_cross_section_sheets", "landxml_setting_out"):
            self.assertEqual(self.algorithms[name].group(), groups[-3])
            self.assertEqual(self.algorithms[name].groupId(), "reports")
        for name in ("landxml_grading_quantities", "landxml_platform_levels", "landxml_basin_storage",
                     "landxml_earthwork_balance", "landxml_grading_revision_comparison"):
            self.assertEqual(self.algorithms[name].group(), groups[-2])
            self.assertEqual(self.algorithms[name].groupId(), "site_grading")
        for name in ("landxml_section_project", "landxml_build_corridor", "landxml_export_roads",
                     "landxml_export_design_stage", "landxml_export_dxf"):
            self.assertEqual(self.algorithms[name].groupId(), "corridor_design")

    def test_review_comments_load_merge_and_answer(self):
        from tests.test_review_comments import comment, page

        with tempfile.TemporaryDirectory() as directory:
            stretch = {"path": "Road", "from": 100.0, "to": 300.0, "points": [[500100, 9900200, 1500], [500300, 9900220, 1502]]}
            one = page(directory, {"version": 1, "comments": [comment("a", "Raise the sag", "2026-12-01T10:00:00Z")]}, "one.html")
            two = page(directory, {"version": 1, "comments": [
                comment("a", "Raise the sag", "2026-12-01T10:00:00Z"),
                comment("b", "Climbing lane", "2026-12-02T10:00:00Z", author="B", range=stretch)]}, "two.html")
            load = self.algorithms["landxml_load_review"]
            done = load.processAlgorithm({"INPUT": [one, two], "OUTPUT": "memory:", "STRETCHES": "memory:",
                                          "REGISTER": os.path.join(directory, "register.csv"),
                                          "MERGED": os.path.join(directory, "merged.html")}, self.context, self.feedback)
            self.assertEqual((done["COMMENTS"], done["OPEN"], done["FILES"]), (2, 2, 2))
            points = self.context.getMapLayer(done["OUTPUT"])
            self.assertEqual(points.crs().authid(), "EPSG:32737")                       # the scene's, from the page
            feats = {f["title"]: f for f in points.getFeatures()}
            self.assertAlmostEqual(feats["Raise the sag"].geometry().constGet().z(), 1503.2)
            self.assertEqual(feats["Climbing lane"]["source"], "two.html")
            lines = self.context.getMapLayer(done["STRETCHES"])
            self.assertEqual(lines.featureCount(), 1)
            self.assertIn("Climbing lane", Path(done["REGISTER"]).read_text(encoding="utf-8-sig"))
            # the designer answers in the attribute table, then writes a new copy
            points.startEditing()
            target = feats["Raise the sag"]
            points.changeAttributeValue(target.id(), points.fields().indexOf("reply"), "Raised 1.2 m in Rev B")
            points.changeAttributeValue(target.id(), points.fields().indexOf("new_status"), "answered")
            points.commitChanges()
            answer = self.algorithms["landxml_answer_review"]
            with self.assertRaises(QgsProcessingException):
                answer.processAlgorithm({"PAGE": done["MERGED"], "COMMENTS": points, "AUTHOR": "Designer",
                                         "OUTPUT": done["MERGED"]}, self.context, self.feedback)
            out = os.path.join(directory, "answered.html")
            result = answer.processAlgorithm({"PAGE": done["MERGED"], "COMMENTS": points, "AUTHOR": "Designer",
                                              "OUTPUT": out}, self.context, self.feedback)
            self.assertEqual(result["ANSWERED"], 1)
            from landxml_plugin.landxml import review_comments as rc
            answered = {c["id"]: c for c in rc.read_review(out)["comments"]}
            self.assertEqual(answered["a"]["status"], "Answered")
            self.assertEqual(answered["a"]["thread"][-1]["text"], "Raised 1.2 m in Rev B")
            self.assertEqual(answered["b"]["status"], "Open")

    def test_coordinate_selectors_explain_landxml_axis_order(self):
        checked = []
        for name, algorithm in self.algorithms.items():
            parameter = algorithm.parameterDefinition("METHOD")
            if parameter is None:
                continue
            checked.append(name)
            self.assertIn("store Northing first: choose Swap X / Y", parameter.description(), name)
            for text in ("Northing, Easting", "Civil 3D", "X = Easting", "known control point"):
                self.assertIn(text, parameter.help(), name)
            self.assertEqual(parameter.defaultValue(), 0, name)
            self.assertEqual(parameter.options()[1], "Swap X / Y", name)
        self.assertGreater(len(checked), 0)

    def test_plugin_unload_after_provider_is_deleted(self):
        plugin = LandXMLTinToGeoTIFFPlugin(None)
        plugin.initGui()
        provider = plugin.provider
        self.assertIsNotNone(provider)
        QgsApplication.processingRegistry().removeProvider(provider)
        self.assertTrue(sip.isdeleted(provider))
        plugin.unload()
        self.assertIsNone(plugin.provider)

    def test_inspect_report(self):
        result = self.algorithms["inspect_landxml"].processAlgorithm(
            {"INPUT": OPENROADS}, self.context, self.feedback
        )
        report = json.loads(result["REPORT"])
        self.assertEqual(report["vendor"], "OpenRoads Designer")
        self.assertEqual(report["horizontal_unit"], "USSurveyFoot")

    def test_crs_is_required_and_units_must_match(self):
        algorithm = self.algorithms["landxml_breaklines"]
        with self.assertRaisesRegex(QgsProcessingException, "Choose an output CRS"):
            algorithm.processAlgorithm(
                {"INPUT": OPENROADS, "OUTPUT": "memory:"}, self.context, self.feedback
            )
        params = self._params(OPENROADS, "EPSG:26915")
        params["OUTPUT"] = "memory:"
        with self.assertRaisesRegex(QgsProcessingException, "USSurveyFoot"):
            algorithm.processAlgorithm(params, self.context, self.feedback)
        self.assertNotEqual(Qgis.DistanceUnit.FeetUSSurvey, Qgis.DistanceUnit.Feet)
        generic = self._params(
            str(ROOT / "tests" / "fixtures" / "generic" / "multiple.xml"),
            "EPSG:2277",
        )
        generic["OUTPUT"] = "memory:"
        with self.assertRaisesRegex(QgsProcessingException, "foot"):
            self.algorithms["landxml_alignments_to_vector"].processAlgorithm(
                generic, self.context, self.feedback
            )

    def test_openroads_breakline_attributes_and_3d(self):
        params = self._params(OPENROADS, "EPSG:2277")
        params["OUTPUT"] = "memory:"
        result = self.algorithms["landxml_breaklines"].processAlgorithm(
            params, self.context, self.feedback
        )
        layer = self.context.getMapLayer(result["OUTPUT"])
        self.assertIsNotNone(layer)
        self.assertEqual(layer.featureCount(), 1)
        feature = next(layer.getFeatures())
        self.assertEqual(feature["surface_name"], "Synthetic terrain")
        self.assertEqual(feature["feature_code"], "Breakline")
        self.assertEqual(feature["source_user_id"], "42")
        self.assertTrue(QgsWkbTypes.hasZ(feature.geometry().wkbType()))

    def test_civil3d_plan_features_extract_as_feature_lines(self):
        params = self._params(str(ROOT / "tests" / "fixtures" / "civil3d" / "plan_features.xml"), "EPSG:26915")
        params["OUTPUT"] = "memory:"
        result = self.algorithms["landxml_feature_lines"].processAlgorithm(
            params, self.context, self.feedback
        )
        layer = self.context.getMapLayer(result["OUTPUT"])
        self.assertEqual(layer.featureCount(), 2)
        names = {f["feature_name"]: f for f in layer.getFeatures()}
        self.assertEqual(set(names), {"ETW R", "Kerb"})
        self.assertEqual(names["ETW R"]["feature_code"], "FeatureLine")
        self.assertTrue(QgsWkbTypes.hasZ(names["ETW R"].geometry().wkbType()))

    def test_civil3d_alignment_profile_and_sections(self):
        alignment = self._params(CIVIL3D, "EPSG:26915")
        alignment["OUTPUT"] = "memory:"
        result = self.algorithms["landxml_alignments_to_vector"].processAlgorithm(
            alignment, self.context, self.feedback
        )
        layer = self.context.getMapLayer(result["OUTPUT"])
        self.assertEqual(layer.featureCount(), 1)
        feature = next(layer.getFeatures())
        self.assertEqual(feature["geometry_type"], "compound")
        self.assertEqual(feature["source_vendor"], "Civil 3D")

        profile = self.algorithms["landxml_profiles_to_vector"].processAlgorithm(
            {
                "INPUT": CIVIL3D,
                "OUTPUT": "memory:",
                "CONTROL_POINTS": "memory:",
                "VERTICAL_EXAGGERATION": 4,
            },
            self.context,
            self.feedback,
        )
        graph = self.context.getMapLayer(profile["OUTPUT"])
        points = self.context.getMapLayer(profile["CONTROL_POINTS"])
        self.assertEqual(graph.featureCount(), 1)
        self.assertEqual(points.featureCount(), 5)
        self.assertFalse(graph.crs().isValid())
        graph_feature = next(graph.getFeatures())
        self.assertEqual(graph_feature["label_text"], "Design")
        self.assertEqual(graph_feature["vertical_exaggeration"], 4)
        self.assertAlmostEqual(graph_feature.geometry().asPolyline()[-1].y(), 8)
        controls = list(points.getFeatures())
        self.assertIn("VPI 0+100.00\nElev 0.00\nG2 +6.67%", controls[0]["label_text"])
        curve_vpi = next(
            point
            for point in controls
            if point["source_control_type"] == "ParaCurve"
            and point["control_type"] == "VPI"
        )
        self.assertAlmostEqual(curve_vpi["k_value"], 3.75)
        self.assertAlmostEqual(curve_vpi.geometry().asPoint().y(), 4)
        self.assertIn("K 3.75", curve_vpi["label_text"])
        self.assertEqual(
            sorted(point["control_type"] for point in controls),
            ["VPC", "VPI", "VPI", "VPI", "VPT"],
        )
        gc.collect()
        for destination, layer in (
            (profile["OUTPUT"], graph),
            (profile["CONTROL_POINTS"], points),
        ):
            details = self.context.layerToLoadOnCompletionDetails(destination)
            processor = details.postProcessor()
            processor.postProcessLayer(layer, self.context, self.feedback)
            self.assertTrue(layer.labelsEnabled())
            self.assertEqual(layer.labeling().settings().fieldName, "label_text")

        sections = self._params(CIVIL3D, "EPSG:26915")
        sections.update(OUTPUT="memory:", POINTS="memory:")
        result = self.algorithms["landxml_cross_sections"].processAlgorithm(
            sections, self.context, self.feedback
        )
        line_layer = self.context.getMapLayer(result["OUTPUT"])
        point_layer = self.context.getMapLayer(result["POINTS"])
        self.assertEqual(line_layer.featureCount(), 1)
        self.assertEqual(point_layer.featureCount(), 2)
        self.assertEqual(next(point_layer.getFeatures())["elevation"], 1)

    def test_profile_map_overlay_uses_alignment_coordinates(self):
        xml = """<LandXML xmlns="http://www.landxml.org/schema/LandXML-1.2" version="1.2">
  <Units><Metric linearUnit="meter"/></Units>
  <Alignments><Alignment name="Road" staStart="100" length="100">
    <CoordGeom><Line><Start>1000 2000</Start><End>1100 2000</End></Line></CoordGeom>
    <Profile><ProfAlign name="Design"><PVI>100 10</PVI><PVI>150 20</PVI><PVI>200 10</PVI></ProfAlign></Profile>
  </Alignment></Alignments>
</LandXML>"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profile_map.xml"
            path.write_text(xml, encoding="utf-8")
            params = dict(
                INPUT=str(path), OUTPUT="memory:", CONTROL_POINTS="memory:",
                MAP_OUTPUT="memory:", MAP_CONTROL_POINTS="memory:",
                OUTPUT_CRS="EPSG:26915", MAP_OFFSET=25,
                VERTICAL_EXAGGERATION=2, POINT_INTERVAL=50,
            )
            result = self.algorithms["landxml_profiles_to_vector"].processAlgorithm(
                params, self.context, self.feedback
            )
            graph = self.context.getMapLayer(result["OUTPUT"])
            overlay = self.context.getMapLayer(result["MAP_OUTPUT"])
            controls = self.context.getMapLayer(result["MAP_CONTROL_POINTS"])
            self.assertFalse(graph.crs().isValid())
            self.assertEqual(overlay.crs().authid(), "EPSG:26915")
            vertices = next(overlay.getFeatures()).geometry().asPolyline()
            self.assertEqual([(p.x(), p.y()) for p in vertices],
                             [(1000, 2025), (1050, 2045), (1100, 2025)])
            self.assertEqual(controls.featureCount(), 3)
            self.assertEqual(next(controls.getFeatures())["label_text"].split()[0], "VPI")
            details = self.context.layerToLoadOnCompletionDetails(result["MAP_OUTPUT"])
            details.postProcessor().postProcessLayer(overlay, self.context, self.feedback)
            self.assertTrue(overlay.labelsEnabled())

            missing_crs = dict(params)
            missing_crs.pop("OUTPUT_CRS")
            with self.assertRaisesRegex(QgsProcessingException, "output CRS"):
                self.algorithms["landxml_profiles_to_vector"].processAlgorithm(
                    missing_crs, self.context, self.feedback
                )

    def test_3d_centerline_keeps_profile_covered_segment(self):
        xml = """<LandXML xmlns="http://www.landxml.org/schema/LandXML-1.2" version="1.2">
  <Units><Metric linearUnit="meter"/></Units>
  <Alignments><Alignment name="Partial" staStart="100" length="100">
    <CoordGeom><Line><Start>0 0</Start><End>100 0</End></Line></CoordGeom>
    <Profile><ProfAlign name="Design"><PVI>125 10</PVI><PVI>175 20</PVI></ProfAlign></Profile>
  </Alignment></Alignments>
</LandXML>"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "partial.xml"
            path.write_text(xml, encoding="utf-8")
            params = self._params(str(path), "EPSG:26915")
            params.update(OUTPUT="memory:", SEGMENT=5)
            result = self.algorithms["landxml_3d_centerlines"].processAlgorithm(
                params, self.context, self.feedback
            )
            layer = self.context.getMapLayer(result["OUTPUT"])
            self.assertEqual(layer.featureCount(), 1)
            feature = next(layer.getFeatures())
            vertices = list(feature.geometry().vertices())
            self.assertEqual(len(vertices), 2)
            self.assertAlmostEqual(vertices[0].x(), 25)
            self.assertAlmostEqual(vertices[0].z(), 10)
            self.assertAlmostEqual(vertices[-1].x(), 75)
            self.assertAlmostEqual(vertices[-1].z(), 20)
            self.assertEqual(float(feature["sta_start"]), 125)
            self.assertEqual(float(feature["sta_end"]), 175)

            complete = self._params(str(path), "EPSG:26915")
            complete["OUTPUT_DIR"] = str(Path(directory) / "complete")
            for key in (
                "INCLUDE_ALIGNMENTS",
                "INCLUDE_PROFILES",
                "INCLUDE_STATIONS",
                "INCLUDE_CROSSSECTIONS",
                "INCLUDE_FEATURELINES",
                "INCLUDE_BREAKLINES",
                "INCLUDE_SURFACE_BOUNDARY",
                "INCLUDE_DEM",
                "INCLUDE_CONTOURS",
            ):
                complete[key] = False
            complete["INCLUDE_CENTERLINES"] = True
            self.algorithms["landxml_complete_road_design"].processAlgorithm(
                complete, self.context, self.feedback
            )
            package = ogr.Open(str(Path(complete["OUTPUT_DIR"]) / "partial_GIS.gpkg"))
            centerlines = package.GetLayerByName("centerlines_3d")
            self.assertEqual(centerlines.GetFeatureCount(), 1)
            exported = next(iter(centerlines))
            geometry = exported.GetGeometryRef()
            self.assertAlmostEqual(geometry.GetPoint(0)[0], 25)
            self.assertAlmostEqual(geometry.GetPoint(0)[2], 10)
            self.assertAlmostEqual(geometry.GetPoint(geometry.GetPointCount() - 1)[0], 75)
            self.assertAlmostEqual(geometry.GetPoint(geometry.GetPointCount() - 1)[2], 20)
            package = None

    def test_station_points_use_even_stations(self):
        xml = """<LandXML xmlns="http://www.landxml.org/schema/LandXML-1.2" version="1.2">
  <Units><Metric linearUnit="meter"/></Units>
  <Alignments><Alignment name="Offset" staStart="103.19" length="60">
    <CoordGeom><Line><Start>0 0</Start><End>60 0</End></Line></CoordGeom>
  </Alignment></Alignments>
</LandXML>"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "stations.xml"
            path.write_text(xml, encoding="utf-8")
            params = self._params(str(path), "EPSG:26915")
            params.update(OUTPUT="memory:", INTERVAL=20)
            algorithm = self.algorithms["landxml_station_points"]
            result = algorithm.processAlgorithm(params, self.context, self.feedback)
            layer = self.context.getMapLayer(result["OUTPUT"])
            features = sorted(layer.getFeatures(), key=lambda feature: feature["station"])
            self.assertEqual([feature["station"] for feature in features], [120, 140, 160])
            for feature, x in zip(features, (16.81, 36.81, 56.81)):
                self.assertAlmostEqual(feature.geometry().asPoint().x(), x)

            params["INCLUDE_ENDPOINT"] = True
            result = algorithm.processAlgorithm(params, self.context, self.feedback)
            layer = self.context.getMapLayer(result["OUTPUT"])
            self.assertEqual(
                sorted(round(feature["station"], 2) for feature in layer.getFeatures()),
                [120, 140, 160, 163.19],
            )

            complete = self._params(str(path), "EPSG:26915")
            complete.update(OUTPUT_DIR=str(Path(directory) / "complete"), STATION_INTERVAL=20)
            for key in (
                "INCLUDE_ALIGNMENTS",
                "INCLUDE_CENTERLINES",
                "INCLUDE_PROFILES",
                "INCLUDE_CROSSSECTIONS",
                "INCLUDE_FEATURELINES",
                "INCLUDE_BREAKLINES",
                "INCLUDE_SURFACE_BOUNDARY",
                "INCLUDE_DEM",
                "INCLUDE_CONTOURS",
            ):
                complete[key] = False
            complete["INCLUDE_STATIONS"] = True
            self.algorithms["landxml_complete_road_design"].processAlgorithm(
                complete, self.context, self.feedback
            )
            package = ogr.Open(str(Path(complete["OUTPUT_DIR"]) / "stations_GIS.gpkg"))
            stations = package.GetLayerByName("station_points")
            self.assertEqual(
                sorted(feature.GetField("station") for feature in stations),
                [120, 140, 160],
            )
            package = None

    def test_large_grid_warns_before_allocation_and_continues(self):
        vertices = np.array([[0, 0, 1], [24660, 0, 1], [0, 11283, 1]])
        faces = np.array([[0, 1, 2]])
        # Stop at allocation so the regression does not require a gigabyte of RAM.
        with patch(
            "landxml_plugin.core.np.full", side_effect=MemoryError("allocation reached")
        ) as allocate:
            with self.assertRaisesRegex(MemoryError, "allocation reached"):
                with self.assertWarnsRegex(RuntimeWarning, "Large raster.*1.04 GiB"):
                    rasterize_tin(vertices, faces, 1)
            self.assertEqual(allocate.call_args.args[0], (11283, 24660))

        with self.assertRaisesRegex(ValueError, "exceeding the safety limit"):
            rasterize_tin(vertices, faces, 1, max_cells=250_000_000)

    def test_grid_warning_threshold_and_surface_difference(self):
        vertices = np.array([[0., 0., 1.], [2., 0., 1.], [0., 2., 1.]])
        faces = np.array([[0, 1, 2]])
        for threshold, expected in ((3, 1), (4, 0), (0, 0)):
            with self.subTest(threshold=threshold):
                messages = []
                grid, *_ = rasterize_tin(vertices, faces, 1, warn_cells=threshold, warning=messages.append)
                self.assertEqual(grid.shape, (2, 2))
                self.assertEqual(len(messages), expected)
        messages = []
        difference, _, _, stats = surface_difference(
            (vertices, faces), (vertices + [0, 0, 1], faces), 1, warn_cells=3, warning=messages.append,
        )
        self.assertEqual(len(messages), 1)
        self.assertEqual(stats["fill_volume"], 3)

    def test_grid_warning_setting_reaches_all_raster_tools(self):
        for name in ("landxml_tin_to_geotiff", "landxml_complete_road_design", "landxml_surface_cut_fill"):
            algorithm = self.algorithms[name]
            self.assertEqual(algorithm.parameterDefinition("GRID_WARNING").defaultValue(), 250)
            for threshold in (0.001, 0):
                with self.subTest(tool=name, threshold=threshold), tempfile.TemporaryDirectory() as directory:
                    params = self._params(CORRIDOR, "EPSG:32637")
                    params.update(
                        RESOLUTION=0.1, GRID_WARNING=threshold, SURFACE="Design",
                        BASE_SURFACE="EG", COMPARE_SURFACE="Design",
                        OUTPUT=str(Path(directory) / "grid.tif"), OUTPUT_DIR=directory,
                        INCLUDE_DEM=True, INCLUDE_CONTOURS=False,
                    )
                    with patch.object(self.feedback, "pushWarning") as warning:
                        algorithm.processAlgorithm(params, self.context, self.feedback)
                    grid_messages = [args[0] for args, _ in warning.call_args_list if args[0].startswith("Large raster:")]
                    self.assertEqual(bool(grid_messages), bool(threshold))
                    self.assertTrue(list(Path(directory).glob("*.tif")))

    def test_grading_quantities_exact_volumes_and_reconciliation(self):
        algorithm = self.algorithms["landxml_grading_quantities"]
        with tempfile.TemporaryDirectory() as directory:
            params = self._params(GRADING, "EPSG:26915")
            params.update(
                CIVIL3D_CUT=100.004, CIVIL3D_FILL=99.995, CIVIL3D_AREA=200.0, TOLERANCE=0.01,
                DEPTH_BANDS="-1, 0, 0.5",
                REPORT=str(Path(directory) / "grading.html"), BANDS_CSV=str(Path(directory) / "bands.csv"),
            )
            result = algorithm.processAlgorithm(params, self.context, self.feedback)
            self.assertAlmostEqual(result["CUT_VOLUME"], 100.0, places=6)
            self.assertAlmostEqual(result["FILL_VOLUME"], 100.0, places=6)
            self.assertAlmostEqual(result["NET_VOLUME"], 0.0, places=6)
            self.assertAlmostEqual(result["PLAN_AREA"], 200.0, places=6)
            self.assertEqual(result["CHECK"], "PASS")
            self.assertEqual(result["VOLUME_UNIT"], "m³")
            report = Path(directory, "grading.html").read_text(encoding="utf-8")
            self.assertIn("Pad Earthworks", report)
            self.assertIn("Reconciliation: PASS", report)
            rows = Path(directory, "bands.csv").read_text(encoding="utf-8").splitlines()
            self.assertEqual(rows[0], "band,depth_from_m,depth_to_m,area_m²")
            self.assertEqual(len(rows), 5)

            params.update(CIVIL3D_FILL=101.0, REPORT="", BANDS_CSV="")
            self.assertEqual(algorithm.processAlgorithm(params, self.context, self.feedback)["CHECK"], "FAIL")
            for key in ("CIVIL3D_CUT", "CIVIL3D_FILL", "CIVIL3D_AREA"):
                params.pop(key)
            self.assertEqual(algorithm.processAlgorithm(params, self.context, self.feedback)["CHECK"], "NOT CHECKED")

            cubic_yards = dict(params, VOLUME_UNITS=1)
            result = algorithm.processAlgorithm(cubic_yards, self.context, self.feedback)
            self.assertEqual(result["VOLUME_UNIT"], "CY")
            self.assertAlmostEqual(result["CUT_VOLUME"], 100.0 / 0.9144 ** 3, places=6)
            self.assertAlmostEqual(result["PLAN_AREA"], 200.0, places=6)

    def test_grading_quantities_surface_choice(self):
        algorithm = self.algorithms["landxml_grading_quantities"]
        params = self._params(GRADING, "EPSG:26915")
        result = algorithm.processAlgorithm(dict(params, VOLUME_SURFACE=""), self.context, self.feedback)
        self.assertAlmostEqual(result["CUT_VOLUME"], 100.0, places=6)
        warnings = []
        feedback = QgsProcessingFeedback()
        feedback.pushWarning = warnings.append
        algorithm.processAlgorithm(dict(params, VOLUME_SURFACE="Pad EG"), self.context, feedback)
        self.assertTrue(any("elevation surface" in text for text in warnings))
        with self.assertRaises(QgsProcessingException):
            algorithm.processAlgorithm(dict(params, VOLUME_SURFACE="", INPUT=CIVIL3D), self.context, self.feedback)
        with self.assertRaises(QgsProcessingException):
            algorithm.processAlgorithm(dict(params, DEPTH_BANDS="1, x"), self.context, self.feedback)

    def test_platform_levels_layer_report_and_flags(self):
        algorithm = self.algorithms["landxml_platform_levels"]
        with tempfile.TemporaryDirectory() as directory:
            params = self._params(PLATFORMS, "EPSG:26915")
            params.update(OUTPUT=str(Path(directory) / "platforms.gpkg"), REPORT=str(Path(directory) / "platforms.html"))
            result = algorithm.processAlgorithm(params, self.context, self.feedback)
            self.assertEqual((result["PLATFORM_COUNT"], result["FLAGGED_COUNT"]), (2, 1))
            package = ogr.Open(result["OUTPUT"])
            rows = {feature.GetField("platform"): feature for feature in package.GetLayer(0)}
            self.assertEqual(set(rows), {"P1", "P2"})
            levels = sorted((round(f.GetField("level_mean"), 6), round(f.GetField("fall_pct"), 6), f.GetField("below_min_fall"),
                             round(f.GetGeometryRef().GetArea(), 6)) for f in rows.values())
            self.assertEqual(levels, [(100.0, 0.0, 1, 400.0), (101.9, 1.0, 0, 400.0)])
            rows = package = None
            self.assertIn("Platform levels and falls", Path(directory, "platforms.html").read_text(encoding="utf-8"))
        with self.assertRaises(QgsProcessingException):
            algorithm.processAlgorithm(dict(self._params(GRADING, "EPSG:26915"), DESIGN_SURFACE="", OUTPUT="memory:"),
                                       self.context, self.feedback)

    def test_grading_feature_lines_round_trip_as_plan_features(self):
        from landxml_plugin.landxml.features import read_line_features
        from landxml_plugin.landxml.parser import load_document

        def lines(path):
            records, warnings = read_line_features(load_document(path).root)
            self.assertFalse(warnings)
            return records

        with tempfile.TemporaryDirectory() as directory:
            out = str(Path(directory) / "daylight.xml")
            params = dict(self._params(GRADING, "EPSG:26915"), VOLUME_SURFACE="Pad FG", EXISTING_SURFACE="Pad EG",
                          FEATURE_LINES=out)
            result = self.algorithms["landxml_grading_quantities"].processAlgorithm(params, self.context, self.feedback)
            self.assertEqual(result["FEATURE_LINES"], out)
            (daylight,) = lines(out)
            self.assertEqual((daylight.kind, daylight.feature_code, daylight.name), ("FeatureLine", "FeatureLine", "Daylight 1"))
            self.assertEqual(load_document(out).vertical_unit, "meter")
            # the whole 10 x 20 pad is worked, so the daylight line is its edge, at design levels z = 98 + 0.1 u + 0.25 v
            ring = np.array(daylight.points)
            self.assertTrue(np.allclose(ring[0], ring[-1]))
            self.assertAlmostEqual(np.hypot(*np.diff(ring[:, :2], axis=0).T).sum(), 60.0, places=6)
            for u, v, z in daylight.points:
                self.assertAlmostEqual(z, 98 + 0.1 * u + 0.25 * v, places=6)
            warnings = []
            feedback = QgsProcessingFeedback()
            feedback.pushWarning = warnings.append
            result = self.algorithms["landxml_grading_quantities"].processAlgorithm(
                dict(params, VOLUME_SURFACE="Pad Earthworks", EXISTING_SURFACE="", FEATURE_LINES=str(Path(directory) / "x.xml")),
                self.context, feedback)
            self.assertEqual(result["FEATURE_LINES"], "")
            self.assertTrue(any("need the design and existing-ground" in text for text in warnings))

            out = str(Path(directory) / "platforms.xml")
            result = self.algorithms["landxml_platform_levels"].processAlgorithm(
                dict(self._params(PLATFORMS, "EPSG:26915"), OUTPUT="memory:", FEATURE_LINES=out), self.context, self.feedback)
            outlines = {line.name: line for line in lines(out)}
            self.assertEqual(set(outlines), {"P1 outline", "P2 outline"})
            for line in outlines.values():
                ring = np.array(line.points)
                self.assertTrue(np.allclose(ring[0], ring[-1]))
                x, y = ring[:, 0], ring[:, 1]
                self.assertAlmostEqual(abs(0.5 * (np.dot(x[:-1], y[1:]) - np.dot(x[1:], y[:-1]))), 400.0, places=6)
                self.assertEqual(line.properties.get("platform"), line.name.split()[0])

            out = str(Path(directory) / "pond.xml")
            self.algorithms["landxml_basin_storage"].processAlgorithm(
                dict(self._params(BASIN, "EPSG:26915"), BASIN_SURFACE="Test Pond", FREEBOARD=0.5, FEATURE_LINES=out),
                self.context, self.feedback)
            water = [line for line in lines(out) if "design water level" in line.name]
            self.assertEqual(len(water), 1)
            ring = np.array(water[0].points)
            self.assertTrue(np.allclose(ring[0], ring[-1]))
            self.assertTrue(np.allclose(ring[:, 2], 2.5))

    def test_grading_edge_analysis_layers_report_and_schedule(self):
        algorithm = self.algorithms["landxml_grading_edges"]
        with tempfile.TemporaryDirectory() as directory:
            params = dict(self._params(EDGES, "EPSG:26915"), DESIGN_SURFACE="Site FG", EXISTING_SURFACE="Site EG",
                          OUTPUT=str(Path(directory) / "edges.gpkg"), STEPS=str(Path(directory) / "steps.gpkg"),
                          REPORT=str(Path(directory) / "edges.html"), SCHEDULE_CSV=str(Path(directory) / "edges.csv"))
            result = algorithm.processAlgorithm(params, self.context, self.feedback)
            self.assertAlmostEqual(result["RETAINED_LENGTH"], 240.0, places=6)
            self.assertAlmostEqual(result["MAX_RETAINED_HEIGHT"], 3.0, places=6)
            self.assertEqual((result["BATTER_LENGTH"], result["STEP_COUNT"]), (0, 1))
            package = ogr.Open(result["OUTPUT"])
            runs = [(f.GetField("edge"), f.GetField("side"), f.GetField("height_band"), round(f.GetField("length"), 6))
                    for f in package.GetLayer(0)]
            self.assertEqual(sorted(runs), [("retained", "fill", "3–4", 240.0)])
            package = ogr.Open(result["STEPS"])
            (step,) = list(package.GetLayer(0))
            self.assertEqual((step.GetField("type"), round(step.GetField("height"), 6)), ("wall", 2.0))
            step = package = None
            rows = Path(directory, "edges.csv").read_text(encoding="utf-8").splitlines()
            self.assertTrue(rows[1].startswith("retained,fill,240.000,3.000"))
            self.assertIn("Grading edge analysis", Path(directory, "edges.html").read_text(encoding="utf-8"))
        with self.assertRaises(QgsProcessingException):
            algorithm.processAlgorithm(dict(self._params(EDGES, "EPSG:26915"), DESIGN_SURFACE="Site FG",
                                            EXISTING_SURFACE="Site FG", OUTPUT="memory:"), self.context, self.feedback)

    def test_export_scene_writes_json_meshes_lines_labels_and_views(self):
        from landxml_plugin.landxml.scene import load_scene, read_ply

        import re

        algorithm = self.algorithms["landxml_export_scene"]
        with tempfile.TemporaryDirectory() as directory:
            grid = [(x, y) for y in range(-20, 81, 5) for x in range(-20, 81, 5)]
            n = 21
            tris = [(r * n + col + 1, r * n + col + 2, (r + 1) * n + col + 2) for r in range(n - 1) for col in range(n - 1)]
            tris += [(r * n + col + 1, (r + 1) * n + col + 2, (r + 1) * n + col + 1) for r in range(n - 1) for col in range(n - 1)]
            ground = ('<Surface name="Site EG"><Definition surfType="TIN"><Pnts>'
                      + "".join(f'<P id="{k}">{x} {y} 100</P>' for k, (x, y) in enumerate(grid, 1)) + "</Pnts><Faces>"
                      + "".join(f"<F>{a} {b} {c}</F>" for a, b, c in tris) + "</Faces></Definition></Surface>")
            dense = Path(directory) / "dense.xml"
            dense.write_text(re.sub(r'<Surface name="Site EG">.*?</Surface>', ground, Path(EDGES).read_text(), count=1,
                                    flags=re.S), encoding="utf-8")
            params = dict(self._params(str(dense), "EPSG:26915"), DESIGN_SURFACE="Site FG", EXISTING_SURFACE="Site EG",
                          CONTEXT_MARGIN=10.0, DESIGN_STYLE="slope", LABELS="Gate @ 5, 5; Mast @ 30, 30, 8",
                          OUTPUT_FOLDER=str(Path(directory) / "scene"))
            result = algorithm.processAlgorithm(params, self.context, self.feedback)
            scene, folder = load_scene(result["SCENE"])
            self.assertEqual((scene["format"], scene["version"], scene["units"]["vertical"]),
                             ("landxmltools-scene", 2, "meter"))
            self.assertEqual(scene["origin"], [30, 30, 103])
            self.assertEqual(scene["crs"]["authid"], "EPSG:26915")
            self.assertEqual(scene["vertical_exaggeration"], 1.5)
            surfaces = {item["id"]: item for item in scene["surfaces"]}
            self.assertEqual(set(surfaces), {"context", "design"})
            self.assertEqual(surfaces["design"]["style"]["attribute"], "slope")
            xyz, faces, rgb, depth = read_ply(str(Path(folder) / surfaces["design"]["mesh"]))
            self.assertEqual((len(xyz), len(faces)), (surfaces["design"]["vertices"], surfaces["design"]["triangles"]))
            self.assertTrue(np.allclose(np.sort(np.unique(np.round(depth, 6))), [3.0, 5.0]))
            self.assertAlmostEqual(float(xyz[:, 2].max()) + 103, 105.0, places=4)
            cxyz, cfaces, crgb, _ = read_ply(str(Path(folder) / surfaces["context"]["mesh"]))
            self.assertTrue((crgb == [0xcf, 0xd8, 0xc4]).all())
            # ground under the design is dropped; the 10 m margin is kept
            corners = cxyz[cfaces] + [30, 30, 103]
            inside = (corners[..., 0] > 0) & (corners[..., 0] < 60) & (corners[..., 1] > 0) & (corners[..., 1] < 60)
            self.assertFalse(inside.all(axis=1).any())
            self.assertTrue(-15.0 - 1e-6 <= float(cxyz[:, 0].min()) + 30 <= -10.0)   # triangles touching the margin
            kinds = sorted({line["kind"] for line in scene["lines"]})
            self.assertEqual(kinds, ["daylight", "platform_outline", "retained_edge"])
            texts = sorted(label["text"] for label in scene["labels"])
            self.assertEqual(texts, ["Gate", "Mast", "P1 RL 103.00", "P2 RL 105.00"])
            self.assertEqual([view["name"] for view in scene["views"]], ["sw", "se"])
            viewer = Path(result["VIEWER"]).read_text(encoding="utf-8")
            self.assertIn('"format":"landxmltools-scene"', viewer)
            self.assertIn('getContext("webgl2"', viewer)
            self.assertNotIn("__SCENE__", viewer)
            self.assertNotIn("http", viewer.split("<script id=\"scene-data\"")[0].replace("http://www.w3.org", ""))
            self.assertGreater(scene["views"][0]["distance"], 50)
        with self.assertRaises(QgsProcessingException):
            algorithm.processAlgorithm(dict(params, VIEWS="sw: 0, 0, 0"), self.context, self.feedback)
        with self.assertRaises(QgsProcessingException):
            algorithm.processAlgorithm(dict(params, LABELS="no position"), self.context, self.feedback)

    def test_surface_classes_and_site_grading_report(self):
        with tempfile.TemporaryDirectory() as directory:
            base = dict(self._params(EDGES, "EPSG:26915"))
            result = self.algorithms["landxml_surface_style"].processAlgorithm(
                dict(base, SURFACE="Site FG", STYLE="slope", OUTPUT=str(Path(directory) / "slope.gpkg")),
                self.context, self.feedback)
            package = ogr.Open(result["OUTPUT"])
            areas = {f.GetField("class"): round(f.GetField("area"), 3) for f in package.GetLayer(0)}
            package = None
            self.assertAlmostEqual(areas["Flat (platforms) < 2 %"], 3600 - 4 * 10.05 * 0.05 + 0.0, delta=0.05)
            self.assertIn("Near-vertical > 250 %", areas)
            depth = self.algorithms["landxml_surface_style"].processAlgorithm(
                dict(base, SURFACE="Site FG", EXISTING_SURFACE="Site EG", STYLE="depth: 4", OUTPUT=str(Path(directory) / "d.gpkg")),
                self.context, self.feedback)
            package = ogr.Open(depth["OUTPUT"])
            areas = {f.GetField("class"): round(f.GetField("area"), 3) for f in package.GetLayer(0)}
            package = None
            self.assertAlmostEqual(areas["≥ 4 m"], 100.0, delta=1.5)   # the pad and half of its thin wall strip
            with self.assertRaises(QgsProcessingException):
                self.algorithms["landxml_surface_style"].processAlgorithm(
                    dict(base, SURFACE="Site FG", STYLE="depth", OUTPUT="memory:"), self.context, self.feedback)
            report = self.algorithms["landxml_grading_report"].processAlgorithm(
                dict(base, DESIGN_SURFACE="Site FG", EXISTING_SURFACE="Site EG", MAP_STYLES="depth; slope; elevation: equal 3",
                     REPORT=str(Path(directory) / "site.html")), self.context, self.feedback)
            self.assertAlmostEqual(report["FILL_VOLUME"], 3600 * 3 + 100 * 2 + 40 * 0.05 * 2 * 0.5 + 0.005, places=6)   # pad wall wedges
            self.assertAlmostEqual(report["CUT_VOLUME"], 0.0, places=6)
            text = Path(report["REPORT"]).read_text(encoding="utf-8")
            for part in ("Site grading report", "Cut and fill depth", "Slope classes", "Design levels", "<svg",
                         "Platforms", "Internal steps", "retained"):
                self.assertIn(part, text)

    def _road_scene_files(self, directory):
        xs = list(range(0, 101, 10))
        ys = list(range(-50, 51, 10))
        pts, faces = [], []
        for y in ys:
            for x in xs:
                pts.append((x, y, 100 + 0.02 * x + 0.01 * abs(y)))
        n = len(xs)
        for r in range(len(ys) - 1):
            for col in range(n - 1):
                a, b, d, e = r * n + col + 1, r * n + col + 2, (r + 1) * n + col + 1, (r + 1) * n + col + 2
                faces += [(a, b, e), (a, e, d)]
        def tin(name, points, tris):
            return (f'<Surface name="{name}"><Definition surfType="TIN"><Pnts>'
                    + "".join(f'<P id="{k}">{y} {x} {z}</P>' for k, (x, y, z) in enumerate(points, 1))
                    + "</Pnts><Faces>" + "".join(f"<F>{a} {b} {c}</F>" for a, b, c in tris) + "</Faces></Definition></Surface>")
        design = [(x, y, 102.0) for y in (-10, 10) for x in (0, 100)]
        text = ('<?xml version="1.0" encoding="UTF-8"?><LandXML xmlns="http://www.landxml.org/schema/LandXML-1.2" version="1.2">'
                '<Units><Metric linearUnit="meter" verticalLinearUnit="meter"/></Units><Surfaces>'
                + tin("EG", pts, faces) + tin("Road FG", design, [(1, 2, 4), (1, 4, 3)])
                + '</Surfaces><Alignments><Alignment name="Main" staStart="1000" length="100"><CoordGeom><Line length="100">'
                '<Start>0 0</Start><End>0 100</End></Line></CoordGeom><Profile><ProfAlign name="FG"><PVI>1000 102</PVI>'
                '<PVI>1100 102</PVI></ProfAlign></Profile></Alignment></Alignments>'
                '<PlanFeatures name="F"><PlanFeature name="Kerb"><CoordGeom><Line><Start>5 10 102.1</Start><End>5 90 102.1</End>'
                '</Line></CoordGeom><Feature code="FeatureLine"/></PlanFeature></PlanFeatures></LandXML>')
        path = Path(directory) / "road.xml"
        path.write_text(text, encoding="utf-8")
        tif = Path(directory) / "dem.tif"
        ds = gdal.GetDriverByName("GTiff").Create(str(tif), 60, 60, 1, gdal.GDT_Float32)
        ds.SetGeoTransform((-20, 2, 0, 70, 0, -2))
        from osgeo import osr
        srs = osr.SpatialReference(); srs.ImportFromEPSG(26915); ds.SetProjection(srs.ExportToWkt())
        band = ds.GetRasterBand(1)
        band.SetNoDataValue(-9999)
        band.SetUnitType("m")
        grid = np.fromfunction(lambda r, c: 95 + 0.1 * c, (60, 60), dtype=float); grid[0, 0] = -9999
        band.WriteArray(grid); ds = None
        return str(path), str(tif)

    def test_road_generation_switch_auto_width_and_restricted_area(self):
        from qgis.core import QgsProcessingFeedback, QgsRectangle

        class Recorder(QgsProcessingFeedback):
            def __init__(self):
                super().__init__()
                self.text, self.warnings = [], []

            def pushInfo(self, info):
                self.text.append(info)

            def pushWarning(self, warning):
                self.warnings.append(warning)

        algorithm = self.algorithms["landxml_3d_scene"]
        with tempfile.TemporaryDirectory() as directory:
            path, _tif = self._road_scene_files(directory)
            base = dict(self._params(path, "EPSG:26915"), METHOD=1, SURFACES="EG", RASTERS=[], CONTOURS="", WATER="",
                        SYNTHETIC="Main", SYN_GROUND="EG", SYN_CARRIAGEWAY=6.0, SYN_SHOULDER=1.5, SYN_MAX_WIDTH=10.0)

            def run(name, **extra):
                log = Recorder()
                result = algorithm.processAlgorithm(dict(base, OUTPUT_FOLDER=str(Path(directory) / name), **extra),
                                                    self.context, log)
                return result, "\n".join(log.text), "\n".join(log.warnings)

            with self.assertRaises(QgsProcessingException) as caught:      # ticked with nothing chosen: incomplete
                run("blank", SYN_GENERATE=True, SYNTHETIC="")
            self.assertIn("no road alignment is chosen", str(caught.exception))
            _r, text, _w = run("off", SYN_GENERATE=False)                     # off: terrain only, said so
            self.assertIn("'Generate a feasibility road' is off: 'Main' not generated", text)
            self.assertNotIn("Feasibility roads generated", text)
            _r, text, _w = run("old")                                         # no switch (old scripts): road built
            self.assertIn("Feasibility roads generated: 1 of 1 ('Main')", text)
            self.assertIn("strip 34 either side", text)                       # Auto: 3 + 1.5 + 10 + 20
            _r, text, _w = run("manual", SYN_GENERATE=True, CORRIDOR_WIDTH=30.0)
            self.assertIn("strip 30 either side of the generated road (manual width", text)
            _r, text, _w = run("corridor", SYN_GENERATE=True, CORRIDOR="Main")
            self.assertIn("34.5 either side of 'Main' (Auto, the generated road's section", text)
            _r, text, _w = run("corridor60", SYN_GENERATE=True, CORRIDOR="Main", CORRIDOR_WIDTH=60.0)
            self.assertNotIn("(Auto", text)                                   # an explicit width keeps its meaning
            narrow = QgsRectangle(0.0, -8.0, 100.0, 8.0)                      # the road (along x) needs 14.5 each side
            _r, text, warnings = run("narrow", SYN_GENERATE=True, AREA=narrow)
            self.assertIn("'Main': the chosen area leaves less than 14.5 either side", warnings)
            self.assertIn("The area is not widened", warnings)

    def test_feasibility_schedule_context_roads_cad_layers_and_road_strip(self):
        from qgis.core import QgsFeature, QgsGeometry, QgsPointXY, QgsProcessingFeedback, QgsVectorLayer
        from landxml_plugin.landxml.scene import load_scene, read_ply

        class Recorder(QgsProcessingFeedback):
            def __init__(self):
                super().__init__()
                self.text = []

            def pushInfo(self, info):
                self.text.append(info)

            def pushWarning(self, warning):
                self.text.append(warning)

        algorithm = self.algorithms["landxml_3d_scene"]
        with tempfile.TemporaryDirectory() as directory:
            path, _tif = self._road_scene_files(directory)
            text = Path(path).read_text(encoding="utf-8").replace(
                "</Alignments>", '<Alignment name="Side" staStart="0" length="100"><CoordGeom><Line length="100">'
                '<Start>30 0</Start><End>30 100</End></Line></CoordGeom></Alignment></Alignments>')
            Path(path).write_text(text, encoding="utf-8")
            cad = QgsVectorLayer("LineString?crs=EPSG:26915&field=Layer:string", "Lines", "memory")
            features = []
            for name, y in (("Fence", -20), ("Hedge", 20)):
                feature = QgsFeature(cad.fields())
                feature.setGeometry(QgsGeometry.fromPolylineXY([QgsPointXY(10, y), QgsPointXY(90, y)]))
                feature["Layer"] = name
                features.append(feature)
            cad.dataProvider().addFeatures(features)
            posts = QgsVectorLayer("Point?crs=EPSG:26915", "Posts", "memory")
            post = QgsFeature(); post.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(50, 40)))
            posts.dataProvider().addFeatures([post])
            params = dict(self._params(path, "EPSG:26915"), METHOD=1, SURFACES="EG", RASTERS=[], CONTOURS="", WATER="",
                          SYNTHETIC="Main; Side", SYN_GROUND="EG", SYN_CARRIAGEWAY=6.0, SYN_SHOULDER=1.5, SYN_MAX_WIDTH=10.0,
                          SYN_STRUCTURES="Main @ 1+040-1+090 = viaduct, depth 0.3; Main @ 1+042-1+052 = piers every 5, 2.0 x 1.0, "
                                         "cap 3 x 0.5; Side @ 0+040-0+060 = bridge, deck 101.5 to 101.5",
                          VECTORS=[cad, posts], EXTRUDE_HEIGHT=0.0, OUTPUT_FOLDER=str(Path(directory) / "plain"))
            with self.assertRaises(QgsProcessingException) as caught:        # no profile and no opt-in: a clear stop
                algorithm.processAlgorithm(params, self.context, Recorder())
            self.assertIn("follow the ground", str(caught.exception))
            log = Recorder()
            result = algorithm.processAlgorithm(dict(params, SYN_AT_GRADE=True, OUTPUT_FOLDER=str(Path(directory) / "s")),
                                                self.context, log)
            joined = "\n".join(log.text)
            self.assertIn("Scene area: a strip", joined)
            self.assertIn("'Side' has no profile", joined)
            self.assertIn("3 piers (3 from the pier schedule)", joined)
            self.assertIn("deck 0.30 deep", joined)
            self.assertIn("deck from 101.5 to 101.5", joined)
            self.assertIn("Feasibility roads generated: 2 of 2", joined)
            scene, folder = load_scene(result["SCENE"])
            origin = np.array(scene["origin"])
            eg = next(s for s in scene["surfaces"] if s["name"] == "EG")
            ground = read_ply(str(Path(folder) / eg["mesh"]))[0] + origin
            self.assertGreater(ground[:, 1].min(), -45.0)           # the strip, not the whole TIN (y from -50)
            side = next(s for s in scene["surfaces"] if s["name"].startswith("Side"))
            sxyz, _f, _rgb, _d, extra = read_ply(str(Path(folder) / side["mesh"]), extras=True)
            centre = (np.abs(extra["offset"]) < 1e-6) & (extra["station"] > 41) & (extra["station"] < 59)
            self.assertTrue(np.allclose(sxyz[centre, 2] + origin[2], 101.5, atol=1e-6))
            kinds = {line["kind"] for line in scene["lines"]}
            self.assertTrue({"Lines: Fence", "Lines: Hedge"} <= kinds, kinds)
            colour = {line["kind"]: str(line.get("color")) for line in scene["lines"]}
            self.assertNotEqual(colour["Lines: Fence"], colour["Lines: Hedge"])   # one colour per CAD layer
            solids = next(s for s in scene["surfaces"] if s["id"] == "solids")
            pole = read_ply(str(Path(folder) / solids["mesh"]))[0] + origin
            self.assertAlmostEqual(float(np.ptp(pole[:, 2])), 6.0, places=4)          # a post becomes a 6 m pole

    def test_triangle_budget_limits_the_refinement_along_a_design_edge(self):
        from landxml_plugin.landxml.scene import load_scene, read_ply

        algorithm = self.algorithms["landxml_3d_scene"]
        with tempfile.TemporaryDirectory() as directory:
            path, _tif = self._road_scene_files(directory)

            def ground_triangles(budget):
                params = dict(self._params(path, "EPSG:26915"), METHOD=1, SURFACES="EG = plain #cfd8c4; Road FG = depth over EG",
                              MAX_TRIANGLES=budget, OUTPUT_FOLDER=str(Path(directory) / f"scene{budget}"))
                scene, folder = load_scene(algorithm.processAlgorithm(params, self.context, self.feedback)["SCENE"])
                ground = next(item for item in scene["surfaces"] if item["id"] == "s1")
                return len(read_ply(str(Path(folder) / ground["mesh"]))[1])

            open_budget = ground_triangles(2_000_000)
            tight_budget = ground_triangles(60)
            self.assertGreater(open_budget, 300)                       # the design's edge is refined when there is room
            self.assertLess(tight_budget, open_budget)                 # and held back, not left to overrun, when there is not
            self.assertLessEqual(tight_budget, 200 + 60 // 20 + 3)     # the unrefined ground (200 triangles) plus the small allowance

    def test_vegetation_layers_become_plants_that_keep_clear_of_the_design(self):
        from qgis.core import QgsFeature, QgsGeometry, QgsPointXY, QgsVectorLayer
        from landxml_plugin.landxml.scene import load_scene

        algorithm = self.algorithms["landxml_3d_scene"]
        with tempfile.TemporaryDirectory() as directory:
            path, _tif = self._road_scene_files(directory)
            wood = QgsVectorLayer("Polygon?crs=EPSG:26915", "Wood", "memory")
            feature = QgsFeature()
            feature.setGeometry(QgsGeometry.fromPolygonXY([[QgsPointXY(0, -90), QgsPointXY(100, -90), QgsPointXY(100, 90), QgsPointXY(0, 90)]]))
            wood.dataProvider().addFeatures([feature])
            params = dict(self._params(path, "EPSG:26915"), METHOD=1, SURFACES="EG = plain #cfd8c4; Road FG = depth over EG",
                          VEGETATION=[wood], VEG_SPACING=10.0, VEG_HEIGHT=0.0, VEG_CLEAR=5.0,
                          OUTPUT_FOLDER=str(Path(directory) / "scene"))
            scene, folder = load_scene(algorithm.processAlgorithm(params, self.context, self.feedback)["SCENE"])
            veg = scene["vegetation"]
            self.assertEqual(veg["columns"], ["x", "y", "z", "height", "crown", "kind"])
            lines = (Path(folder) / veg["file"]).read_text().strip().splitlines()
            rows = [line.split(",") for line in lines]
            rows = [r for r in rows if len(r) == 6 and r[0].lstrip("-").replace(".", "", 1).isdigit()]
            self.assertEqual(len(rows), veg["count"])
            self.assertGreater(veg["count"], 20)                       # about one tree per 10 m cell over the wood
            self.assertLess(veg["count"], 200)                         # but the cleared corridor takes some away
            heights = [float(r[3]) for r in rows]
            kinds = [int(r[5]) for r in rows]
            self.assertTrue(all(0.5 <= h <= 1.1 for h, k in zip(heights, kinds) if k == 0))   # grass round 0.8 m
            self.assertTrue(all(1.2 <= h <= 2.4 for h, k in zip(heights, kinds) if k == 1))   # shrubs round 1.8 m

            params["OUTPUT_FOLDER"] = str(Path(directory) / "scene_none")
            params.pop("VEGETATION")
            plain, _folder = load_scene(algorithm.processAlgorithm(params, self.context, self.feedback)["SCENE"])
            self.assertNotIn("vegetation", plain)                      # no layer, no trees, nothing extra in the scene

    def test_other_roads_from_line_layers_and_landxml_files_are_built_and_can_be_driven(self):
        from qgis.core import QgsFeature, QgsGeometry, QgsPointXY, QgsVectorLayer
        from landxml_plugin.landxml.scene import load_scene

        algorithm = self.algorithms["landxml_3d_scene"]
        with tempfile.TemporaryDirectory() as directory:
            path, _tif = self._road_scene_files(directory)
            roads = QgsVectorLayer("LineString?crs=EPSG:26915", "Old road", "memory")
            feature = QgsFeature()
            feature.setGeometry(QgsGeometry.fromPolylineXY([QgsPointXY(10, -60), QgsPointXY(90, 60)]))
            roads.dataProvider().addFeatures([feature])
            params = dict(self._params(path, "EPSG:26915"), METHOD=1, SURFACES="EG = plain #cfd8c4",
                          DRIVE_LINES=[roads], EXTRA_LANDXML=[path], OUTPUT_FOLDER=str(Path(directory) / "scene"))
            scene, _folder = load_scene(algorithm.processAlgorithm(params, self.context, self.feedback)["SCENE"])
            surfaces = {item["name"]: item for item in scene["surfaces"]}
            self.assertIn("Old road (synthetic corridor)", surfaces)                  # a real road with side slopes
            self.assertEqual(surfaces["Old road (synthetic corridor)"]["style"]["attribute"], "road")
            corridors = [n for n in surfaces if n.endswith("(synthetic corridor)") and not n.startswith("Old road")]
            self.assertTrue(corridors)                                                # the other file's road, on its profile
            paths = {item["name"]: item for item in scene.get("paths", [])}
            self.assertIn("Old road", paths)
            old = paths["Old road"]
            self.assertGreater(old["stations"][-1], 100.0)
            levels = [point[2] for point in old["points"]]
            steps = [abs(b - a) for a, b in zip(levels, levels[1:])]
            self.assertLess(max(steps), 0.5)                                          # smoothed: no jumps between 2 m steps

    def test_a_waterway_line_becomes_a_ribbon_that_follows_the_ground(self):
        from qgis.core import QgsFeature, QgsGeometry, QgsPointXY, QgsVectorLayer
        from landxml_plugin.landxml.scene import load_scene, read_ply

        algorithm = self.algorithms["landxml_3d_scene"]
        with tempfile.TemporaryDirectory() as directory:
            path, _tif = self._road_scene_files(directory)
            river = QgsVectorLayer("LineString?crs=EPSG:26915", "River", "memory")
            feature = QgsFeature()
            feature.setGeometry(QgsGeometry.fromPolylineXY([QgsPointXY(10, -80), QgsPointXY(50, 0), QgsPointXY(90, 80)]))
            river.dataProvider().addFeatures([feature])
            params = dict(self._params(path, "EPSG:26915"), METHOD=1, SURFACES="EG = plain #cfd8c4; Road FG = depth over EG",
                          WATERWAYS=[river], WATER_WIDTH=8.0, OUTPUT_FOLDER=str(Path(directory) / "scene"))
            scene, folder = load_scene(algorithm.processAlgorithm(params, self.context, self.feedback)["SCENE"])
            water = [item for item in scene["surfaces"] if item["role"] == "water"]
            self.assertEqual([item["name"] for item in water], ["Waterway"])
            xyz, faces = read_ply(str(Path(folder) / water[0]["mesh"]))[:2]
            self.assertGreater(len(faces), 10)
            origin = scene["origin"]
            x = xyz[:, 0] + origin[0]                                   # meshes are relative to the scene origin
            self.assertGreater(float(x.max() - x.min()), 40.0)         # follows the line over the ground
            self.assertGreaterEqual(float(x.min()), 10.0 - 8.0)        # and stays within the line and half a width
            self.assertLessEqual(float(x.max()), 90.0 + 8.0)

    def test_dem_to_landxml_tin_adaptive_regular_and_masked(self):
        from qgis.core import QgsFeature, QgsGeometry, QgsPointXY, QgsRasterLayer, QgsVectorLayer
        from landxml_plugin.landxml.catalog import read_catalog
        from landxml_plugin.core import read_tin

        algorithm = self.algorithms["landxml_dem_to_tin"]
        with tempfile.TemporaryDirectory() as directory:
            _path, tif = self._road_scene_files(directory)
            layer = QgsRasterLayer(tif, "DEM")
            out = Path(directory) / "tin.xml"
            result = algorithm.processAlgorithm(dict(DEM=layer, TRIANGULATION=0, TOLERANCE=0.05, MAX_TRIANGLES=0, OUTPUT=str(out),
                                                     SURFACE_NAME="Ground"), self.context, self.feedback)
            self.assertEqual(read_catalog(str(out)).surfaces, ["Ground"])
            self.assertLessEqual(result["MAX_MISS"], 0.05 + 1e-6)
            band = gdal.Open(tif)
            full = 2 * (band.RasterXSize - 1) * (band.RasterYSize - 1)
            self.assertLess(result["TRIANGLES"], full)                     # an even slope needs few triangles
            _xyz, faces, _meta = read_tin(str(out), "Ground")
            self.assertEqual(len(faces), result["TRIANGLES"])

            grid = algorithm.processAlgorithm(dict(DEM=layer, TRIANGULATION=1, STEP=2, MAX_TRIANGLES=0,
                                                   OUTPUT=str(Path(directory) / "grid.xml")), self.context, self.feedback)
            self.assertGreater(grid["TRIANGLES"], result["TRIANGLES"])

            mask = QgsVectorLayer(f"Polygon?crs={layer.crs().authid()}", "Mask", "memory")
            extent = layer.extent()
            x0, y0 = extent.xMinimum() + extent.width() / 4, extent.yMinimum() + extent.height() / 4
            feature = QgsFeature()
            feature.setGeometry(QgsGeometry.fromPolygonXY([[QgsPointXY(x0, y0), QgsPointXY(x0 + extent.width() / 2, y0),
                                                            QgsPointXY(x0 + extent.width() / 2, y0 + extent.height() / 2),
                                                            QgsPointXY(x0, y0 + extent.height() / 2)]]))
            mask.dataProvider().addFeatures([feature])
            masked = algorithm.processAlgorithm(dict(DEM=layer, MASK=mask, TRIANGULATION=1, STEP=1, MAX_TRIANGLES=0,
                                                     OUTPUT=str(Path(directory) / "masked.xml")), self.context, self.feedback)
            self.assertLess(masked["TRIANGLES"], 2 * 0.3 * full)
            self.assertGreater(masked["TRIANGLES"], 0)

    def test_design_surface_from_shapes_on_a_dem_and_on_a_landxml_tin(self):
        from qgis.core import QgsFeature, QgsField, QgsGeometry, QgsPointXY, QgsRasterLayer, QgsVectorLayer
        from qgis.PyQt.QtCore import QVariant
        from landxml_plugin.landxml.catalog import read_catalog
        from landxml_plugin.landxml.common import descendants
        from landxml_plugin.landxml.parser import load_document

        algorithm = self.algorithms["landxml_design_shapes"]
        with tempfile.TemporaryDirectory() as directory:
            path, tif = self._road_scene_files(directory)              # a DEM rising 0.2 per metre eastwards, in metres
            ds_ = gdal.Open(tif, gdal.GA_Update)
            ds_.GetRasterBand(1).SetUnitType("m")
            ds_ = None
            shapes = QgsVectorLayer("Polygon?crs=EPSG:26915", "Shapes", "memory")
            shapes.dataProvider().addAttributes([QgsField("shape", QVariant.String), QgsField("level", QVariant.Double),
                                                 QgsField("floor", QVariant.Double), QgsField("volume", QVariant.Double),
                                                 QgsField("name", QVariant.String)])
            shapes.updateFields()

            def square(x, y, size, values):
                feature = QgsFeature(shapes.fields())
                feature.setGeometry(QgsGeometry.fromPolygonXY([[QgsPointXY(x, y), QgsPointXY(x + size, y),
                                                                QgsPointXY(x + size, y + size), QgsPointXY(x, y + size)]]))
                feature.setAttributes(values)
                return feature

            shapes.dataProvider().addFeatures([
                square(0, 0, 20, ["platform", 97.5, None, None, "Pad"]),
                square(40, 0, 15, ["basin", None, 96.0, None, "Pond"]),
                square(70, 20, 15, ["stockpile", None, None, 200.0, "Heap"]),
            ])
            out = Path(directory) / "design.xml"
            result = algorithm.processAlgorithm(dict(GROUND=QgsRasterLayer(tif, "DEM"), SHAPES=shapes, MARGIN=15.0, CELL=1.0,
                                                     OUTPUT_XML=str(out), REPORT=str(Path(directory) / "volumes.html"),
                                                     OUTPUT_DEM=str(Path(directory) / "design.tif")), self.context, self.feedback)
            self.assertEqual(read_catalog(str(out)).surfaces, ["Existing ground", "Design"])
            names = [f.attrib.get("name") for f in descendants(load_document(str(out)).root, "PlanFeature")]
            self.assertIn("Pad outline", names)
            self.assertTrue(any(name.startswith("Daylight") for name in names))
            self.assertGreater(result["CUT"], 0)
            self.assertGreater(result["FILL"], 200.0 * 0.95)                # the heap and the pad's fill
            report = (Path(directory) / "volumes.html").read_text(encoding="utf-8")
            self.assertIn("Heap", report)
            self.assertTrue((Path(directory) / "design.tif").exists())

            # the pond's storage, from the whole site's design surface, inside a basin area drawn around it
            area = QgsVectorLayer("Polygon?crs=EPSG:26915", "Area", "memory")
            area.dataProvider().addFeatures([square(33, -7, 29, [])])
            basin = self.algorithms["landxml_basin_storage"].processAlgorithm(dict(
                INPUT=str(out), BASIN_SURFACE="Design", BASIN_AREA=area, FREEBOARD=0.0, STAGE_STEP=0.5, METHOD=1,
                OUTPUT_CRS="EPSG:26915", VERTICAL_UNIT=1), self.context, self.feedback)
            self.assertAlmostEqual(basin["FLOOR_LEVEL"], 96.0, places=2)
            self.assertGreater(basin["RIM_VOLUME"], 15 * 15 * 0.5)       # at least half a metre over the floor
            with self.assertRaisesRegex(QgsProcessingException, "draw a basin area"):   # the site spills at its low edge
                self.algorithms["landxml_basin_storage"].processAlgorithm(dict(
                    INPUT=str(out), BASIN_SURFACE="Design", FREEBOARD=0.0, STAGE_STEP=0.5, METHOD=1,
                    OUTPUT_CRS="EPSG:26915", VERTICAL_UNIT=1), self.context, self.feedback)

            # the same platform on a LandXML TIN ground (the scene's EG surface), in the file's coordinates
            out2 = Path(directory) / "design_tin.xml"
            pad = QgsVectorLayer("Polygon?crs=EPSG:26915&field=shape:string&field=level:double", "Pad", "memory")
            pad.dataProvider().addFeatures([square(30, -20, 20, ["platform", 101.0])])
            result = algorithm.processAlgorithm(dict(self._params(path, "EPSG:26915"), METHOD=1, GROUND_SURFACE="EG", SHAPES=pad,
                                                     VERTICAL_UNIT=1, MARGIN=10.0, CELL=1.0, OUTPUT_XML=str(out2)),
                                                self.context, self.feedback)
            self.assertEqual(read_catalog(str(out2)).surfaces, ["Existing ground", "Design"])
            self.assertGreater(result["CUT"] + result["FILL"], 0)

            # a pad with a level at every vertex (PolygonZ) and a graded line (LineStringZ), from two layers
            from qgis.core import QgsLineString, QgsPoint, QgsPolygon
            pads = QgsVectorLayer("PolygonZ?crs=EPSG:26915&field=shape:string&field=name:string", "Pads", "memory")
            ring = QgsLineString([QgsPoint(0, 0, 99.0), QgsPoint(30, 0, 101.0), QgsPoint(30, 20, 101.5),
                                  QgsPoint(0, 20, 99.5), QgsPoint(0, 0, 99.0)])
            polygon = QgsPolygon()
            polygon.setExteriorRing(ring)
            f = QgsFeature(pads.fields())
            f.setGeometry(QgsGeometry(polygon))
            f.setAttributes(["pad", "Sloped pad"])
            pads.dataProvider().addFeatures([f])
            lines = QgsVectorLayer("LineStringZ?crs=EPSG:26915&field=name:string&field=width:double&field=mode:string",
                                   "Lines", "memory")
            g = QgsFeature(lines.fields())
            g.setGeometry(QgsGeometry(QgsLineString([QgsPoint(45, -10, 98.0), QgsPoint(75, 15, 99.0)])))
            g.setAttributes(["Swale", 1.0, "cut"])
            lines.dataProvider().addFeatures([g])
            out3 = Path(directory) / "graded.xml"
            result = algorithm.processAlgorithm(dict(GROUND=QgsRasterLayer(tif, "DEM"), SHAPES=pads, LINES=lines, MARGIN=15.0,
                                                     CELL=0.5, OUTPUT_XML=str(out3)), self.context, self.feedback)
            self.assertEqual(result["SHAPE_COUNT"], 2)
            from landxml_plugin.landxml.features import read_line_features
            feats, _w = read_line_features(load_document(str(out3)).root)
            outline = next(f for f in feats if f.name == "Sloped pad outline")
            self.assertEqual([round(p[2], 3) for p in outline.points][:4], [99.0, 101.0, 101.5, 99.5])   # vertex levels kept
            self.assertTrue(any(f.name == "Swale line" for f in feats))
            from landxml_plugin.core import read_tin
            xyz, faces, _m = read_tin(str(out3), "Design")
            from landxml_plugin.landxml.tin_overlay import TinIndex
            z = TinIndex(xyz, faces).sample(np.array([[15.0, 10.0]]))
            self.assertAlmostEqual(float(z[0]), 100.25, delta=0.3)        # inside the pad, from its vertex levels

    def test_finished_design_scene_needs_no_road_parameters(self):
        """A built corridor (ground, top, datum, coded feature lines) shown with nothing chosen: the ground plain,
        the top painted as the road with the design's own widths, the datum left out."""
        from landxml_plugin.landxml import corridor_build as cb
        from landxml_plugin.landxml.scene import load_scene
        from tests.test_section_editor import curved_road

        algorithm = self.algorithms["landxml_3d_scene"]
        with tempfile.TemporaryDirectory() as directory:
            road = curved_road(os.path.join(directory, "road.xml"))
            project = cb.new_project(road, "Curved", "FRL", "kenya_rdm13_2025_sections", "R4 single carriageway", True,
                                     80, {"type": "tin", "path": road, "surface": "EG"})
            corridor = cb.write_corridor_landxml(cb.build_corridor(project), os.path.join(directory, "corridor.xml"),
                                                 True, "civil3d")
            feedback = QgsProcessingFeedback()
            lines = []
            feedback.pushInfo = lines.append
            result = algorithm.processAlgorithm(dict(self._params(corridor, "EPSG:21037"), METHOD=1, SURFACES="", VERTICAL_UNIT=1,
                                                     OUTPUT_FOLDER=str(Path(directory) / "scene")), self.context, feedback)
            scene, _folder = load_scene(result["SCENE"])
            styles = {s["name"]: s["style"] for s in scene["surfaces"]}
            self.assertIn("EG", styles)
            self.assertNotIn("Corridor Datum", styles)
            top = styles["Corridor Top"]
            self.assertEqual(top["attribute"], "road")
            self.assertTrue(top["design"])
            self.assertAlmostEqual(top["carriageway"], 7.3, delta=0.05)          # 2 x 3.65 m lanes, read from ETW
            self.assertAlmostEqual(top["shoulder"], 2.5, delta=0.05)
            self.assertTrue(any("feature lines" in line for line in lines), lines)
            self.assertTrue(any("Finished design" in line for line in lines), lines)

    def test_road_scene_with_surfaces_rasters_contours_and_linework(self):
        from qgis.core import QgsFeature, QgsGeometry, QgsPointXY, QgsRasterLayer, QgsVectorLayer
        from landxml_plugin.landxml.scene import load_scene, read_ply

        algorithm = self.algorithms["landxml_3d_scene"]
        with tempfile.TemporaryDirectory() as directory:
            path, tif = self._road_scene_files(directory)
            raster = QgsRasterLayer(tif, "DEM")
            vector = QgsVectorLayer("LineString?crs=EPSG:26915", "Fence", "memory")
            feature = QgsFeature(); feature.setGeometry(QgsGeometry.fromPolylineXY([QgsPointXY(20, -30), QgsPointXY(80, -30)]))
            vector.dataProvider().addFeatures([feature])
            from qgis.core import QgsField
            from qgis.PyQt.QtCore import QVariant
            sheds = QgsVectorLayer("Polygon?crs=EPSG:26915&field=h:double", "Sheds", "memory")
            shed = QgsFeature(sheds.fields())
            shed.setGeometry(QgsGeometry.fromPolygonXY([[QgsPointXY(60, 20), QgsPointXY(70, 20), QgsPointXY(70, 30), QgsPointXY(60, 30)]]))
            shed.setAttributes([6.0])
            sheds.dataProvider().addFeatures([shed])
            params = dict(self._params(path, "EPSG:26915"), METHOD=1, SURFACES="EG = plain #cfd8c4; Road FG = depth over EG",
                          CONTOURS="EG = 0.5", RASTERS=[raster], RASTER_CONTOURS=1.0, VECTORS=[vector, sheds], STATION_LABELS=20,
                          EXTRUDE_FIELD="h", WATER="EG = 100.6",
                          TITLE="Test road", OUTPUT_FOLDER=str(Path(directory) / "scene"))
            result = algorithm.processAlgorithm(params, self.context, self.feedback)
            scene, folder = load_scene(result["SCENE"])
            self.assertEqual(scene["title"], "Test road")
            self.assertEqual([(s["id"], s["role"]) for s in scene["surfaces"]],
                             [("s1", "surface"), ("s2", "design"), ("r1", "raster"), ("s1_under", "existing_under"),
                              ("solids", "solid"), ("water5", "water")])
            solids = read_ply(str(Path(folder) / "solids.ply"))[0] + scene["origin"]
            self.assertAlmostEqual(float(solids[:, 2].max() - solids[:, 2].min()), 6.0, places=4)
            water = read_ply(str(Path(folder) / "water5.ply"))[0] + scene["origin"]
            self.assertTrue(np.allclose(water[:, 2], 100.6, atol=1e-4))
            self.assertLessEqual(water[:, 0].max(), 30.0 + 1e-6)          # EG = 100 + 0.02 x + 0.01 |y| is below 100.6 only for x < 30
            under = scene["surfaces"][3]
            self.assertEqual((under["visible"], under["pair"]), (False, {"before": ["s1_under"], "after": ["s2"]}))
            (drive_path,) = scene["paths"]
            self.assertEqual(drive_path["name"], "Main")
            self.assertAlmostEqual(drive_path["stations"][0], 1000.0, places=6)
            kinds = {line["kind"] for line in scene["lines"]}
            self.assertTrue({"contour", "index_contour", "alignment", "feature_line", "vector"} <= kinds)
            origin = np.array(scene["origin"])
            alignment = np.array(next(l for l in scene["lines"] if l["kind"] == "alignment")["points"]) + origin
            self.assertTrue(np.allclose(alignment[:, 2], 102.0))          # profile level, not draped
            fence = np.array(next(l for l in scene["lines"] if l["kind"] == "vector")["points"]) + origin
            self.assertTrue(np.allclose(fence[:, 2], 100 + 0.02 * fence[:, 0] + 0.01 * 30, atol=1e-6))   # draped on EG
            stations = sorted(l["text"] for l in scene["labels"] if l["kind"] == "station")
            self.assertEqual(stations[0], "1+000")
            self.assertEqual(len(stations), 6)
            levels = sorted({l["properties"]["level"] for l in scene["lines"] if l["properties"].get("surface") == "EG"})
            self.assertEqual(levels[0], 100.5)
            self.assertTrue(Path(result["VIEWER"]).is_file())
            # a corridor keeps only the triangles near the alignment
            narrow = algorithm.processAlgorithm(dict(params, RASTERS=[], VECTORS=[], CONTOURS="", CORRIDOR="Main", CORRIDOR_WIDTH=15,
                                                     OUTPUT_FOLDER=str(Path(directory) / "corridor")), self.context, self.feedback)
            corridor, corridor_folder = load_scene(narrow["SCENE"])
            eg = next(s for s in corridor["surfaces"] if s["name"] == "EG")
            from landxml_plugin.landxml.scene import read_ply as _read_ply
            exyz = _read_ply(str(Path(corridor_folder) / eg["mesh"]))[0] + corridor["origin"]
            self.assertLess(np.abs(exyz[:, 1]).max(), 15 + 10 + 1e-6)     # only ground near the alignment is kept
            self.assertGreater(eg["triangles"], 10)          # the ground under the design is left out
            part = algorithm.processAlgorithm(dict(params, RASTERS=[], VECTORS=[], CONTOURS="", CORRIDOR="Main", CORRIDOR_WIDTH=15,
                                                   STATION_FROM=1050, STATION_TO=1080,
                                                   OUTPUT_FOLDER=str(Path(directory) / "part")), self.context, self.feedback)
            stretch, _ = load_scene(part["SCENE"])
            from landxml_plugin.landxml.scene import read_ply
            ground = read_ply(str(Path(directory) / "part" / next(s["mesh"] for s in stretch["surfaces"] if s["name"] == "EG")))[0]
            self.assertLessEqual(np.ptp(ground[:, 0]), 70.0)    # stations 1050–1080 ± 15 m, whole 10 m cells (full corridor: 100)
            self.assertEqual([v["name"] for v in stretch["views"]], ["left", "right", "along"])
            # a finished-road surface carries station and offset for the viewer's road painting
            road = algorithm.processAlgorithm(dict(params, RASTERS=[], VECTORS=[], CONTOURS="", SURFACES="EG; Road FG = road: 8, 2, 2",
                                                   OUTPUT_FOLDER=str(Path(directory) / "road")), self.context, self.feedback)
            road_scene, road_folder = load_scene(road["SCENE"])
            surface = next(s for s in road_scene["surfaces"] if s["name"] == "Road FG")
            self.assertEqual((surface["style"]["attribute"], surface["style"]["carriageway"], surface["style"]["lanes"]), ("road", 8.0, 2))
            xyz, _faces, rgb, _depth, extra = read_ply(str(Path(road_folder) / surface["mesh"]), extras=True)
            xyz = xyz + road_scene["origin"]
            self.assertTrue(np.allclose(extra["station"], 1000 + xyz[:, 0], atol=1e-3))
            self.assertTrue(np.allclose(extra["offset"], -xyz[:, 1], atol=1e-3))     # right of travel (east) is south
            self.assertIn("Drive through", Path(road["VIEWER"]).read_text(encoding="utf-8"))
            # feasibility: a synthetic corridor on the profile, its slopes run out to the ground, ground cut under it
            concept = algorithm.processAlgorithm(dict(params, RASTERS=[], VECTORS=[], CONTOURS="", WATER="", SURFACES="EG",
                                                      SYNTHETIC="Main", SYN_CARRIAGEWAY=20.0, OUTPUT_FOLDER=str(Path(directory) / "concept")),
                                                 self.context, self.feedback)
            concept_scene, concept_folder = load_scene(concept["SCENE"])
            synthetic = next(s for s in concept_scene["surfaces"] if "synthetic" in s["name"])
            self.assertEqual((synthetic["role"], synthetic["style"]["attribute"]), ("design", "road"))
            sxyz, _f, _rgb, _d, sextra = read_ply(str(Path(concept_folder) / synthetic["mesh"]), extras=True)
            centre_z = sxyz[np.abs(sextra["offset"]) < 1e-6][:, 2] + concept_scene["origin"][2]
            self.assertTrue(np.allclose(centre_z, 102.0, atol=1e-4), centre_z[:5])
            self.assertTrue(any(s["role"] == "existing_under" for s in concept_scene["surfaces"]))
            # structures: a typed box culvert and a bridge stretch, drawn as concept solids with their own views
            built = algorithm.processAlgorithm(dict(params, RASTERS=[], VECTORS=[], CONTOURS="", WATER="", SURFACES="EG",
                                                    SYNTHETIC="Main", SYN_GROUND="EG", SYN_STRUCTURES="1+030 = box 2 x 1.5 x 1.0; 1+060-1+080 = bridge, span 10",
                                                    OUTPUT_FOLDER=str(Path(directory) / "structures")), self.context, self.feedback)
            built_scene, _built_folder = load_scene(built["SCENE"])
            concept = [s for s in built_scene["surfaces"] if s["name"] == "Structures (concept) (proposed)"]
            self.assertTrue(concept and concept[0]["proposed"])
            bridge_layers = {s["id"] for s in built_scene["surfaces"] if s["id"].startswith("structures_")}
            callouts = [label for label in built_scene["labels"] if label["kind"] == "structure"]
            self.assertTrue(any(label["text"].startswith("Proposed bridge") for label in callouts), callouts)
            for label in callouts:                     # each hides with its layers in the viewer
                self.assertTrue(label["layers"])
                if label["text"].startswith("Proposed bridge"):
                    self.assertTrue(bridge_layers & set(label["layers"]))
                else:
                    self.assertEqual(label["layers"], ["structures"])
            names = [v["name"] for v in built_scene["views"]]
            self.assertTrue(any(n.startswith("box 1+030") for n in names), names)
            self.assertTrue(any(n.startswith("Bridge 10") for n in names), names)
            with self.assertRaises(QgsProcessingException):
                algorithm.processAlgorithm(dict(params, RASTERS=[], VECTORS=[], CONTOURS="", WATER="", SURFACES="EG",
                                                SYNTHETIC="Main", SYN_GROUND="Nothing", OUTPUT_FOLDER=str(Path(directory) / "x")),
                                           self.context, self.feedback)
            params["RASTERS"] = []
            del raster
        with self.assertRaises(QgsProcessingException):
            algorithm.processAlgorithm(dict(params, SURFACES="Road FG = depth"), self.context, self.feedback)

    def test_mixed_unit_scene_and_explicit_dem_elevations(self):
        from qgis.core import QgsRasterLayer
        from landxml_plugin.landxml.scene import load_scene, read_ply
        from landxml_plugin.scene_algorithm import Area, raster_mesh

        source = str(ROOT / "tests/fixtures/generic/customary_mixed.xml")
        crs = QgsCoordinateReferenceSystem.fromProj(
            "+proj=utm +zone=15 +datum=NAD83 +units=ft +no_defs"
        )
        with tempfile.TemporaryDirectory() as directory:
            params = dict(
                INPUT=source,
                METHOD=1,
                OUTPUT_CRS=crs,
                SURFACES="EG",
                SYNTHETIC="Road",
                SYN_CARRIAGEWAY=20,
                SYN_SHOULDER=0,
                SYN_CAMBER=2,
                SYN_BRIDGES=False,
                SYN_STRUCTURES="12+50 = box 1 x 3 x 1",
                OUTPUT_FOLDER=str(Path(directory) / "scene"),
            )
            result = self.algorithms["landxml_3d_scene"].processAlgorithm(
                params, self.context, self.feedback
            )
            scene, folder = load_scene(result["SCENE"])
            surface = next(s for s in scene["surfaces"] if "synthetic" in s["name"])
            xyz, _f, _rgb, _d, extra = read_ply(
                str(Path(folder) / surface["mesh"]), extras=True
            )
            xyz += scene["origin"]
            self.assertAlmostEqual(
                float(xyz[np.isclose(extra["offset"], 10), 2][0]), 101.93904, places=5
            )
            self.assertEqual(scene["paths"][0]["station_unit"], "foot")
            self.assertTrue(any("box 12+50" in s["text"] for s in scene["labels"]))
            missing = Path(directory) / "missing.xml"
            missing.write_text(
                Path(source).read_text().replace(' verticalLinearUnit="meter"', "")
            )
            with self.assertRaisesRegex(QgsProcessingException, "unit is unknown"):
                self.algorithms["landxml_3d_scene"].processAlgorithm(
                    dict(params, INPUT=str(missing)), self.context, self.feedback
                )
            path = str(Path(directory) / "dem.tif")
            ds = gdal.GetDriverByName("GTiff").Create(path, 3, 3, 1, gdal.GDT_Float32)
            ds.SetGeoTransform((0, 1, 0, 3, 0, -1))
            ds.SetProjection(crs.toWkt())
            ds.GetRasterBand(1).WriteArray(np.full((3, 3), 30.48))
            ds.GetRasterBand(1).SetUnitType("m")
            ds = None
            raster = QgsRasterLayer(path, "metric DEM")
            xyz, _f = raster_mesh(
                raster, crs, Area((0, 0, 3, 3)), 1000, self.feedback, "foot"
            )
            self.assertTrue(np.allclose(xyz[:, 2], 100, atol=1e-5))
            del raster
            ds = gdal.Open(path, gdal.GA_Update)
            ds.GetRasterBand(1).SetUnitType("")
            ds = None
            raster = QgsRasterLayer(path, "unknown DEM")
            with self.assertRaisesRegex(
                QgsProcessingException, "Raster elevation unit"
            ):
                raster_mesh(
                    raster, crs, Area((0, 0, 3, 3)), 1000, self.feedback, "foot"
                )
            xyz, _f = raster_mesh(
                raster, crs, Area((0, 0, 3, 3)), 1000, self.feedback, "foot", "meter"
            )
            self.assertTrue(np.allclose(xyz[:, 2], 100, atol=1e-5))
            del raster

    def test_centreline_levels_follow_the_profile_across_near_equal_element_joins(self):
        from landxml_plugin.road_features import centerlines_3d

        text = ('<?xml version="1.0"?><LandXML xmlns="http://www.landxml.org/schema/LandXML-1.2" version="1.2">'
                '<Units><Metric linearUnit="meter"/></Units><Alignments><Alignment name="A" staStart="0" length="150">'
                '<CoordGeom><Line><Start>0 0</Start><End>50 0</End></Line>'
                '<Line><Start>50.00000000001 0</Start><End>100 0</End></Line>'
                '<Line><Start>100.00000000002 0</Start><End>150 0</End></Line></CoordGeom>'
                '<Profile><ProfAlign name="FRL"><PVI>0 100</PVI><PVI>150 115</PVI></ProfAlign></Profile>'
                '</Alignment></Alignments></LandXML>')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "joins.xml"
            path.write_text(text, encoding="utf-8")
            ((name, start, end, stored),) = centerlines_3d(str(path), 2.0)
            self.assertAlmostEqual(end - start, 150.0, places=6)
            # stored order is northing easting: the alignment runs along the first coordinate
            self.assertTrue(np.allclose(stored[:, 2], 100 + 0.1 * stored[:, 0], atol=1e-6))
            self.assertEqual(len(stored), 4)                     # one point per join, not two
            dense = centerlines_3d(str(path), 2.0, max_step=5.0)[0][3]
            self.assertLessEqual(np.hypot(*np.diff(dense[:, :2], axis=0).T).max(), 5.0 + 1e-9)

    def test_basin_storage_check_table_and_units(self):
        algorithm = self.algorithms["landxml_basin_storage"]
        with tempfile.TemporaryDirectory() as directory:
            params = self._params(BASIN, "EPSG:26915")
            params.update(BASIN_SURFACE="Test Pond", REQUIRED_VOLUME=300.0, FREEBOARD=0.5, STAGE_STEP=0.5,
                          REPORT=str(Path(directory) / "basin.html"), TABLE_CSV=str(Path(directory) / "basin.csv"))
            result = algorithm.processAlgorithm(params, self.context, self.feedback)
            self.assertAlmostEqual(result["RIM_VOLUME"], 360.0, places=6)
            self.assertAlmostEqual(result["FREEBOARD_VOLUME"], 270.0 + 5 / 6, places=6)
            self.assertEqual((result["RIM_LEVEL_USED"], result["SPILL_LEVEL"], result["FLOOR_LEVEL"]), (3.0, 3.0, 0.0))
            self.assertEqual(result["CHECK"], "PASS TO RIM ONLY")
            rows = Path(directory, "basin.csv").read_text(encoding="utf-8").splitlines()
            self.assertEqual(rows[0], "level_m,depth_m,water_area_m²,storage_m³")
            self.assertEqual(rows[-1], "3.0000,3.0000,192.0000,360.0000")
            self.assertIn("Capacity: PASS TO RIM ONLY", Path(directory, "basin.html").read_text(encoding="utf-8"))

        yards = dict(params, VOLUME_UNITS=1, REQUIRED_VOLUME=300.0, REPORT="", TABLE_CSV="")
        result = algorithm.processAlgorithm(yards, self.context, self.feedback)
        self.assertEqual(result["VOLUME_UNIT"], "CY")
        self.assertAlmostEqual(result["RIM_VOLUME"], 360.0 / 0.9144 ** 3, places=6)
        self.assertEqual(result["CHECK"], "PASS")  # 300 CY is about 229 m³

        warnings = []
        feedback = QgsProcessingFeedback()
        feedback.pushWarning = warnings.append
        algorithm.processAlgorithm(dict(params, RIM_LEVEL=3.5, REQUIRED_VOLUME=None, REPORT="", TABLE_CSV=""), self.context, feedback)
        self.assertTrue(any("above the spill level" in text for text in warnings))
        with self.assertRaises(QgsProcessingException):
            algorithm.processAlgorithm(dict(params, BASIN_SURFACE="", REPORT="", TABLE_CSV=""), self.context, self.feedback)

    def test_grading_vertical_unit_choice(self):
        algorithm = self.algorithms["landxml_grading_quantities"]
        with tempfile.TemporaryDirectory() as directory:
            undeclared = Path(directory) / "undeclared.xml"
            undeclared.write_text(Path(GRADING).read_text(encoding="utf-8").replace(' verticalLinearUnit="meter"', ""),
                                  encoding="utf-8")
            params = self._params(str(undeclared), "EPSG:26915")
            with self.assertRaisesRegex(QgsProcessingException, "Vertical unit"):
                algorithm.processAlgorithm(params, self.context, self.feedback)
            result = algorithm.processAlgorithm(dict(params, VERTICAL_UNIT=1), self.context, self.feedback)
            self.assertAlmostEqual(result["CUT_VOLUME"], 100.0, places=6)
        declared = self._params(GRADING, "EPSG:26915")
        self.assertAlmostEqual(algorithm.processAlgorithm(dict(declared, VERTICAL_UNIT=1), self.context,
                                                          self.feedback)["CUT_VOLUME"], 100.0, places=6)
        with self.assertRaisesRegex(QgsProcessingException, "declares the vertical unit"):
            algorithm.processAlgorithm(dict(declared, VERTICAL_UNIT=2), self.context, self.feedback)

    def test_grading_tools_accept_design_and_existing_surfaces(self):
        params = self._params(GRADING, "EPSG:26915")
        quantities = self.algorithms["landxml_grading_quantities"].processAlgorithm(
            dict(params, VOLUME_SURFACE="Pad FG", EXISTING_SURFACE="Pad EG"), self.context, self.feedback)
        self.assertAlmostEqual(quantities["CUT_VOLUME"], 100.0, places=6)
        self.assertAlmostEqual(quantities["FILL_VOLUME"], 100.0, places=6)
        self.assertAlmostEqual(quantities["PLAN_AREA"], 200.0, places=6)
        with self.assertRaises(QgsProcessingException):
            self.algorithms["landxml_grading_quantities"].processAlgorithm(
                dict(params, VOLUME_SURFACE="Pad EG", EXISTING_SURFACE="Pad EG"), self.context, self.feedback)
        balance = self.algorithms["landxml_earthwork_balance"].processAlgorithm(
            dict(params, VOLUME_SURFACES="Pad FG | Pad EG; Pad Earthworks", SHRINKAGE="0.9"), self.context, self.feedback)
        self.assertEqual(balance["SITE_COUNT"], 2)
        self.assertAlmostEqual(balance["TOTAL_CUT"], 200.0, places=6)
        self.assertAlmostEqual(balance["TOTAL_FILL"], 200.0, places=6)
        comparison = self.algorithms["landxml_grading_revision_comparison"].processAlgorithm(
            dict(params, SURFACE_A="Pad Earthworks", SURFACE_B="Pad FG", EXISTING_B="Pad EG", OUTPUT="memory:"),
            self.context, self.feedback)
        for key in ("CUT_CHANGE", "FILL_CHANGE", "NET_CHANGE"):
            self.assertAlmostEqual(comparison[key], 0.0, places=6)

    def test_elevation_unit_is_accepted_as_the_vertical_unit(self):
        from landxml_plugin.landxml.parser import load_document

        text = Path(GRADING).read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "elevation.xml"
            path.write_text(text.replace(' verticalLinearUnit="meter"', ' elevationUnit="meter"'), encoding="utf-8")
            self.assertEqual(load_document(str(path)).vertical_unit, "meter")
            both = Path(directory) / "both.xml"
            both.write_text(text.replace(' verticalLinearUnit="meter"', ' verticalLinearUnit="meter" elevationUnit="foot"'),
                            encoding="utf-8")
            self.assertEqual(load_document(str(both)).vertical_unit, "meter")

    def test_grading_tools_read_existing_ground_from_another_file(self):
        import re

        text = Path(GRADING).read_text(encoding="utf-8")
        without_ground = re.sub(r'<Surface name="Pad EG">.*?</Surface>', "", text, count=1, flags=re.S)
        self.assertNotIn('<Surface name="Pad EG">', without_ground)
        with tempfile.TemporaryDirectory() as directory:
            design_file = Path(directory) / "design.xml"
            design_file.write_text(without_ground, encoding="utf-8")
            ground_file = Path(directory) / "survey.xml"
            ground_file.write_text(text, encoding="utf-8")
            params = self._params(str(design_file), "EPSG:26915")
            quantities = self.algorithms["landxml_grading_quantities"]
            with self.assertRaises(QgsProcessingException):          # not in the design file
                quantities.processAlgorithm(dict(params, VOLUME_SURFACE="Pad FG", EXISTING_SURFACE="Pad EG"),
                                            self.context, self.feedback)
            result = quantities.processAlgorithm(
                dict(params, VOLUME_SURFACE="Pad FG", EXISTING_SURFACE="Pad EG", EXISTING_FILE=str(ground_file)),
                self.context, self.feedback)
            self.assertAlmostEqual(result["CUT_VOLUME"], 100.0, places=6)
            self.assertAlmostEqual(result["FILL_VOLUME"], 100.0, places=6)
            balance = self.algorithms["landxml_earthwork_balance"].processAlgorithm(
                dict(params, VOLUME_SURFACES="Pad FG | Pad EG", EXISTING_FILE=str(ground_file), SHRINKAGE="0.9"),
                self.context, self.feedback)
            self.assertAlmostEqual(balance["TOTAL_CUT"], 100.0, places=6)
            comparison = self.algorithms["landxml_grading_revision_comparison"].processAlgorithm(
                dict(params, SURFACE_A="Pad Earthworks", SURFACE_B="Pad FG", EXISTING_B="Pad EG",
                     EXISTING_FILE=str(ground_file), OUTPUT="memory:"), self.context, self.feedback)
            for key in ("CUT_CHANGE", "FILL_CHANGE", "NET_CHANGE"):
                self.assertAlmostEqual(comparison[key], 0.0, places=6)
            # an existing ground in other coordinates is refused rather than silently giving zero
            far = Path(directory) / "far.xml"
            far.write_text(re.sub(r"(<P id=\"\d+\">)(\d+)", lambda m: m.group(1) + str(int(m.group(2)) + 9000), text),
                           encoding="utf-8")
            with self.assertRaisesRegex(QgsProcessingException, "does not reach"):
                quantities.processAlgorithm(
                    dict(params, VOLUME_SURFACE="Pad FG", EXISTING_SURFACE="Pad EG", EXISTING_FILE=str(far)),
                    self.context, self.feedback)

    def test_earthwork_balance_sites_report_and_table(self):
        algorithm = self.algorithms["landxml_earthwork_balance"]
        with tempfile.TemporaryDirectory() as directory:
            params = self._params(BALANCE, "EPSG:26915")
            params.update(VOLUME_SURFACES="", SHRINKAGE="0.9", TOPSOIL_DEPTH=0.15,
                          REPORT=str(Path(directory) / "balance.html"), TABLE_CSV=str(Path(directory) / "balance.csv"))
            result = algorithm.processAlgorithm(params, self.context, self.feedback)
            self.assertEqual(result["SITE_COUNT"], 2)
            self.assertAlmostEqual(result["TOTAL_CUT"], 100.0, places=6)
            self.assertAlmostEqual(result["TOTAL_FILL"], 200.0, places=6)
            self.assertAlmostEqual(result["NET_VOLUME"], 100.0, places=6)
            rows = Path(directory, "balance.csv").read_text(encoding="utf-8").splitlines()
            self.assertEqual(rows[0], "factor,site,cut_in_place_m³,usable_compacted_m³,fill_m³,surplus_m³,shortfall_m³")
            self.assertEqual(rows[-1], "0.900,TOTAL,100.000,90.000,200.000,0.000,110.000")
            report = Path(directory, "balance.html").read_text(encoding="utf-8")
            for expected in ("Site A Earthworks", "Site B Earthworks", "Topsoil stripping"):
                self.assertIn(expected, report)
            self.assertNotIn("Yard EG", report)
        one = algorithm.processAlgorithm(dict(params, VOLUME_SURFACES="Site B Earthworks", REPORT="", TABLE_CSV=""),
                                         self.context, self.feedback)
        self.assertEqual(one["SITE_COUNT"], 1)
        for bad in ("Site B Earthworks; Site B Earthworks", "Nope"):
            with self.subTest(bad=bad), self.assertRaises(QgsProcessingException):
                algorithm.processAlgorithm(dict(params, VOLUME_SURFACES=bad, REPORT="", TABLE_CSV=""), self.context, self.feedback)
        with self.assertRaises(QgsProcessingException):
            algorithm.processAlgorithm(dict(params, SHRINKAGE="0", REPORT="", TABLE_CSV=""), self.context, self.feedback)

    def test_grading_revision_comparison_zones_and_change_raster(self):
        from qgis.core import QgsFeature, QgsGeometry, QgsVectorLayer

        algorithm = self.algorithms["landxml_grading_revision_comparison"]
        zones = QgsVectorLayer("Polygon?crs=EPSG:26915&field=name:string", "zones", "memory")
        feature = QgsFeature(zones.fields())
        feature.setGeometry(QgsGeometry.fromWkt("POLYGON((-1 -1, 11 -1, 11 21, -1 21, -1 -1))"))
        feature.setAttributes(["Pad"])
        zones.dataProvider().addFeatures([feature])
        with tempfile.TemporaryDirectory() as directory:
            params = self._params(BALANCE, "EPSG:26915")
            params.update(SURFACE_A="Site A Earthworks", SURFACE_B="Site B Earthworks", LABEL_A="Rev 1", LABEL_B="Rev 2",
                          ZONES=zones, ZONE_FIELD="name", OUTPUT="memory:", RESOLUTION=1.0,
                          REPORT=str(Path(directory) / "compare.html"), CHANGE_RASTER=str(Path(directory) / "change.tif"))
            result = algorithm.processAlgorithm(params, self.context, self.feedback)
            self.assertAlmostEqual(result["CUT_CHANGE"], -100.0, places=6)
            self.assertAlmostEqual(result["FILL_CHANGE"], 0.0, places=6)
            self.assertAlmostEqual(result["NET_CHANGE"], 100.0, places=6)
            rows = {f["zone"]: f for f in self.context.getMapLayer(result["OUTPUT"]).getFeatures()}
            self.assertEqual(set(rows), {"Pad", "Outside zones", "All"})
            self.assertAlmostEqual(rows["Pad"]["cut_a"], 100.0, places=6)
            self.assertAlmostEqual(rows["Outside zones"]["fill_b"], 100.0, places=6)
            raster = gdal.Open(result["CHANGE_RASTER"])
            band = raster.GetRasterBand(1)
            values = band.ReadAsArray()
            valid = values[values != band.GetNoDataValue()]
            self.assertAlmostEqual(float(valid.max()), 1.9, places=3)  # cell centre at 0.5 m: 0 − (0.5 − 10) / 5
            self.assertTrue(np.isclose(valid, 1.0).any())
            band = raster = None
            text = Path(directory, "compare.html").read_text(encoding="utf-8")
            self.assertIn("Rev 1 cut", text)
            self.assertIn("By zone", text)
        with self.assertRaises(QgsProcessingException):
            algorithm.processAlgorithm(dict(params, INPUT_B="/nonexistent.xml", REPORT="", CHANGE_RASTER=None, ZONES=None),
                                       self.context, self.feedback)
        with self.assertRaises(QgsProcessingException):
            algorithm.processAlgorithm(dict(params, SURFACE_B="", REPORT="", CHANGE_RASTER=None, ZONES=None),
                                       self.context, self.feedback)

    def test_complete_export_only_retains_available_layers(self):
        road_layers = {"alignments", "alignment_elements", "station_points"}
        for source, crs, expected, rasters in (
            (ALIGNMENTS_ONLY, "EPSG:26915", road_layers, 0),
            (OPENROADS, "EPSG:2277", {"breaklines", "surface_boundary"}, 1),
            (COMPLETE_ROAD, "EPSG:26915", road_layers | {
                "profiles", "profile_controls", "centerlines_3d", "cross_sections",
                "feature_lines", "breaklines", "surface_boundary",
            }, 2),
        ):
            with self.subTest(source=source), tempfile.TemporaryDirectory() as directory:
                self.context = QgsProcessingContext()
                project = QgsProject()
                self.context.setProject(project)
                params = self._params(source, crs)
                params.update(OUTPUT_DIR=directory, RESOLUTION=1, CONTOUR_INTERVAL=1)
                self.algorithms["landxml_complete_road_design"].processAlgorithm(
                    params, self.context, self.feedback
                )
                package = ogr.Open(str(Path(directory) / (Path(source).stem + "_GIS.gpkg")))
                self.assertEqual({layer.GetName() for layer in package}, expected)
                self.assertTrue(all(layer.GetFeatureCount() > 0 for layer in package))
                package = None
                queued = self.context.layersToLoadOnCompletion()
                self.assertEqual(
                    {uri.split("|layername=")[1] for uri in queued if "_GIS.gpkg|" in uri},
                    expected,
                )
                self.assertEqual(len(list(Path(directory).glob("*.tif"))), rasters)
                self.assertEqual(len(list(Path(directory).glob("*_Contours.gpkg"))), rasters)

    def test_complete_export_availability_respects_filters(self):
        with tempfile.TemporaryDirectory() as directory:
            params = self._params(COMPLETE_ROAD, "EPSG:26915")
            params.update(OUTPUT_DIR=directory, ALIGNMENT="Short", SURFACE="Design",
                          RESOLUTION=1, CONTOUR_INTERVAL=1)
            with patch.object(self.feedback, "pushInfo") as info:
                self.algorithms["landxml_complete_road_design"].processAlgorithm(
                    params, self.context, self.feedback
                )
            package = ogr.Open(str(Path(directory) / "complete_road_GIS.gpkg"))
            self.assertEqual({layer.GetName() for layer in package}, {
                "alignments", "alignment_elements", "surface_boundary",
            })
            self.assertEqual(next(iter(package.GetLayerByName("alignments"))).GetField("name"), "Short")
            package = None
            messages = "\n".join(call.args[0] for call in info.call_args_list)
            for name in ("station_points", "profiles", "centerlines_3d", "cross_sections", "feature_lines", "breaklines"):
                self.assertIn(name, messages)
            self.assertEqual(len(list(Path(directory).glob("*.tif"))), 1)

    def test_complete_export_unchecked_outputs_stay_excluded(self):
        with tempfile.TemporaryDirectory() as directory:
            params = self._params(COMPLETE_ROAD, "EPSG:26915")
            params["OUTPUT_DIR"] = directory
            for parameter in self.algorithms["landxml_complete_road_design"].parameterDefinitions():
                if parameter.name().startswith("INCLUDE_"):
                    params[parameter.name()] = False
            params["INCLUDE_CENTERLINES"] = True
            self.algorithms["landxml_complete_road_design"].processAlgorithm(
                params, self.context, self.feedback
            )
            package = ogr.Open(str(Path(directory) / "complete_road_GIS.gpkg"))
            self.assertEqual({layer.GetName() for layer in package}, {"centerlines_3d"})
            self.assertEqual(package.GetLayer(0).GetFeatureCount(), 1)
            package = None
            self.assertEqual(len(list(Path(directory).iterdir())), 1)

    def test_complete_export_no_available_requested_data_leaves_no_empty_package(self):
        project = QgsProject()
        self.context.setProject(project)
        with tempfile.TemporaryDirectory() as directory:
            params = self._params(ALIGNMENTS_ONLY, "EPSG:26915")
            params.update(OUTPUT_DIR=directory, INCLUDE_ALIGNMENTS=False, INCLUDE_STATIONS=False)
            self.algorithms["landxml_complete_road_design"].processAlgorithm(
                params, self.context, self.feedback
            )
            self.assertEqual(list(Path(directory).iterdir()), [])
            self.assertEqual(self.context.layersToLoadOnCompletion(), {})

    def test_complete_export_drops_empty_contours_and_keeps_dem(self):
        project = QgsProject()
        self.context.setProject(project)
        with tempfile.TemporaryDirectory() as directory:
            params = self._params(OPENROADS, "EPSG:2277")
            params.update(OUTPUT_DIR=directory, RESOLUTION=1, CONTOUR_INTERVAL=1000)
            self.algorithms["landxml_complete_road_design"].processAlgorithm(
                params, self.context, self.feedback
            )
            self.assertEqual(list(Path(directory).glob("*_Contours.gpkg")), [])
            self.assertEqual(len(list(Path(directory).glob("*.tif"))), 1)
            self.assertFalse(any("_Contours" in uri for uri in self.context.layersToLoadOnCompletion()))

    def test_complete_export_invalid_profile_still_raises(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "invalid.xml"
            source.write_text(Path(COMPLETE_ROAD).read_text().replace("<PVI>0 1</PVI>", "<PVI>bad</PVI>"))
            params = self._params(str(source), "EPSG:26915")
            params["OUTPUT_DIR"] = str(Path(directory) / "export")
            with self.assertRaisesRegex(QgsProcessingException, "Profile 'Design' is invalid"):
                self.algorithms["landxml_complete_road_design"].processAlgorithm(
                    params, self.context, self.feedback
                )
            self.assertEqual(self.context.layersToLoadOnCompletion(), {})

    def test_complete_export_descriptive_terrain_filenames(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "combined.xml"
            source.write_text(
                Path(COMPLETE_ROAD).read_text(encoding="utf-8").replace(
                    '<Surface name="Design">', '<Surface name="FG Road/Top">'
                ), encoding="utf-8",
            )
            algorithm = self.algorithms["landxml_complete_road_design"]
            for selection in ("", "FG Road/Top"):
                folder = Path(directory) / ("all" if not selection else "selected")
                params = self._params(str(source), "EPSG:32637")
                params.update(OUTPUT_DIR=str(folder), SURFACE=selection,
                              INCLUDE_DEM=True, INCLUDE_CONTOURS=True, RESOLUTION=1, CONTOUR_INTERVAL=1)
                algorithm.processAlgorithm(params, self.context, self.feedback)
                names = {path.name for path in folder.iterdir()}
                stem = "combined_Finished_Grade_FG_Road_Top"
                self.assertIn(stem + "_DEM.tif", names)
                self.assertIn(stem + "_Contours.gpkg", names)
                self.assertIn("combined_GIS.gpkg", names)
                self.assertEqual("combined_Existing_Ground_EG_DEM.tif" in names, not bool(selection))
                raster = gdal.Open(str(folder / (stem + "_DEM.tif")))
                self.assertEqual(raster.RasterCount, 1)
                raster = None
                contours = ogr.Open(str(folder / (stem + "_Contours.gpkg")))
                self.assertIsNotNone(contours.GetLayerByName("contours"))
                contours = None

    def test_complete_export_loads_results_after_completion(self):
        sys.path.append(str(Path(QgsApplication.pkgDataPath()) / "python" / "plugins"))
        try:
            from processing.gui.Postprocessing import handleAlgorithmResults
        except ImportError:                  # QGIS 4.4 moved result handling out of the Python Processing plugin
            self.skipTest("processing.gui.Postprocessing is not in this QGIS")

        project = QgsProject()
        self.context.setProject(project)
        algorithm = self.algorithms["landxml_complete_road_design"]
        self.assertTrue(algorithm.parameterDefinition("LOAD_OUTPUTS").defaultValue())
        with tempfile.TemporaryDirectory() as directory:
            params = self._params(COMPLETE_ROAD, "EPSG:32637")
            params.update(OUTPUT_DIR=directory, RESOLUTION=1, CONTOUR_INTERVAL=1)
            # Existing files in the output directory are not results of this run.
            (Path(directory) / "unrelated.tif").write_text("not an exported layer")
            result = algorithm.processAlgorithm(params, self.context, self.feedback)
            queued = self.context.layersToLoadOnCompletion()
            self.assertTrue(queued)
            self.assertEqual(project.mapLayers(), {})
            self.assertFalse(any("unrelated" in uri for uri in queued))
            self.assertTrue(handleAlgorithmResults(algorithm, self.context, self.feedback, result))
            layers = list(project.mapLayers().values())
            self.assertEqual(len(layers), len(queued))
            self.assertTrue(all(layer.isValid() for layer in layers))
            names = {layer.name() for layer in layers}
            self.assertIn("complete_road_GIS — alignments", names)
            self.assertIn("complete_road_Existing_Ground_EG_DEM", names)
            self.assertIn("complete_road_Design_Contours", names)
            for layer in layers:
                self.assertEqual(layer.customProperty("landxml/source_path"), COMPLETE_ROAD)
            # Drawing order (top of the layer tree first): points, then the
            # alignment and other lines, contours, and the DEMs at the bottom.
            order = [layer.name() for layer in project.layerTreeRoot().layerOrder()]
            rank = {name: i for i, name in enumerate(order)}
            dems = [name for name in order if name.endswith("_DEM")]
            contours = [name for name in order if name.endswith("_Contours")]
            self.assertTrue(dems and contours)
            self.assertLess(max(rank[name] for name in contours), min(rank[name] for name in dems))
            self.assertLess(rank["complete_road_GIS — alignments"], min(rank[name] for name in contours))
            self.assertLess(rank["complete_road_GIS — station_points"], rank["complete_road_GIS — alignments"])
            self.assertEqual(order[-len(dems):], dems)
            project.clear()

    def test_complete_export_map_loading_can_be_disabled_or_have_no_project(self):
        project = QgsProject()
        for load, with_project in ((False, True), (True, False)):
            with self.subTest(load=load, project=with_project), tempfile.TemporaryDirectory() as directory:
                self.context = QgsProcessingContext()
                if with_project:
                    self.context.setProject(project)
                params = self._params(CORRIDOR, "EPSG:32637")
                params.update(OUTPUT_DIR=directory, LOAD_OUTPUTS=load, INCLUDE_DEM=False, INCLUDE_CONTOURS=False)
                self.algorithms["landxml_complete_road_design"].processAlgorithm(params, self.context, self.feedback)
                self.assertTrue((Path(directory) / "corridor_synthetic_GIS.gpkg").exists())
                self.assertEqual(self.context.layersToLoadOnCompletion(), {})
                self.assertEqual(project.mapLayers(), {})

    def test_complete_export_contours_only_do_not_queue_temporary_dems(self):
        project = QgsProject()
        self.context.setProject(project)
        with tempfile.TemporaryDirectory() as directory:
            params = self._params(COMPLETE_ROAD, "EPSG:32637")
            params.update(OUTPUT_DIR=directory, INCLUDE_DEM=False, INCLUDE_CONTOURS=True,
                          RESOLUTION=1, CONTOUR_INTERVAL=1)
            self.algorithms["landxml_complete_road_design"].processAlgorithm(params, self.context, self.feedback)
            queued = self.context.layersToLoadOnCompletion()
            self.assertTrue(any("_Contours.gpkg" in uri for uri in queued))
            self.assertFalse(any(uri.endswith(".tif") for uri in queued))
            self.assertEqual(list(Path(directory).glob("*.tif")), [])

    def test_failed_complete_export_does_not_queue_partial_results(self):
        project = QgsProject()
        self.context.setProject(project)
        with tempfile.TemporaryDirectory() as directory:
            params = self._params(CORRIDOR, "EPSG:32637")
            params.update(OUTPUT_DIR=directory, INCLUDE_DEM=True)
            with patch("landxml_plugin.complete_export.rasterize_tin", side_effect=ValueError("raster failed")):
                with self.assertRaisesRegex(ValueError, "raster failed"):
                    self.algorithms["landxml_complete_road_design"].processAlgorithm(params, self.context, self.feedback)
            self.assertEqual(self.context.layersToLoadOnCompletion(), {})
            self.assertEqual(project.mapLayers(), {})

    def test_cancelled_complete_export_does_not_queue_results(self):
        project = QgsProject()
        self.context.setProject(project)
        self.feedback.cancel()
        with tempfile.TemporaryDirectory() as directory:
            params = self._params(CORRIDOR, "EPSG:32637")
            params["OUTPUT_DIR"] = directory
            for parameter in self.algorithms["landxml_complete_road_design"].parameterDefinitions():
                if parameter.name().startswith("INCLUDE_"):
                    params[parameter.name()] = False
            with patch("landxml_plugin.complete_export.read_alignments", return_value=([], [])):
                with self.assertRaisesRegex(QgsProcessingException, "cancelled"):
                    self.algorithms["landxml_complete_road_design"].processAlgorithm(params, self.context, self.feedback)
            self.assertEqual(self.context.layersToLoadOnCompletion(), {})
            self.assertEqual(project.mapLayers(), {})

    def test_tin_geotiff_and_complete_export(self):
        with tempfile.TemporaryDirectory() as directory:
            raster = self._params(OPENROADS, "EPSG:2277")
            raster.update(OUTPUT=str(Path(directory) / "tiny.tif"), RESOLUTION=1)
            self.algorithms["landxml_tin_to_geotiff"].processAlgorithm(
                raster, self.context, self.feedback
            )
            dataset = gdal.Open(raster["OUTPUT"])
            self.assertIsNotNone(dataset)
            self.assertEqual(dataset.RasterCount, 1)
            self.assertIn("2277", dataset.GetProjection())
            dataset = None

            folder = Path(directory) / "complete"
            complete = self._params(OPENROADS, "EPSG:2277")
            complete["OUTPUT_DIR"] = str(folder)
            for key in (
                "INCLUDE_ALIGNMENTS",
                "INCLUDE_CENTERLINES",
                "INCLUDE_PROFILES",
                "INCLUDE_STATIONS",
                "INCLUDE_CROSSSECTIONS",
                "INCLUDE_FEATURELINES",
                "INCLUDE_SURFACE_BOUNDARY",
                "INCLUDE_DEM",
                "INCLUDE_CONTOURS",
            ):
                complete[key] = False
            complete["INCLUDE_BREAKLINES"] = True
            self.algorithms["landxml_complete_road_design"].processAlgorithm(
                complete, self.context, self.feedback
            )
            package = ogr.Open(str(folder / "terrain_minimal_GIS.gpkg"))
            self.assertIsNotNone(package)
            layer = package.GetLayerByName("breaklines")
            self.assertIsNotNone(layer)
            self.assertEqual(layer.GetFeatureCount(), 1)
            self.assertEqual(next(iter(layer)).GetField("source_user_id"), "42")
            package = None

    def test_complete_export_alignment_elements_and_profile_graph(self):
        with tempfile.TemporaryDirectory() as directory:
            params = self._params(CIVIL3D, "EPSG:26915")
            params["OUTPUT_DIR"] = directory
            for key in (
                "INCLUDE_CENTERLINES",
                "INCLUDE_STATIONS",
                "INCLUDE_CROSSSECTIONS",
                "INCLUDE_FEATURELINES",
                "INCLUDE_BREAKLINES",
                "INCLUDE_SURFACE_BOUNDARY",
                "INCLUDE_DEM",
                "INCLUDE_CONTOURS",
            ):
                params[key] = False
            params["INCLUDE_ALIGNMENTS"] = True
            params["INCLUDE_PROFILES"] = True
            self.algorithms["landxml_complete_road_design"].processAlgorithm(
                params, self.context, self.feedback
            )
            package = ogr.Open(str(Path(directory) / "road_minimal_GIS.gpkg"))
            alignments = package.GetLayerByName("alignments")
            self.assertEqual(alignments.GetFeatureCount(), 1)
            alignment = next(iter(alignments))
            self.assertEqual(alignment.GetField("source_vendor"), "Civil 3D")
            self.assertEqual(alignment.GetField("source_name"), "Road A")
            self.assertEqual(alignment.GetField("station_start"), 100)
            self.assertEqual(
                package.GetLayerByName("alignment_elements").GetFeatureCount(), 3
            )
            graph = package.GetLayerByName("profiles")
            self.assertEqual(graph.GetFeatureCount(), 1)
            self.assertEqual(graph.GetSpatialRef().GetAuthorityCode(None), "26915")
            controls = package.GetLayerByName("profile_controls")
            self.assertEqual(controls.GetFeatureCount(), 3)
            package = None

    def test_complete_export_profiles_are_near_and_clear_of_plan(self):
        for mode in ("stored", "offset", "reproject", "feet", "profiles_only", "no_plan"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                source = ROOT / "tests/fixtures/generic/profile_layout.xml"
                if mode in ("feet", "no_plan"):
                    text = source.read_text()
                    if mode == "feet":
                        text = text.replace('<Metric linearUnit="meter"/>', '<Imperial linearUnit="USSurveyFoot"/>')
                    else:
                        text = "\n".join(line for line in text.splitlines() if "<CoordGeom>" not in line)
                    source = Path(directory) / (mode + ".xml")
                    source.write_text(text)
                params = self._params(str(source), "EPSG:2277" if mode == "feet" else "EPSG:26915")
                params.update(OUTPUT_DIR=str(Path(directory) / "out"), RESOLUTION=30,
                              INCLUDE_DEM=mode == "stored", INCLUDE_CONTOURS=False)
                if mode == "offset":
                    params.update(METHOD=3, DX=100000, DY=-200000)
                elif mode == "reproject":
                    params.update(METHOD=5, SOURCE_CRS=QgsCoordinateReferenceSystem("EPSG:26915"),
                                  OUTPUT_CRS=QgsCoordinateReferenceSystem("EPSG:4326"))
                elif mode in ("profiles_only", "no_plan"):
                    for definition in self.algorithms["landxml_complete_road_design"].parameterDefinitions():
                        if definition.name().startswith("INCLUDE_"):
                            params[definition.name()] = definition.name() == "INCLUDE_PROFILES"
                self.algorithms["landxml_complete_road_design"].processAlgorithm(params, self.context, self.feedback)
                with ogr.Open(str(Path(params["OUTPUT_DIR"]) / (source.stem + "_GIS.gpkg"))) as package:
                    graph = package.GetLayerByName("profiles")
                    controls = package.GetLayerByName("profile_controls")
                    if mode == "no_plan":
                        self.assertIsNone(graph.GetSpatialRef())
                        self.assertIsNone(controls.GetSpatialRef())
                        feature = next(iter(graph))
                        self.assertEqual(feature.GetGeometryRef().GetPoint_2D(0), (900000, 0))
                        continue
                    self.assertIsNotNone(graph.GetSpatialRef(), "Profile drawings need the output map CRS")
                    self.assertEqual(graph.GetSpatialRef().GetAuthorityCode(None),
                                     params["OUTPUT_CRS"].authid().split(":")[1])
                    self.assertTrue(controls.GetSpatialRef().IsSame(graph.GetSpatialRef()))
                    plan_bounds = [layer.GetExtent() for layer in package
                                   if layer.GetGeomType() != ogr.wkbNone and
                                   layer.GetName() not in ("profiles", "profile_controls") and layer.GetFeatureCount()]
                    if mode == "stored":
                        dem = gdal.Open(str(next(Path(params["OUTPUT_DIR"]).glob("*_DEM.tif"))))
                        x, dx, _, y, _, dy = dem.GetGeoTransform()
                        plan_bounds.append((x, x + dx * dem.RasterXSize, y + dy * dem.RasterYSize, y))
                        dem = None
                    if mode == "profiles_only":
                        plan_bounds = [(500000, 500200, 4500000, 4500100)]
                    xmin = min(b[0] for b in plan_bounds)
                    ymin = min(b[2] for b in plan_bounds)
                    span = max(max(b[1] for b in plan_bounds) - xmin, max(b[3] for b in plan_bounds) - ymin)
                    rows = []
                    for feature in graph:
                        line = feature.GetGeometryRef()
                        envelope = line.GetEnvelope()
                        matching = [point for point in controls
                                    if point["alignment_name"] == feature["alignment_name"] and
                                    point["profile_name"] == feature["profile_name"]]
                        self.assertGreater(len(matching), 0)
                        top = max([envelope[3]] + [point.GetGeometryRef().GetY() for point in matching])
                        bottom = min([envelope[2]] + [point.GetGeometryRef().GetY() for point in matching])
                        self.assertLess(top, ymin)
                        self.assertAlmostEqual(envelope[0], xmin)
                        self.assertLessEqual(envelope[1] - xmin, span * 1.01)
                        rows.append((bottom, top))
                        start, end = feature["station_start"], feature["station_end"]
                        self.assertIn(start, (900000, 300000))
                        self.assertIn(end, (900200, 300100))
                        scale = (line.GetX(line.GetPointCount() - 1) - line.GetX(0)) / (end - start)
                        first_elevation = 0 if feature["profile_name"] == "Design" and start == 900000 else (90 if start == 900000 else -10)
                        for point in matching:
                            geometry = point.GetGeometryRef()
                            self.assertAlmostEqual(geometry.GetX(), xmin + (point["station"] - start) * scale)
                            self.assertAlmostEqual(geometry.GetY(), line.GetY(0) + (point["elevation"] - first_elevation) * scale)
                    self.assertEqual(len(rows), 3)
                    rows.sort(reverse=True)
                    self.assertLess(ymin - rows[0][1], span * 0.25)
                    for previous, following in zip(rows, rows[1:]):
                        self.assertLess(following[1], previous[0])
                        self.assertLess(previous[0] - following[1], span * 0.25)

    def _loaded(self, name="memory:"):
        # A destination Processing will load, so result post-processors attach.
        return QgsProcessingOutputLayerDefinition(name, QgsProject.instance())

    def _post_process(self, destination):
        layer = self.context.getMapLayer(destination)
        details = self.context.layerToLoadOnCompletionDetails(destination)
        details.postProcessor().postProcessLayer(layer, self.context, self.feedback)
        return layer

    def test_profile_cut_fill_tables_map_and_report(self):
        with tempfile.TemporaryDirectory() as directory:
            report = str(Path(directory) / "profile.html")
            params = self._params(CORRIDOR, "EPSG:32637")
            params.update(
                OUTPUT="memory:",
                SEGMENTS=self._loaded(),
                TRANSITIONS=self._loaded(),
                REPORT=report,
                INTERVAL=50,
                FORMATION_WIDTH=10,
                FILL_SLOPE=2,
                CUT_SLOPE=2,
                HIGH_FILL=0.9,
            )
            result = self.algorithms["landxml_profile_cut_fill"].processAlgorithm(
                params, self.context, self.feedback
            )
            table = self.context.getMapLayer(result["OUTPUT"])
            rows = sorted(table.getFeatures(), key=lambda f: f["station"])
            self.assertEqual([f["station"] for f in rows], [0, 50, 100, 150, 200])
            self.assertEqual(rows[1]["station_label"], "0+050.00")
            self.assertAlmostEqual(rows[1]["depth"], 0.5)
            self.assertEqual(rows[1]["kind"], "fill")
            self.assertEqual(rows[3]["kind"], "cut")
            segments = self._post_process(result["SEGMENTS"])
            self.assertEqual(segments.featureCount(), 2)
            self.assertEqual(segments.renderer().type(), "categorizedSymbol")
            self.assertEqual(segments.customProperty("landxml/source_path"), CORRIDOR)
            fill = next(f for f in segments.getFeatures() if f["kind"] == "fill")
            self.assertEqual(fill["severity"], "high fill")
            line = fill.geometry().asPolyline()
            self.assertEqual((line[0].x(), line[0].y()), (5000, 1000))
            self.assertEqual((line[-1].x(), line[-1].y()), (5000, 1100))
            transitions = self.context.getMapLayer(result["TRANSITIONS"])
            point = next(transitions.getFeatures())
            self.assertEqual(point["transition"], "fill→cut")
            self.assertEqual(point.geometry().asPoint().y(), 1100)
            self.assertEqual(result["TRANSITION_COUNT"], 1)
            text = Path(report).read_text(encoding="utf-8")
            self.assertIn("Preliminary level-section estimate", text)
            self.assertIn("<svg", text)

    def test_profile_cut_fill_requires_profile_pair(self):
        with self.assertRaisesRegex(QgsProcessingException, "existing-ground profile"):
            self.algorithms["landxml_profile_cut_fill"].processAlgorithm(
                {"INPUT": CIVIL3D, "OUTPUT": "memory:"}, self.context, self.feedback
            )

    def test_corridor_quantities_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            report = str(Path(directory) / "corridor.html")
            params = self._params(CORRIDOR, "EPSG:32637")
            params.update(
                OUTPUT="memory:",
                VOLUMES="memory:",
                SIDE_SLOPES=self._loaded(),
                FOOTPRINT="memory:",
                REPORT=report,
                USE_DATUM=False,
            )
            result = self.algorithms["landxml_corridor_quantities"].processAlgorithm(
                params, self.context, self.feedback
            )
            self.assertAlmostEqual(result["CUT_VOLUME"], 575)
            self.assertAlmostEqual(result["FILL_VOLUME"], 575)
            self.assertAlmostEqual(result["FILL_SLOPE_AREA"], 100 * 5 ** 0.5)
            table = self.context.getMapLayer(result["OUTPUT"])
            self.assertEqual(table.featureCount(), 5)
            first = min(table.getFeatures(), key=lambda f: f["station"])
            self.assertAlmostEqual(first["fill_area"], 12)
            self.assertAlmostEqual(first["m_pave"], 1)
            self.assertAlmostEqual(first["m_base"], 2)
            self.assertEqual(first["ground_surface"], "EG Surface")
            volumes = self.context.getMapLayer(result["VOLUMES"])
            self.assertEqual(volumes.featureCount(), 4)
            slopes = self._post_process(result["SIDE_SLOPES"])
            self.assertEqual(slopes.featureCount(), 8)
            band = next(
                f for f in slopes.getFeatures() if f["side"] == "left" and f["sta_start"] == 0
            )
            self.assertEqual(band["kind"], "fill")
            self.assertAlmostEqual(band["plan_area"], 75)
            self.assertLess(band.geometry().boundingBox().xMaximum(), 5000 - 4.99)
            footprint = self.context.getMapLayer(result["FOOTPRINT"])
            self.assertEqual(footprint.featureCount(), 4)
            self.assertIn("Corridor material quantities", Path(report).read_text(encoding="utf-8"))

    def test_corridor_quantities_without_sections(self):
        with self.assertRaisesRegex(QgsProcessingException, "cross-sections"):
            self.algorithms["landxml_corridor_quantities"].processAlgorithm(
                {"INPUT": OPENROADS, "OUTPUT": "memory:"}, self.context, self.feedback
            )

    def test_earthwork_volume_unit_selection(self):
        source = Path(CORRIDOR).read_text(encoding="utf-8")
        metric = '<Metric linearUnit="meter" verticalLinearUnit="meter" areaUnit="squareMeter" volumeUnit="cubicMeter"/>'
        for linear, crs, option, factor, label in (
            ("meter", "EPSG:32637", 0, 1.0, "m³"),
            ("foot", "+proj=utm +zone=37 +datum=WGS84 +units=ft +no_defs", 0, 1 / 27, "CY"),
            ("usSurveyFoot", "EPSG:2277", 0, (1200 / 3937 / 0.9144) ** 3, "CY"),
            ("meter", "EPSG:32637", 1, 1 / 0.9144 ** 3, "CY"),
            ("meter", "EPSG:32637", 2, 1 / 0.3048 ** 3, "CF"),
            ("usSurveyFoot", "EPSG:2277", 2, (1200 / 3937 / 0.3048) ** 3, "CF"),
            ("usSurveyFoot", "EPSG:2277", 3, (1200 / 3937) ** 3, "m³"),
        ):
            with self.subTest(unit=linear, option=option), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "source.xml"
                declaration = metric if linear == "meter" else (
                    f'<Imperial linearUnit="{linear}" verticalLinearUnit="{linear}" volumeUnit="cubicYard"/>'
                )
                # Recorded SurfVolume is already expressed in its declared volume unit.
                xml = source.replace(metric, declaration)
                if linear != "meter":
                    recorded_factor = 1 / 27 if linear == "foot" else (1200 / 3937 / 0.9144) ** 3
                    xml = xml.replace('volFill="100"', f'volFill="{100 * recorded_factor:.15g}"')
                    xml = xml.replace('volTotal="100"', f'volTotal="{100 * recorded_factor:.15g}"')
                path.write_text(xml, encoding="utf-8")
                p = self._params(str(path), crs)
                if linear == "foot":
                    p["OUTPUT_CRS"] = QgsCoordinateReferenceSystem.fromProj(crs)
                p.update(OUTPUT="memory:", VOLUMES="memory:", FOOTPRINT="memory:", USE_DATUM=False, VOLUME_UNITS=option,
                         REPORT=str(Path(directory) / "corridor.html"))
                result = self.algorithms["landxml_corridor_quantities"].processAlgorithm(p, self.context, self.feedback)
                self.assertEqual(result["VOLUME_UNIT"], label)
                self.assertAlmostEqual(result["CUT_VOLUME"], 575 * factor)
                volumes = list(self.context.getMapLayer(result["VOLUMES"]).getFeatures())
                self.assertAlmostEqual(sum(f["fill_volume"] for f in volumes), result["FILL_VOLUME"])
                self.assertTrue(all(f["volume_unit"] == label for f in volumes))
                self.assertAlmostEqual(min(f["mass_ordinate"] for f in volumes), -575 * factor)
                footprint = list(self.context.getMapLayer(result["FOOTPRINT"]).getFeatures())
                self.assertAlmostEqual(sum(f["cut_volume"] for f in footprint), result["CUT_VOLUME"])
                self.assertTrue(all(f["volume_unit"] == label for f in footprint))
                report = Path(p["REPORT"]).read_text(encoding="utf-8")
                self.assertIn(f"Cut volume ({label})", report)
                self.assertIn(f"Volume ({label})", report)  # material volumes
                p.update(OUTPUT=str(Path(directory) / "difference.tif"), REPORT=str(Path(directory) / "surface.html"),
                         BASE_SURFACE="EG", COMPARE_SURFACE="Design", RESOLUTION=1)
                result = self.algorithms["landxml_surface_cut_fill"].processAlgorithm(p, self.context, self.feedback)
                self.assertEqual(result["VOLUME_UNIT"], label)
                self.assertAlmostEqual(result["fill_volume"], 100 * factor)
                dataset = gdal.Open(p["OUTPUT"])
                self.assertAlmostEqual(float(dataset.GetRasterBand(1).ReadAsArray()[5, 5]), 1)
                dataset = None
                report = Path(p["REPORT"]).read_text(encoding="utf-8")
                self.assertIn(f"Civil 3D ({label})", report)
                self.assertIn(f"Fill volume ({label})", report)
                value = f"{100 * factor:,.2f}"
                self.assertIn(f">Fill</td><td class='num'>{value}</td><td class='num'>{value}</td><td class='num'>0.00</td>",
                              report.replace(">-0.00</td>", ">0.00</td>"))
                p.update(OUTPUT="memory:", REPORT=str(Path(directory) / "profile.html"), FORMATION_WIDTH=10)
                self.algorithms["landxml_profile_cut_fill"].processAlgorithm(p, self.context, self.feedback)
                self.assertIn(f"Cut volume ({label})", Path(p["REPORT"]).read_text(encoding="utf-8"))

    def test_earthwork_volume_selectors_default_to_automatic(self):
        for tool in ("landxml_profile_cut_fill", "landxml_corridor_quantities", "landxml_surface_cut_fill"):
            algorithm = self.algorithms[tool]
            parameter = algorithm.parameterDefinition("VOLUME_UNITS")
            self.assertEqual(parameter.defaultValue(), 0)
            self.assertEqual(parameter.options(), ["Automatic (CY for feet; m³ for metric)",
                                                 "Cubic yards (CY)", "Cubic feet (CF)", "Cubic metres (m³)"])
            p = self._params(CORRIDOR, "EPSG:32637")
            p.update(OUTPUT="memory:", VOLUME_UNITS=99, FORMATION_WIDTH=10)
            with self.subTest(tool=tool), self.assertRaisesRegex(QgsProcessingException, "Unknown volume units"):
                algorithm.processAlgorithm(p, self.context, self.feedback)

    def test_earthwork_volumes_require_explicit_vertical_units(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "no_vertical.xml"
            path.write_text(Path(CORRIDOR).read_text(encoding="utf-8").replace(' verticalLinearUnit="meter"', ''), encoding="utf-8")
            for tool in ("landxml_profile_cut_fill", "landxml_corridor_quantities", "landxml_surface_cut_fill"):
                p = self._params(str(path), "EPSG:32637")
                output = str(Path(directory) / "result.html")
                p.update(FORMATION_WIDTH=10, OUTPUT="memory:", REPORT=output)
                with self.subTest(tool=tool), self.assertRaisesRegex(QgsProcessingException, "known horizontal and vertical"):
                    self.algorithms[tool].processAlgorithm(p, self.context, self.feedback)
                self.assertFalse(Path(output).exists())

    def test_surface_cut_fill_matches_recorded_volume(self):
        with tempfile.TemporaryDirectory() as directory:
            params = self._params(CORRIDOR, "EPSG:32637")
            params.update(
                BASE_SURFACE="EG",
                COMPARE_SURFACE="Design",
                RESOLUTION=1,
                OUTPUT=str(Path(directory) / "diff.tif"),
                REPORT=str(Path(directory) / "diff.html"),
            )
            result = self.algorithms["landxml_surface_cut_fill"].processAlgorithm(
                params, self.context, self.feedback
            )
            # The hidden (i="1") triangle beyond x = 10 is excluded.
            self.assertAlmostEqual(result["fill_volume"], 100)
            self.assertEqual(result["cut_volume"], 0)
            self.assertAlmostEqual(result["compared_area"], 100)
            dataset = gdal.Open(params["OUTPUT"])
            band = dataset.GetRasterBand(1).ReadAsArray()
            self.assertAlmostEqual(float(band[5, 5]), 1)
            dataset = None
            self.assertIn("Civil 3D volume surface", Path(params["REPORT"]).read_text(encoding="utf-8"))

    def test_tin_geotiff_skips_invisible_faces(self):
        with tempfile.TemporaryDirectory() as directory:
            raster = self._params(CORRIDOR, "EPSG:32637")
            raster.update(OUTPUT=str(Path(directory) / "design.tif"), RESOLUTION=1, SURFACE="Design")
            self.algorithms["landxml_tin_to_geotiff"].processAlgorithm(
                raster, self.context, self.feedback
            )
            dataset = gdal.Open(raster["OUTPUT"])
            band = dataset.GetRasterBand(1)
            values = band.ReadAsArray()
            nodata = band.GetNoDataValue()
            self.assertEqual(values.shape, (10, 20))
            self.assertAlmostEqual(float(values[5, 5]), 101)
            self.assertEqual(float(values[8, 15]), nodata)
            dataset = None

    def test_station_relative_cross_sections_are_placed(self):
        params = self._params(CORRIDOR, "EPSG:32637")
        params.update(OUTPUT="memory:", POINTS="memory:")
        result = self.algorithms["landxml_cross_sections"].processAlgorithm(
            params, self.context, self.feedback
        )
        lines = self.context.getMapLayer(result["OUTPUT"])
        self.assertEqual(lines.featureCount(), 10)
        self.assertTrue(QgsWkbTypes.hasZ(lines.wkbType()))
        first = next(
            f for f in lines.getFeatures() if f["station"] == 0 and f["surface_name"] == "EG Surface"
        )
        self.assertEqual(first["placement"], "station-offset")
        start = next(first.geometry().vertices())
        self.assertEqual((start.x(), start.y(), start.z()), (4970, 1000, 100))
        points = self.context.getMapLayer(result["POINTS"])
        offsets = sorted({round(f["offset"], 3) for f in points.getFeatures() if f["station"] == 0})
        self.assertEqual(offsets[0], -30)

        with tempfile.TemporaryDirectory() as directory:
            complete = self._params(CORRIDOR, "EPSG:32637")
            complete["OUTPUT_DIR"] = directory
            for key in (
                "INCLUDE_ALIGNMENTS",
                "INCLUDE_CENTERLINES",
                "INCLUDE_PROFILES",
                "INCLUDE_STATIONS",
                "INCLUDE_FEATURELINES",
                "INCLUDE_BREAKLINES",
                "INCLUDE_SURFACE_BOUNDARY",
                "INCLUDE_DEM",
                "INCLUDE_CONTOURS",
            ):
                complete[key] = False
            complete["INCLUDE_CROSSSECTIONS"] = True
            self.algorithms["landxml_complete_road_design"].processAlgorithm(
                complete, self.context, self.feedback
            )
            package = ogr.Open(str(Path(directory) / "corridor_synthetic_GIS.gpkg"))
            layer = package.GetLayerByName("cross_sections")
            self.assertEqual(layer.GetFeatureCount(), 10)
            self.assertIsNone(package.GetLayerByName("cross_sections_2d"))
            package = None

    def test_alignment_output_remembers_source_for_viewer(self):
        params = self._params(CORRIDOR, "EPSG:32637")
        params["OUTPUT"] = self._loaded()
        result = self.algorithms["landxml_alignments_to_vector"].processAlgorithm(
            params, self.context, self.feedback
        )
        layer = self._post_process(result["OUTPUT"])
        self.assertEqual(layer.customProperty("landxml/source_path"), CORRIDOR)

    def test_surface_cut_fill_detects_and_matches_names(self):
        with tempfile.TemporaryDirectory() as directory:
            params = self._params(CORRIDOR, "EPSG:32637")
            params.update(RESOLUTION=1, OUTPUT=str(Path(directory) / "auto.tif"))
            result = self.algorithms["landxml_surface_cut_fill"].processAlgorithm(
                params, self.context, self.feedback
            )
            self.assertAlmostEqual(result["fill_volume"], 100)
            params.update(BASE_SURFACE="eg", COMPARE_SURFACE="desi", OUTPUT=str(Path(directory) / "typed.tif"))
            result = self.algorithms["landxml_surface_cut_fill"].processAlgorithm(
                params, self.context, self.feedback
            )
            self.assertAlmostEqual(result["fill_volume"], 100)
            params["COMPARE_SURFACE"] = "FRL"
            with self.assertRaisesRegex(QgsProcessingException, "Available: 'EG', 'Design'"):
                self.algorithms["landxml_surface_cut_fill"].processAlgorithm(params, self.context, self.feedback)

    def test_existing_tools_accept_partial_names(self):
        params = self._params(CORRIDOR, "EPSG:32637")
        params.update(OUTPUT="memory:", ALIGNMENT="synthetic")
        result = self.algorithms["landxml_alignments_to_vector"].processAlgorithm(
            params, self.context, self.feedback
        )
        self.assertEqual(self.context.getMapLayer(result["OUTPUT"]).featureCount(), 1)

    def test_cross_section_sheets_pdf_report_and_images(self):
        with tempfile.TemporaryDirectory() as directory:
            params = {
                "INPUT": CORRIDOR,
                "GROUND_SURFACE": "eg surf",
                "OUTPUT": str(Path(directory) / "sheets.pdf"),
                "REPORT": str(Path(directory) / "sections.html"),
                "PNG_FOLDER": str(Path(directory) / "png"),
                "PER_PAGE": 2,
                "TITLE": "Synthetic sheets",
            }
            result = self.algorithms["landxml_cross_section_sheets"].processAlgorithm(
                params, self.context, self.feedback
            )
            self.assertEqual(result["SECTION_COUNT"], 5)
            self.assertEqual(result["PAGE_COUNT"], 2)
            self.assertEqual(Path(params["OUTPUT"]).read_bytes()[:5], b"%PDF-")
            report = Path(params["REPORT"]).read_text(encoding="utf-8")
            self.assertIn("0+150.00", report)
            self.assertGreaterEqual(report.count("<svg"), 5)
            self.assertEqual(len(list(Path(params["PNG_FOLDER"]).glob("*.png"))), 5)
            params.update(RANGE="40-160", INTERVAL=50, OUTPUT=str(Path(directory) / "range.pdf"), REPORT="", PNG_FOLDER="")
            result = self.algorithms["landxml_cross_section_sheets"].processAlgorithm(
                params, self.context, self.feedback
            )
            self.assertEqual(result["SECTION_COUNT"], 3)

    def test_design_report(self):
        with tempfile.TemporaryDirectory() as directory:
            output = str(Path(directory) / "report.html")
            result = self.algorithms["landxml_design_report"].processAlgorithm(
                {"INPUT": CORRIDOR, "OUTPUT": output, "PLAN_AXES": 1}, self.context, self.feedback
            )
            self.assertEqual(result["ALIGNMENT_COUNT"], 1)
            text = Path(output).read_text(encoding="utf-8")
            for heading in ("Plan", "Curvature diagram", "Gradient diagram", "Long-section", "Horizontal elements"):
                self.assertIn(heading, text)

    def test_design_review_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            params = self._params(CORRIDOR, "EPSG:32637")
            params.update(
                DESIGN_SPEED=60,
                OUTPUT="memory:",
                MAP_OUTPUT="memory:",
                REPORT=str(Path(directory) / "review.html"),
                PROFILE_TXT=str(Path(directory) / "profile.txt"),
                PROFILE_LANDXML=str(Path(directory) / "profile.xml"),
                PROFILE_CHANGES_CSV=str(Path(directory) / "changes.csv"),
                SHEETS_PDF=str(Path(directory) / "sheets.pdf"),
                SHEET_LENGTH=500,
            )
            result = self.algorithms["landxml_design_review"].processAlgorithm(params, self.context, self.feedback)
            pdf = Path(params["SHEETS_PDF"]).read_bytes()
            self.assertTrue(pdf.startswith(b"%PDF"))
            self.assertEqual(result["SHEETS_PDF"], params["SHEETS_PDF"])
            self.assertGreaterEqual(pdf.count(b"/Type /Page\n") + pdf.count(b"/Type /Page\r") + pdf.count(b"/Type /Page "), 1)
            html_report = Path(params["REPORT"]).read_text(encoding="utf-8")
            self.assertIn("class='longsection'", html_report)
            numbers = [f["finding_no"] for f in self.context.getMapLayer(result["OUTPUT"]).getFeatures()]
            self.assertEqual(numbers, list(range(1, len(numbers) + 1)))
            table = self.context.getMapLayer(result["OUTPUT"])
            self.assertEqual(table.featureCount(), result["HIGH"] + result["MEDIUM"] + result["LOW"])
            self.assertEqual(self.context.getMapLayer(result["MAP_OUTPUT"]).featureCount(), table.featureCount())
            self.assertIn("Geometric design review", Path(params["REPORT"]).read_text(encoding="utf-8"))
            self.assertEqual(Path(params["PROFILE_TXT"]).read_text(encoding="utf-8").splitlines()[0], "0.000 101.000")
            comparison = Path(params["PROFILE_LANDXML"]).read_text(encoding="utf-8")
            self.assertEqual(comparison.count("<ProfAlign"), 2)
            self.assertIn("(review)", comparison)
            changes = Path(params["PROFILE_CHANGES_CSV"]).read_text(encoding="utf-8").splitlines()
            self.assertEqual(changes[0], "pvi,station_old,station_new,elevation_old,elevation_new,curve_length_old,curve_length_new")
            self.assertEqual(len(changes) > 1, result["PROFILE_CHANGES"] > 0)
            params.pop("DESIGN_SPEED")
            with self.assertRaisesRegex(QgsProcessingException, "design speed"):
                self.algorithms["landxml_design_review"].processAlgorithm(params, self.context, self.feedback)

    def test_design_review_map_points_by_default_and_without_crs(self):
        algorithm = self.algorithms["landxml_design_review"]
        definition = algorithm.parameterDefinition("MAP_OUTPUT")
        self.assertTrue(definition.flags() & QgsProcessingParameterDefinition.Flag.FlagOptional)
        self.assertTrue(definition.createByDefault())
        warnings = []
        feedback = QgsProcessingFeedback()
        feedback.pushWarning = warnings.append
        params = {"INPUT": CORRIDOR, "DESIGN_SPEED": 60, "OUTPUT": "memory:", "MAP_OUTPUT": "memory:"}
        result = algorithm.processAlgorithm(params, self.context, feedback)
        self.assertEqual(result["MAP_OUTPUT"], "")
        self.assertTrue(any("Findings map points were not created" in text for text in warnings))

    def test_northing_first_warning(self):
        from landxml_plugin.processing_common import northing_first_warning

        self.assertIn("Swap X / Y", northing_first_warning((9886035.5, 202951.8, 9898762.7, 211672.6)))
        for bounds in (None, (202951.8, 9886035.5, 211672.6, 9898762.7), (0.0, 0.0, 100.0, 50.0),
                       (500000.0, 4100000.0, 510000.0, 4110000.0)):
            with self.subTest(bounds=bounds):
                self.assertIsNone(northing_first_warning(bounds))

    def test_us_customary_review_and_design_report(self):
        from landxml_plugin.landxml.criteria import list_standards
        from landxml_plugin.landxml.parser import load_document

        index = [item[0] for item in list_standards()].index("aashto_2018_us_customary")
        source = Path(CORRIDOR).read_text(encoding="utf-8")
        for unit in ("foot", "usSurveyFoot"):
            with self.subTest(unit=unit), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "feet.xml"
                xml = source.replace('<Metric linearUnit="meter" verticalLinearUnit="meter" areaUnit="squareMeter" volumeUnit="cubicMeter"/>',
                                     f'<Imperial linearUnit="{unit}" speedUnit="milesPerHour"/>')
                xml = xml.replace('<Profile name="Synthetic Road">',
                                  '<Feature name="SpeedStation"><Property label="station" value="0"/>'
                                  '<Property label="speed" value="60"/></Feature><Profile name="Synthetic Road">')
                path.write_text(xml, encoding="utf-8")
                params = {
                    "INPUT": str(path), "STANDARD": index, "OUTPUT": "memory:",
                    "REPORT": str(Path(directory) / "review.html"),
                    "PROFILE_LANDXML": str(Path(directory) / "profile.xml"),
                    "PROFILE_TXT": str(Path(directory) / "profile.txt"),
                }
                self.algorithms["landxml_design_review"].processAlgorithm(params, self.context, self.feedback)
                text = Path(params["REPORT"]).read_text(encoding="utf-8")
                self.assertIn("Design speed mph", text)
                self.assertNotIn("km/h", text)
                self.assertEqual(load_document(params["PROFILE_LANDXML"]).horizontal_unit, unit)
                self.assertEqual(Path(params["PROFILE_TXT"]).read_text().splitlines()[0], "0.000 101.000")
                report = str(Path(directory) / "design.html")
                self.algorithms["landxml_design_report"].processAlgorithm(
                    {"INPUT": str(path), "STANDARD": index + 1, "OUTPUT": report}, self.context, self.feedback
                )
                self.assertIn("Design speed mph", Path(report).read_text(encoding="utf-8"))
                params["INPUT"] = CORRIDOR
                with self.assertRaisesRegex(QgsProcessingException, "requires feet"):
                    self.algorithms["landxml_design_review"].processAlgorithm(params, self.context, self.feedback)

    def test_ten_percent_superelevation_in_both_review_dialogs(self):
        from landxml_plugin.landxml.criteria import list_standards

        ids = [item[0] for item in list_standards()]
        source = Path(CORRIDOR).read_text(encoding="utf-8")
        for standard, imperial in (("aashto_2018", False), ("aashto_2018_us_customary", True)):
            with self.subTest(standard=standard), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "source.xml"
                xml = source.replace('<Metric linearUnit="meter" verticalLinearUnit="meter" areaUnit="squareMeter" volumeUnit="cubicMeter"/>',
                                     '<Imperial linearUnit="usSurveyFoot" speedUnit="milesPerHour"/>') if imperial else source
                path.write_text(xml, encoding="utf-8")
                for tool, offset in (("landxml_design_review", 0), ("landxml_design_report", 1)):
                    algorithm = self.algorithms[tool]
                    self.assertEqual(algorithm.parameterDefinition("EMAX").options(), ["4%", "6%", "8%", "10%"])
                    report = str(Path(directory) / (tool + ".html"))
                    algorithm.processAlgorithm({
                        "INPUT": str(path), "STANDARD": ids.index(standard) + offset,
                        "EMAX": 3, "DESIGN_SPEED": 60, "OUTPUT": report if offset else "memory:", "REPORT": report,
                    }, self.context, self.feedback)
                    self.assertIn("e max 10%", Path(report).read_text(encoding="utf-8"))

    def test_design_report_with_review(self):
        with tempfile.TemporaryDirectory() as directory:
            output = str(Path(directory) / "report.html")
            self.algorithms["landxml_design_report"].processAlgorithm(
                {"INPUT": CORRIDOR, "OUTPUT": output, "STANDARD": 1, "DESIGN_SPEED": 60}, self.context, self.feedback
            )
            text = Path(output).read_text(encoding="utf-8")
            self.assertIn("Geometric design review", text)
            self.assertIn("Phasing diagram", text)
            self.assertNotIn("class='longsection'", text)


if __name__ == "__main__":
    unittest.main()


class SyntheticDemOffsetTests(unittest.TestCase):
    def test_dem_offset_from_the_surveyed_ground_profile(self):
        from landxml_plugin.scene_algorithm import Scene3DAlgorithm

        text = ('<?xml version="1.0"?><LandXML xmlns="http://www.landxml.org/schema/LandXML-1.2" version="1.2">'
                '<Alignments><Alignment name="A" staStart="0" length="100"><CoordGeom><Line length="100">'
                '<Start>0 0</Start><End>0 100</End></Line></CoordGeom><Profile><ProfAlign name="FRL">'
                '<PVI>0 105</PVI><PVI>100 105</PVI></ProfAlign><ProfSurf name="EG" state="existing">'
                '<PntList2D>0 100 100 110</PntList2D></ProfSurf></Profile></Alignment></Alignments></LandXML>')
        messages = []

        class Feedback:
            pushInfo = pushWarning = messages.append

        ground = (np.array([[-10, -10, 86], [110, -10, 98], [110, 10, 98], [-10, 10, 86]], float),
                  np.array([[0, 1, 2], [0, 2, 3]]))                            # 13 below the surveyed ground
        xs = np.arange(0, 101, 10.0)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "a.xml"
            path.write_text(text, encoding="utf-8")
            shift = Scene3DAlgorithm._dem_offset(str(path), "A", np.column_stack([xs, 0 * xs, 105 + 0 * xs]), xs, ground,
                                                 Feedback())
        self.assertAlmostEqual(shift, 13.0, places=6)
        self.assertIn("datum", messages[0])


class RefineNearTests(unittest.TestCase):
    def test_ground_is_split_only_near_the_footprint_and_keeps_its_shape(self):
        from landxml_plugin.scene_algorithm import refine_near

        xyz = np.array([[0, 0, 0], [100, 0, 10], [100, 100, 20], [0, 100, 10]], float)
        faces = np.array([[0, 1, 2], [0, 2, 3]])
        footprint = (np.array([[40, -1, 0], [60, -1, 0], [60, 101, 0], [40, 101, 0]], float), np.array([[0, 1, 2], [0, 2, 3]]))
        rxyz, rfaces = refine_near(xyz, faces, footprint, 10.0)
        self.assertGreater(len(rfaces), 50)
        plane = 0.1 * rxyz[:, 0] + 0.1 * rxyz[:, 1]
        self.assertTrue(np.allclose(rxyz[:, 2], plane))
        tri = rxyz[rfaces]
        longest = np.max(np.linalg.norm(tri - np.roll(tri, 1, axis=1), axis=2), axis=1)
        centroid_x = tri[:, :, 0].mean(axis=1)
        self.assertTrue((longest[(centroid_x > 45) & (centroid_x < 55)] <= 10.0 + 1e-9).all())


class RasterCoverageMessageTests(unittest.TestCase):
    def test_a_raster_that_misses_the_area_names_the_extents_and_the_swap(self):
        from qgis.core import QgsCoordinateReferenceSystem, QgsRasterLayer
        from landxml_plugin.scene_algorithm import Area, _coverage_message

        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "dem.tif")
            ds = gdal.GetDriverByName("GTiff").Create(path, 10, 10, 1, gdal.GDT_Float32)
            ds.SetGeoTransform((200_000, 100, 0, 9_900_000, 0, -100))            # easting, northing
            from osgeo import osr
            srs = osr.SpatialReference(); srs.ImportFromEPSG(21037); ds.SetProjection(srs.ExportToWkt())
            ds = None
            layer = QgsRasterLayer(path, "dem")
            crs = QgsCoordinateReferenceSystem("EPSG:21037")
            swapped = _coverage_message(layer, crs, Area((9_899_200, 200_200, 9_899_500, 200_500)))   # northing first
            self.assertIn("Swap X / Y", swapped)
            elsewhere = _coverage_message(layer, crs, Area((500_000, 100_000, 500_100, 100_100)))
            self.assertNotIn("Swap X / Y", elsewhere)
            self.assertIn("raster covers X 200,000–201,000", elsewhere)
            del layer


class CoordinateOrderAdviceTests(unittest.TestCase):
    def test_area_of_use_advice_points_to_the_other_axis_order_without_choosing(self):
        from qgis.core import QgsCoordinateReferenceSystem
        from landxml_plugin.processing_common import area_of_use_hint, remembered_method

        crs = QgsCoordinateReferenceSystem("EPSG:21037")
        northing_first = (9_886_035.0, 202_951.0, 9_898_762.0, 211_672.0)
        self.assertIn("Swap X / Y", area_of_use_hint(northing_first, crs, "stored"))
        self.assertIsNone(area_of_use_hint(northing_first, crs, "swap"))
        easting_first = (202_951.0, 9_886_035.0, 211_672.0, 9_898_762.0)
        self.assertIsNone(area_of_use_hint(easting_first, crs, "stored"))
        self.assertIn("Use stored coordinates", area_of_use_hint(easting_first, crs, "swap"))
        self.assertEqual(remembered_method(), 0)          # nothing remembered outside the desktop
