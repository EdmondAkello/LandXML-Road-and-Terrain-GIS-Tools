"""Road paint from a finished design: coded feature lines, the formation of a surface, offset remapping and the
default surfaces of a finished-design scene (no QGIS needed)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if "landxml_plugin" not in sys.modules:
    spec = importlib.util.spec_from_file_location("landxml_plugin", ROOT / "__init__.py",
                                                  submodule_search_locations=[str(ROOT)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

from landxml_plugin.landxml import road_paint as rp  # noqa: E402


def straight(xy):
    """Station and offset against a road due north along x = 0 (right = +x)."""
    xy = np.asarray(xy, float)
    return xy[:, 1].copy(), xy[:, 0].copy()


class ClassifyTests(unittest.TestCase):
    def test_codes(self):
        self.assertEqual(rp.classify("ETW", None, "ETW L Lane 1"), "edge")
        self.assertEqual(rp.classify(None, None, "EPS R Shoulder 1"), "shoulder")
        self.assertEqual(rp.classify(None, None, "LANE R Lane 2"), "lane")
        self.assertEqual(rp.classify(None, "EOP", "Corridor (1) EOP"), "edge")
        self.assertEqual(rp.classify(None, None, "Edge of shoulder right"), "shoulder")
        self.assertIsNone(rp.classify(None, None, "DAYLIGHT R Daylight 1"))
        self.assertIsNone(rp.classify(None, None, "Fence"))


class EdgeTests(unittest.TestCase):
    def test_feature_lines_give_widths_station_by_station(self):
        stations = np.linspace(0, 200, 41)
        widen = np.where(stations > 100, 3.65 + (stations - 100) * 0.02, 3.65)   # a widening on the right
        lines = [("edge", np.column_stack([widen, stations])), ("edge", np.column_stack([-3.65 * np.ones(41), stations])),
                 ("shoulder", np.column_stack([widen + 2.5, stations])),
                 ("shoulder", np.column_stack([-6.15 * np.ones(41), stations])),
                 ("lane", np.column_stack([np.zeros(41), stations])), (None, np.column_stack([stations * 0 + 30, stations]))]
        edges = rp.edges_from_lines(lines, straight)
        self.assertTrue(edges)
        self.assertAlmostEqual(float(edges.at("R", "edge", [150.0])[0]), 4.65, places=6)
        self.assertAlmostEqual(float(edges.at("L", "shoulder", [50.0])[0]), 6.15, places=6)
        self.assertTrue(np.isnan(edges.at("R", "edge", [250.0])[0]))                # beyond the design: none
        offsets, carriageway, shoulder, lanes, note = rp.paint([150.0, 150.0, 150.0, 50.0], [4.65, 7.15, 10.15, -3.65], edges)
        half = carriageway / 2
        self.assertAlmostEqual(offsets[0], half)                                   # the widened edge on the painted edge
        self.assertAlmostEqual(offsets[1], half + shoulder)                        # its shoulder on the painted shoulder
        self.assertAlmostEqual(offsets[2], half + shoulder + 3.0)                  # beyond: unchanged distances
        self.assertAlmostEqual(offsets[3], -half)
        self.assertEqual(lanes, 2)
        self.assertIn("feature lines", note)

    def test_surface_formation(self):
        # a 10 m wide formation (2.5 % crossfall) with 1:2 batters, on a road due north
        def sample(xy):
            x = np.asarray(xy, float)[:, 0]
            a = np.abs(x)
            return np.where(a <= 5.0, 100 - 0.025 * a, 100 - 0.125 - (a - 5.0) * 0.5)
        edges = rp.edges_from_surface(sample, [[0, 0], [0, 100]], [0, 100], step=10.0)
        self.assertEqual(edges.source, "surface")
        self.assertAlmostEqual(edges.typical("edge"), 5.0, delta=0.3)
        offsets, carriageway, shoulder, _lanes, _note = rp.paint([50.0, 50.0], [5.0, -2.0], edges, default_shoulder=1.5)
        self.assertAlmostEqual(shoulder, 1.5)
        self.assertAlmostEqual(carriageway, 2 * (edges.typical("edge")), delta=1e-9)   # paint() moved the edge in
        self.assertAlmostEqual(offsets[0], carriageway / 2 + shoulder, delta=0.3)


class DefaultSurfaceTests(unittest.TestCase):
    def test_finished_design(self):
        chosen, note = rp.default_surfaces(["EG", "Corridor Top", "Corridor Datum"])
        self.assertEqual(chosen, [("EG", "", ""), ("Corridor Top", "road", "EG")])
        self.assertIn("Corridor Datum", note)
        chosen, note = rp.default_surfaces(["Existing Ground", "TOP"])
        self.assertEqual(chosen[1], ("TOP", "road", "Existing Ground"))

    def test_without_both_everything_is_plain(self):
        chosen, note = rp.default_surfaces(["Survey 2024", "Site"])
        self.assertEqual(chosen, [("Survey 2024", "", ""), ("Site", "", "")])
        self.assertEqual(note, "")


class StyleTests(unittest.TestCase):
    def test_road_styles(self):
        from landxml_plugin.landxml import surface_style as ss

        self.assertTrue(ss.parse_style("road")["design"])
        style = ss.parse_style("road: design, 2.5")
        self.assertTrue(style["design"])
        self.assertEqual(style["shoulder"], 2.5)
        style = ss.parse_style("road: 7.3, 2, 2")
        self.assertFalse(style["design"])
        self.assertEqual((style["carriageway"], style["shoulder"], style["lanes"]), (7.3, 2.0, 2))


if __name__ == "__main__":
    unittest.main()
