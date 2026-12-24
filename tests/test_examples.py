"""The sample files in ``examples/``: they match their generator, and the tools give the results the README states."""

import importlib.util
from pathlib import Path
import os
import re
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ROAD = ROOT / "examples" / "demo_road.xml"
TERRAIN = ROOT / "examples" / "demo_terrain.xml"
HAS_QGIS = importlib.util.find_spec("qgis") is not None
NUMBER = re.compile(r"-?\d+\.\d+|-?\d+")


class ExampleFileTests(unittest.TestCase):
    def test_files_are_what_the_generator_writes(self):
        spec = importlib.util.spec_from_file_location("make_demo", ROOT / "tools" / "guide" / "make_demo_landxml.py")
        make_demo = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(make_demo)
        with tempfile.TemporaryDirectory() as directory:
            road, terrain = os.path.join(directory, "road.xml"), os.path.join(directory, "terrain.xml")
            make_demo.main(road, terrain)
            for made, kept in ((road, ROAD), (terrain, TERRAIN)):
                made, kept = Path(made).read_text(encoding="utf-8"), kept.read_text(encoding="utf-8")
                self.assertEqual(NUMBER.sub("#", made), NUMBER.sub("#", kept))          # the same structure and names
                pairs = zip(NUMBER.findall(made), NUMBER.findall(kept))
                # the last printed digit may differ between machines
                self.assertLess(max(abs(float(a) - float(b)) for a, b in pairs), 0.0011)

    def test_one_file_holds_the_road_and_the_other_the_ground(self):
        road, terrain = ROAD.read_text(encoding="utf-8"), TERRAIN.read_text(encoding="utf-8")
        self.assertIn('<Alignment name="Demo Road"', road)
        self.assertNotIn("<Surface ", road)
        self.assertIn('<Surface name="EG"', terrain)
        self.assertNotIn("<Alignment", terrain)
        self.assertLess(ROAD.stat().st_size + TERRAIN.stat().st_size, 1_000_000)


@unittest.skipUnless(HAS_QGIS, "needs QGIS")
class ExampleResultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from . import test_qgis_processing as runtime

        cls.runtime = runtime
        runtime.QgisProcessingTests.setUpClass()
        cls.algorithms = runtime.QgisProcessingTests.algorithms

    def run_tool(self, name, **parameters):
        runtime = self.runtime
        crs = runtime.QgsCoordinateReferenceSystem("EPSG:32737")
        return self.algorithms[name].processAlgorithm(dict({"METHOD": 1, "OUTPUT_CRS": crs}, **parameters),
                                                      runtime.QgsProcessingContext(), runtime.QgsProcessingFeedback())

    def test_results_in_the_readme(self):
        with tempfile.TemporaryDirectory() as directory:
            surface = self.run_tool("landxml_tin_to_geotiff", INPUT=str(TERRAIN), RESOLUTION=5,
                                    OUTPUT=os.path.join(directory, "ground.tif"))
            self.assertEqual((surface["POINT_COUNT"], surface["FACE_COUNT"]), (2430, 4664))
            self.assertAlmostEqual(surface["ELEVATION_MIN"], 1452.57, delta=0.01)
            self.assertAlmostEqual(surface["ELEVATION_MAX"], 1537.12, delta=0.01)
            prepared = self.run_tool("prepare_landxml", INPUT=str(ROAD), EXISTING_FILE=str(TERRAIN), EXISTING_SURFACE="EG",
                                     VERTICAL_UNIT=1, CONFIRM_MATCHING=True, OUTPUT=os.path.join(directory, "prepared.xml"))
            self.assertEqual((prepared["PRESERVED_PROFILES"], prepared["PRESERVED_SECTIONS"], prepared["COVERAGE_GAPS"]),
                             (2, 912, 0))
            scene = self.run_tool("landxml_3d_scene", INPUT=prepared["OUTPUT"], SURFACES="Prepared Existing Ground", CORRIDOR="Demo Road",
                                  OUTPUT_FOLDER=directory)
            self.assertGreater(os.path.getsize(scene["VIEWER"]), 100_000)
            volumes = self.run_tool("landxml_corridor_quantities", INPUT=str(ROAD), VERTICAL_UNIT=1, OUTPUT="memory:")
            self.assertAlmostEqual(volumes["CUT_VOLUME"], 116042, delta=100)
            self.assertAlmostEqual(volumes["FILL_VOLUME"], 164911, delta=100)


if __name__ == "__main__":
    unittest.main()
