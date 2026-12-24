"""Combine LandXML: the plan's scenarios on synthetic files with known answers (no QGIS)."""

# ruff: noqa: E402 - bootstrap the plugin package from its checkout directory

from __future__ import annotations

import importlib.util
import itertools
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if "landxml_plugin" not in sys.modules:
    spec = importlib.util.spec_from_file_location(
        "landxml_plugin", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

from landxml_plugin.landxml import combine as C
from landxml_plugin.landxml.combine_compare import DIFFERENT, SAME, WITHIN, Tolerance, compare_elements
from landxml_plugin.landxml.common import descendants, local_name
from landxml_plugin.landxml.parser import load_document
from landxml_plugin.landxml.xml_io import tin_digest
from landxml_plugin.core import read_tin
from landxml_plugin import safe_xml

N0, E0 = 9_850_000.0, 250_000.0            # invented, northing first


def surface(name, north=N0, east=E0, size=(200, 200), level=1500.0, step=50, shuffle=False, extra="", shift=0.0):
    rows, cols = int(size[0] / step) + 1, int(size[1] / step) + 1
    points = [(north + i * step, east + j * step, level + 0.01 * i * step + 0.02 * j * step + shift) for i in range(rows) for j in range(cols)]
    faces = []
    for i in range(rows - 1):
        for j in range(cols - 1):
            a = i * cols + j + 1
            faces += [(a, a + 1, a + cols + 1), (a, a + cols + 1, a + cols)]
    ids = list(range(1, len(points) + 1))
    if shuffle:                             # the same triangles written in another order with other numbers
        ids = [10_000_000 - i for i in ids]
        faces = [(b, c, a) for a, b, c in reversed(faces)]
    order = reversed(range(len(points))) if shuffle else range(len(points))
    pnts = "".join(f'<P id="{ids[i]}">{points[i][0]:.3f} {points[i][1]:.3f} {points[i][2]:.3f}</P>' for i in order)
    text = "".join("<F>" + " ".join(str(ids[k - 1]) for k in face) + "</F>" for face in faces)
    return f'<Surface name="{name}">{extra}<Definition surfType="TIN"><Pnts>{pnts}</Pnts><Faces>{text}</Faces></Definition></Surface>'


def alignment(name, north=N0, east=E0, length=200.0, start=0.0, inside="", profile="", equation=""):
    """A straight running east."""
    return (f'<Alignment name="{name}" staStart="{start:.3f}" length="{length:.3f}"><CoordGeom><Line length="{length:.3f}" dir="0.0">'
            f'<Start>{north:.3f} {east:.3f}</Start><End>{north:.3f} {east + length:.3f}</End></Line></CoordGeom>{equation}'
            + (f'<Profile name="{name}">{profile}</Profile>' if profile else "") + inside + "</Alignment>")


def design(name, start=0.0, end=200.0, z=1501.0):
    return f'<ProfAlign name="{name}"><PVI>{start:.3f} {z:.3f}</PVI><PVI>{end:.3f} {z + 2:.3f}</PVI></ProfAlign>'


def sections(*stations, surface_name="EG", z=0.0):
    return "<CrossSects>" + "".join(f'<CrossSect sta="{s:.3f}"><CrossSectSurf name="{surface_name}"><PntList2D>-10 {z:.3f} 10 {z:.3f}</PntList2D>'
                                    "</CrossSectSurf></CrossSect>" for s in stations) + "</CrossSects>"


def pipes(network, first="MH-1", second="MH-2", pipe="P-1", north=N0, east=E0):
    return (f'<PipeNetwork name="{network}" pipeNetType="storm"><Structs>'
            f'<Struct name="{first}"><Center>{north:.3f} {east:.3f}</Center><Invert elev="1498.000" flowDir="out" refPipe="{pipe}"/></Struct>'
            f'<Struct name="{second}"><Center>{north:.3f} {east + 60:.3f}</Center><Invert elev="1497.500" flowDir="in" refPipe="{pipe}"/></Struct></Structs>'
            f'<Pipes><Pipe name="{pipe}" refStart="{first}" refEnd="{second}" slope="0.8333"><CircPipe diameter="600.000"/></Pipe></Pipes></PipeNetwork>')


def points(group="", **places):
    name = f' name="{group}"' if group else ""
    return f"<CgPoints{name}>" + "".join(f'<CgPoint name="{k[1:]}">{n:.3f} {e:.3f} {z:.3f}</CgPoint>' for k, (n, e, z) in places.items()) + "</CgPoints>"


FULL = 'linearUnit="{h}" verticalLinearUnit="{v}" areaUnit="squareMeter" diameterUnit="millimeter" angularUnit="decimal degrees"'


def document(surfaces="", alignments="", other="", h="meter", v="meter", epsg="32737", datum="MSL", version="1.2", system=None, units=None, app="Autodesk Civil 3D"):
    kind = "Metric" if (h or "").startswith("met") else "Imperial"
    declared = units if units is not None else f"<Units><{kind} {FULL.format(h=h, v=v)}/></Units>"
    cs = system if system is not None else f'<CoordinateSystem epsgCode="{epsg}" horizontalDatum="WGS84" verticalDatum="{datum}"/>'
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<LandXML xmlns="http://www.landxml.org/schema/LandXML-{version}" version="{version}">{declared}{cs}'
            f'<Application name="{app}"/>' + (f"<Surfaces>{surfaces}</Surfaces>" if surfaces else "")
            + (f"<Alignments>{alignments}</Alignments>" if alignments else "") + other + "</LandXML>")


class Case(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.output = str(self.folder / "out" / "combined.xml")
        (self.folder / "out").mkdir()

    def write(self, name, text):
        path = self.folder / f"{name}.xml"
        path.write_text(text, encoding="utf-8")
        return str(path)

    def combine(self, *paths, decide=None, **options):
        options.setdefault("confirmed", True)
        if decide is not None:                 # answer every conflict the first run lists
            asked = C.combine(paths, self.output, **options)
            self.assertFalse(asked.combined)
            self.assertFalse(Path(self.output).exists())
            for _ in range(5):
                file = str(self.folder / "out" / "decisions.json")
                C.write_decisions(file, asked)
                data = json.loads(Path(file).read_text(encoding="utf-8"))
                for conflict in data["conflicts"]:
                    conflict["decision"] = conflict["decision"] or decide(conflict)
                Path(file).write_text(json.dumps(data), encoding="utf-8")
                asked = C.combine(paths, self.output, decisions=file, **options)
                if asked.combined:
                    break
            result = asked
        else:
            result = C.combine(paths, self.output, **options)
        return result

    def tree(self):
        return load_document(self.output).root

    def names(self, kind):
        return [n.get("name") for n in descendants(self.tree(), kind)]

    def actions(self, result, kind=None):
        return [(o["file"], o["name"], o["action"], o["new_name"]) for o in result.objects if kind in (None, o["kind"])]

    def assertNothingLost(self, result):
        """Objects read = lines in the report, file by file, counted here from the raw files."""
        counted = ("Surface", "Alignment", "PlanFeature", "PipeNetwork", "Pipe", "Struct", "CgPoint", "ProfAlign", "CrossSects", "Roadway")
        for source in result.sources:
            if source.same_as:
                continue
            root = safe_xml.parse(source.path).getroot()
            for kind in counted:
                there = sum(1 for n in root.iter() if local_name(n.tag) == kind)
                told = sum(1 for o in result.objects if o["file"] == source.label and o["kind"] == C.KIND_LABELS.get(kind, kind))
                self.assertEqual(there, told, f"{source.label}: {kind}")

    def assertNumbersKept(self, *paths):
        """Every coordinate text of the output is one of the inputs', character for character."""
        def texts(path):
            return {(local_name(n.tag), n.text) for n in safe_xml.parse(path).getroot().iter()
                    if local_name(n.tag) in ("P", "Start", "End", "Center", "PVI", "CgPoint", "PntList2D")}
        self.assertLessEqual(texts(self.output), set().union(*(texts(p) for p in paths)))


class FrameTests(Case):
    def stopped(self, a, b, words, **options):
        result = self.combine(self.write("A", a), self.write("B", b), **options)
        text = " ".join(result.frame.having(C.STOP) + result.frame.having(C.ASK))
        self.assertFalse(result.combined)
        self.assertFalse(Path(self.output).exists())
        for word in words:
            self.assertIn(word, text)
        return result

    def test_arc_1960_against_wgs_84_is_stopped_and_explained(self):
        self.stopped(document(surface("Old", N0 - 299, E0 + 97), epsg="21037"), document(surface("New")), ["Coordinate system", "Arc 1960", "300 m"])

    def test_units(self):
        self.stopped(document(surface("A")), document(surface("B"), h="foot", v="foot"), ["Horizontal unit", "disagree"])
        self.stopped(document(surface("A"), h="foot", v="foot"), document(surface("B"), h="USSurveyFoot", v="USSurveyFoot"), ["different units"])
        silent = document(surface("B"), units='<Units><Metric linearUnit="meter" areaUnit="squareMeter" diameterUnit="millimeter" angularUnit="decimal degrees"/></Units>')
        self.stopped(document(surface("A")), silent, ["Vertical unit: not declared in B"])
        self.stopped(document(surface("A")), silent, ["disagree", "stated by user"], vertical="foot")
        result = self.combine(self.write("A", document(surface("A"))), self.write("B", silent), vertical="meter")
        self.assertTrue(result.combined)
        self.assertTrue(any("stated by user for B" in message for _c, _s, message in result.frame.checks))

    def test_units_that_change_meaning(self):
        other = document(surface("B")).replace('diameterUnit="millimeter"', 'diameterUnit="meter"')
        self.stopped(document(surface("A")), other, ["diameterUnit", "A: millimeter; B: meter"])

    def test_what_landxml_cannot_say_needs_the_confirmation(self):
        a, b = document(surface("A")), document(surface("B"), system="")
        self.stopped(a, b, ["Coordinate system: not declared in B", "Vertical datum", "Axis order"], confirmed=False)
        self.assertTrue(self.combine(self.write("A", a), self.write("B", b)).combined)

    def test_datums_versions_and_marked_grids(self):
        self.stopped(document(surface("A")), document(surface("B"), datum="Ellipsoid"), ["Vertical datum"])
        self.stopped(document(surface("A")), document(surface("B"), epsg="32736"), ["different UTM zones"])
        self.stopped(document(surface("A")), document(surface("B"), system='<CoordinateSystem name="Site local grid"/>'), ["marked local"])
        older, newer = document(surface("A"), version="1.1"), document(surface("B"))
        self.stopped(older, newer, ["LandXML version", "choose B as the base file"])
        result = self.combine(self.write("B", newer), self.write("A", older))
        self.assertTrue(result.combined)
        self.assertEqual({n.tag.split("}")[0] for n in safe_xml.parse(self.output).getroot().iter() if isinstance(n.tag, str)},
                         {"{http://www.landxml.org/schema/LandXML-1.2"})

    def test_exchanged_axes_are_stopped_even_when_confirmed(self):
        swapped = re.sub(r"(<P id=\"\d+\">)(\S+) (\S+)", r"\1\3 \2", document(surface("B")))
        self.stopped(document(surface("A")), swapped, ["Axis order", "exchanged"])

    def test_far_apart_files_need_a_yes_and_get_a_hint(self):
        cases = {"metres against feet": surface("B", N0 * 3.28084, E0 * 3.28084), "local or ground grid": surface("B", 5000, 2000),
                 "neighbouring UTM zones": surface("B", N0, E0 + 600_000)}
        for words, there in cases.items():
            self.stopped(document(surface("A")), document(there), ["Extents", words])
        result = self.combine(self.write("A", document(surface("A"))), self.write("B", document(surface("B", N0 + 5000))), extents_confirmed=True)
        self.assertTrue(result.combined)
        self.assertIn("4,800 m", " ".join(result.frame.having("warning")))

    def test_a_chain_of_files_is_together_and_two_clusters_are_not(self):
        def at(name, north):
            return self.write(name, document(surface(name, north)))

        chain = self.combine(at("A", N0), at("C", N0 + 500), at("B", N0 + 250))
        self.assertEqual(chain.frame.having(C.ASK), [])
        split = self.combine(at("A", N0), at("B", N0 + 250), at("C", N0 + 9000), at("D", N0 + 9250))
        self.assertIn("C, D: 8,550 m from the nearest other file (B)", " ".join(split.frame.having(C.ASK)))

    def test_corrupt_empty_and_wrong_files(self):
        good = self.write("good", document(surface("A")))
        for name, text in (("cut", document(surface("B"))[:-200]), ("empty", ""), ("other", "<html><body/></html>")):
            with self.assertRaisesRegex(C.CombineError, f"{name}.xml"):
                self.combine(good, self.write(name, text))
        with self.assertRaisesRegex(C.CombineError, "holds no surfaces"):
            self.combine(good, self.write("bare", document()))
        with self.assertRaisesRegex(C.CombineError, "different from every input"):
            C.combine([good, self.write("b", document(surface("B")))], good, confirmed=True)
        self.assertFalse(Path(self.output).exists())
        self.assertEqual([p for p in (self.folder / "out").iterdir()], [])


class SameModelTests(Case):
    def test_alignment_and_terrain_from_one_model(self):
        a = self.write("road", document(alignments=alignment("CL1", profile=design("FRL"))))
        b = self.write("ground", document(surface("EG", N0 - 100)))
        result = self.combine(a, b)
        self.assertTrue(result.combined)
        self.assertEqual((self.names("Surface"), self.names("Alignment"), self.names("ProfAlign")), (["EG"], ["CL1"], ["FRL"]))
        self.assertNothingLost(result)
        self.assertNumbersKept(a, b)
        text = Path(self.output).read_text(encoding="utf-8")
        self.assertIn(result.sources[1].checksum, text)             # the sources are named in the file
        original = re.search(r"<Pnts>.*?</Faces>", Path(b).read_text(encoding="utf-8")).group(0)
        self.assertIn(original, text)                               # triangles byte for byte

    def test_the_same_file_twice_is_used_once(self):
        a = self.write("one", document(surface("EG")))
        b = self.write("copy", document(surface("EG")))
        c = self.write("road", document(alignments=alignment("CL1")))
        result = self.combine(a, b, c)
        self.assertEqual(self.names("Surface"), ["EG"])
        self.assertTrue(any("byte for byte" in text for _t, text in result.notes))

    def test_identical_ground_is_kept_once_whatever_the_point_order(self):
        a = self.write("main", document(surface("EG"), alignment("CL1")))
        b = self.write("ramp", document(surface("EG", shuffle=True), alignment("Ramp A", N0 + 60)))
        result = self.combine(a, b)
        self.assertEqual((self.names("Surface"), self.names("Alignment")), (["EG"], ["CL1", "Ramp A"]))
        self.assertIn(("ramp", "EG", C.SKIPPED, ""), self.actions(result, "Surface"))
        self.assertNothingLost(result)

    def test_rounding_is_asked_with_a_suggestion(self):
        a = self.write("A", document(surface("EG")))
        b = self.write("B", document(surface("EG", shift=0.001)))
        asked = self.combine(a, b)
        conflict, = asked.conflicts
        self.assertIn("within 1 mm", conflict["finding"])
        self.assertEqual(conflict["suggested"], "keep: A")
        self.assertEqual(self.combine(a, self.write("C", document(surface("EG", shift=0.002)))).conflicts[0]["suggested"], "")

    def test_renamed_copy_keeps_both_with_a_note(self):
        result = self.combine(self.write("A", document(surface("EG"))), self.write("B", document(surface("Survey"))))
        self.assertEqual(self.names("Surface"), ["EG", "Survey"])
        self.assertTrue(any(topic == "Renamed copy" for topic, _t in result.notes))


class ConflictTests(Case):
    def lots(self):
        a = self.write("Lot 1", document(surface("EG"), alignment("CL1", profile=design("FRL")),
                                         '<Roadways><Roadway name="R1" alignmentRefs="CL1" surfaceRefs="EG"/></Roadways>'))
        b = self.write("Lot 2", document(surface("EG", east=E0 + 200, level=1504), alignment("CL1", east=E0 + 200, start=200, profile=design("FRL", 200, 400, 1503)),
                                         '<Roadways><Roadway name="R1" alignmentRefs="CL1" surfaceRefs="EG"/></Roadways>'))
        return a, b

    def test_lots_with_repeated_names_are_tagged_and_their_references_follow(self):
        a, b = self.lots()
        result = self.combine(a, b, decide=lambda c: C.KEEP_BOTH)
        self.assertTrue(result.combined)
        # a list attribute separates names by spaces, so names used in one get no spaces
        self.assertEqual(self.names("Surface"), ["EG", "EG_[Lot_2]"])
        self.assertEqual(self.names("Alignment"), ["CL1", "CL1_[Lot_2]"])
        second = [n for n in descendants(self.tree(), "Roadway")][1]
        self.assertEqual((second.get("alignmentRefs"), second.get("surfaceRefs")), ("CL1_[Lot_2]", "EG_[Lot_2]"))
        joint, = [text for topic, text in result.notes if topic == "Joint"]
        self.assertIn("gap of 0.000 m and a bearing difference of 0.0000°", joint)
        self.assertIn("stations 200.000 and 200.000 (difference 0.000)", joint)
        self.assertNothingLost(result)
        self.assertNumbersKept(a, b)

    def test_plain_names_get_a_readable_tag(self):
        a = self.write("Lot 1", document(alignments=alignment("CL1")))
        b = self.write("Lot 2", document(alignments=alignment("CL1", N0 + 10)))
        self.combine(a, b, decide=lambda c: C.KEEP_BOTH)
        self.assertEqual(self.names("Alignment"), ["CL1", "CL1 [Lot 2]"])

    def test_revisions_stop_until_one_is_chosen(self):
        old = self.write("Rev A", document(surface("FG"), alignment("CL1", profile=design("FRL"))))
        new = self.write("Rev B", document(surface("FG", level=1500.4), alignment("CL1", profile=design("FRL", z=1501.4))))
        asked = self.combine(old, new)
        self.assertFalse(asked.combined)
        self.assertEqual({c["name"] for c in asked.pending}, {"FG", "CL1 / FRL"})
        result = self.combine(old, new, decide=lambda c: "keep: Rev B")
        self.assertEqual((self.names("Surface"), self.names("ProfAlign")), (["FG"], ["FRL"]))
        self.assertAlmostEqual(read_tin(self.output, "FG")[0][:, 2].min(), 1500.4)
        self.assertIn("1501.400", next(descendants(self.tree(), "PVI")).text)
        self.assertIn(("Rev A", "FG", C.REPLACED, ""), self.actions(result, "Surface"))
        self.assertNothingLost(result)

    def test_choosing_one_alignment_takes_its_parts_along(self):
        a = self.write("A", document(alignments=alignment("CL1", profile=design("FRL"), inside=sections(0, 100))))
        b = self.write("B", document(alignments=alignment("CL1", N0 + 5, profile=design("Option"))))
        result = self.combine(a, b, decide=lambda c: "keep: B")
        self.assertEqual(self.names("ProfAlign"), ["Option"])
        self.assertEqual(self.names("CrossSects"), [])
        self.assertEqual({o["action"] for o in result.objects if o["file"] == "A"}, {C.REPLACED})
        self.assertNothingLost(result)

    def test_a_constant_shift_is_named(self):
        asked = self.combine(self.write("A", document(surface("EG"))), self.write("B", document(surface("EG", N0 - 299, E0 + 97))),
                             extents_confirmed=True)
        self.assertIn("Every point is moved by (-299.000, +97.000) m", asked.conflicts[0]["finding"])
        self.assertIn("Arc 1960", asked.conflicts[0]["finding"])

    def test_answers_are_asked_again_when_a_file_changes(self):
        a, b = self.lots()
        file = str(self.folder / "out" / "d.json")
        asked = self.combine(a, b)
        for conflict in asked.conflicts:
            conflict["decision"] = C.KEEP_BOTH
        C.write_decisions(file, asked)
        self.assertTrue(self.combine(a, b, decisions=file).combined)
        Path(self.output).unlink()
        Path(b).write_text(Path(b).read_text(encoding="utf-8").replace("1504.0", "1505.0"), encoding="utf-8")
        again = self.combine(a, b, decisions=file)
        self.assertFalse(again.combined)
        self.assertTrue(again.pending and any("changed since" in text for _t, text in again.notes))
        Path(file).write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(C.CombineError, "not a decisions file"):
            self.combine(a, b, decisions=file)

    def test_a_third_copy_joins_the_version_it_repeats(self):
        roadway = '<Roadways><Roadway name="R {}" alignmentRefs="CL1"/></Roadways>'
        a = self.write("A", document(alignments=alignment("CL1")))
        b = self.write("B", document(alignments=alignment("CL1", N0 + 20)))
        c = self.write("C", document(alignments=alignment("CL1", N0 + 20, inside=sections(0, 50)), other=roadway.format("c")))
        result = self.combine(a, b, c, decide=lambda x: C.KEEP_BOTH)
        self.assertEqual(self.names("Alignment"), ["CL1", "CL1 [B]"])
        second = list(descendants(self.tree(), "Alignment"))[1]
        self.assertEqual(len(list(descendants(second, "CrossSect"))), 2)
        self.assertEqual(next(descendants(self.tree(), "Roadway")).get("alignmentRefs"), "CL1 [B]")
        self.assertNothingLost(result)

    def test_files_of_the_same_name_in_two_folders(self):
        (self.folder / "b").mkdir()
        a, b = self.write("road", document(surface("EG"))), self.write("b/road", document(surface("EG", level=1501)))
        result = self.combine(a, b, decide=lambda c: C.KEEP_BOTH)
        labels = [s.label for s in result.sources]
        self.assertEqual(len(set(labels)), 2)
        self.assertEqual(self.names("Surface"), ["EG", f"EG [{labels[1]}]"])

    def test_a_misspelt_decision_is_refused(self):
        a, b = self.lots()
        file = str(self.folder / "out" / "d.json")
        asked = self.combine(a, b)
        asked.conflicts[0]["decision"] = "both"
        C.write_decisions(file, asked)
        with self.assertRaisesRegex(C.CombineError, "is not one of"):
            self.combine(a, b, decisions=file)

    def test_names_repeated_inside_one_file(self):
        with self.assertRaisesRegex(C.CombineError, "B holds two surfaces named 'EG'"):
            self.combine(self.write("A", document(surface("X"))), self.write("B", document(surface("EG") + surface("EG", level=1))))


class AlignmentPartTests(Case):
    def test_profiles_and_sections_join_the_same_alignment(self):
        a = self.write("plan", document(alignments=alignment("CL1", profile=design("FRL"))))
        b = self.write("sections", document(alignments=alignment("CL1", inside=sections(0, 100, 200), profile='<ProfSurf name="EG"><PntList2D>0 1500 200 1501</PntList2D></ProfSurf>')))
        result = self.combine(a, b)
        self.assertTrue(result.combined)
        tree = self.tree()
        self.assertEqual([local_name(n.tag) for n in next(descendants(tree, "Alignment"))], ["CoordGeom", "Profile", "CrossSects"])
        self.assertEqual((self.names("Alignment"), self.names("ProfSurf")), (["CL1"], ["EG"]))
        self.assertEqual(len(list(descendants(tree, "Profile"))), 1)
        self.assertNothingLost(result)

    def test_another_start_station_is_a_conflict(self):
        a = self.write("A", document(alignments=alignment("CL1")))
        b = self.write("B", document(alignments=alignment("CL1", start=1000)))
        conflict, = self.combine(a, b).conflicts
        self.assertIn("staStart: 0.000 against 1000.000", conflict["finding"])

    def test_two_section_sets_are_never_mixed(self):
        a = self.write("A", document(alignments=alignment("CL1", inside=sections(0, 100))))
        b = self.write("B", document(alignments=alignment("CL1", inside=sections(50, 150))))
        conflict, = self.combine(a, b).conflicts
        self.assertEqual(conflict["choices"], ["keep: A", "keep: B"])
        self.combine(a, b, decide=lambda c: "keep: B")
        self.assertEqual([n.get("sta") for n in descendants(self.tree(), "CrossSect")], ["50.000", "150.000"])

    def test_two_design_profiles_ask_which_governs(self):
        a = self.write("A", document(alignments=alignment("CL1", profile=design("FRL"))))
        b = self.write("B", document(alignments=alignment("CL1", profile=design("Option 2", z=1503))))
        asked = self.combine(a, b)
        self.assertEqual((asked.conflicts[0]["kind"], asked.conflicts[0]["choices"]), ("Governing design profile", ["FRL", "Option 2"]))
        result = self.combine(a, b, decide=lambda c: "Option 2")
        self.assertEqual(self.names("ProfAlign"), ["Option 2", "FRL"])
        self.assertNothingLost(result)

    def test_a_profile_outside_the_alignment_is_refused(self):
        a = self.write("A", document(alignments=alignment("CL1")))
        b = self.write("B", document(alignments=alignment("CL1", profile=design("Long", 0, 260))))
        with self.assertRaisesRegex(C.CombineError, "runs from station 0.000 to 260.000, outside alignment 'CL1'"):
            self.combine(a, b)

    def test_generated_terrain_data_stays_only_with_its_surface(self):
        ground = self.write("ground", document(surface("Prepared Existing Ground")))
        xyz, faces, _info = read_tin(ground, "Prepared Existing Ground")
        mark = ('<Feature name="LandXMLTools.Prepare"><Property label="role" value="existing"/><Property label="digest" value="' + tin_digest(xyz, faces)
                + '"/></Feature>')
        profile = f'<ProfSurf name="Prepared Existing Ground" state="existing"><PntList2D>0 1500 200 1504</PntList2D>{mark}</ProfSurf>'
        made = (f'<CrossSects><CrossSect sta="0"><CrossSectSurf name="Prepared Existing Ground"><PntList2D>-50 0 50 0</PntList2D>{mark}</CrossSectSurf></CrossSect></CrossSects>')
        design_file = self.write("design", document(alignments=alignment("CL1", profile=design("FRL"))))
        prepared = self.write("prepared", document(surface("Prepared Existing Ground"), alignment("CL1", profile=design("FRL") + profile, inside=made)))
        result = self.combine(design_file, prepared)
        self.assertEqual((self.names("ProfAlign"), self.names("ProfSurf"), len(self.names("CrossSect"))), (["FRL"], ["Prepared Existing Ground"], 1))
        self.assertTrue(any("source surface is here unchanged" in text for _t, text in result.notes))
        changed = self.write("changed", document(surface("Prepared Existing Ground", level=1490), alignment("CL1", profile=design("FRL") + profile, inside=made)))
        result = self.combine(design_file, changed)
        self.assertEqual((self.names("ProfSurf"), self.names("CrossSect")), ([], []))
        self.assertIn(C.REFUSED, {o["action"] for o in result.objects})


class OtherObjectTests(Case):
    def test_road_and_grading_keep_both_surfaces_with_the_level_difference(self):
        a = self.write("road", document(surface("Road FG")))
        b = self.write("site", document(surface("Pad FG", N0 + 100, E0 + 100, level=1503.5)))
        result = self.combine(a, b)
        self.assertEqual(self.names("Surface"), ["Road FG", "Pad FG"])
        text, = [t for topic, t in result.notes if topic == "Overlapping surfaces"]
        # the pad's plane is 1503 + 0.01 n + 0.02 e measured from (100, 100): 0.500 above the road plane
        self.assertIn("median +0.500 m", text)

    def test_pipe_networks_get_unique_names_and_their_references_follow(self):
        a = self.write("road", document(other=f"<PipeNetworks>{pipes('Storm A')}</PipeNetworks>"))
        b = self.write("site", document(other=f"<PipeNetworks>{pipes('Storm B', second='MH-9', north=N0 + 30)}</PipeNetworks>"))
        result = self.combine(a, b)
        self.assertTrue(result.combined)
        self.assertEqual(self.names("Struct"), ["MH-1", "MH-2", "MH-1 [site]", "MH-9"])
        self.assertEqual(self.names("Pipe"), ["P-1", "P-1 [site]"])
        second = [n for n in descendants(self.tree(), "Pipe")][1]
        self.assertEqual((second.get("refStart"), second.get("refEnd")), ("MH-1 [site]", "MH-9"))
        self.assertEqual([n.get("refPipe") for n in descendants(self.tree(), "Invert")], ["P-1", "P-1", "P-1 [site]", "P-1 [site]"])
        self.assertIn(("site", "MH-1", C.RENAMED, "MH-1 [site]"), self.actions(result, "Pipe structure"))
        self.assertNothingLost(result)
        self.assertNumbersKept(a, b)

    def test_the_same_network_name_is_asked(self):
        a = self.write("A", document(other=f"<PipeNetworks>{pipes('Storm')}</PipeNetworks>"))
        b = self.write("B", document(other=f"<PipeNetworks>{pipes('Storm', north=N0 + 3)}</PipeNetworks>"))
        self.combine(a, b, decide=lambda c: C.KEEP_BOTH)
        self.assertEqual((self.names("PipeNetwork"), self.names("Pipe")), (["Storm", "Storm [B]"], ["P-1", "P-1 [B]"]))
        Path(self.output).unlink()
        result = self.combine(a, b, decide=lambda c: "keep: B")
        self.assertEqual((self.names("PipeNetwork"), self.names("Struct")), (["Storm"], ["MH-1", "MH-2"]))
        self.assertNothingLost(result)

    def test_points(self):
        a = self.write("A", document(other=points(_1=(N0, E0, 1500), _2=(N0 + 5, E0, 1501))))
        user = f'<PlanFeatures name="Site"><PlanFeature name="Edge"><CoordGeom><Line><Start pntRef="2">{N0:.3f} {E0:.3f}</Start><End>{N0:.3f} {E0 + 9:.3f}</End></Line></CoordGeom></PlanFeature></PlanFeatures>'
        b = self.write("B", document(other=points(_1=(N0, E0, 1500), _2=(N0 + 50, E0, 1502), _3=(N0 + 6, E0, 1501)) + user))
        result = self.combine(a, b)
        self.assertEqual(self.names("CgPoint"), ["1", "2", "2 [B]", "3"])
        self.assertEqual(next(descendants(self.tree(), "Start")).get("pntRef"), "2 [B]")
        self.assertEqual(result.count(C.SKIPPED), 1)
        self.assertNothingLost(result)

    def test_feature_lines(self):
        def line(name, east, code=""):
            return (f'<PlanFeature name="{name}"><CoordGeom><Line><Start>{N0:.3f} {east:.3f}</Start><End>{N0 + 50:.3f} {east:.3f}</End></Line></CoordGeom>'
                    f'<Feature code="{code}" source="Autodesk Civil 3D"/></PlanFeature>')

        a = self.write("A", document(other=f'<PlanFeatures name="Site 1">{line("Kerb", E0, "ETW")}{line("Edge", E0 + 5)}{line("Edge", E0 + 6)}</PlanFeatures>'))
        b = self.write("B", document(other=f'<PlanFeatures name="Site 1">{line("Kerb", E0, "ETW")}{line("Edge", E0 + 7)}</PlanFeatures>'
                                           f'<PlanFeatures name="Site 2">{line("Wall", E0 + 9)}</PlanFeatures>'))
        result = self.combine(a, b)                       # 'Edge' repeats inside a file: such names identify nothing, so no question
        self.assertTrue(result.combined)
        self.assertEqual(self.names("PlanFeature"), ["Kerb", "Edge", "Edge", "Edge", "Wall"])
        self.assertEqual(self.names("PlanFeatures"), ["Site 1", "Site 2"])
        self.assertEqual([n.get("code") for n in descendants(self.tree(), "Feature")][0], "ETW")
        self.assertNothingLost(result)

    def test_elements_without_rules(self):
        parcel = "<Survey><SurveyHeader name='{}'/></Survey>"
        result = self.combine(self.write("A", document(surface("EG"), other=parcel.format("S1"))),
                              self.write("B", document(other=parcel.format("S1") + parcel.format("S2"))))
        self.assertEqual(self.names("SurveyHeader"), ["S1", "S2"])
        self.assertIn(C.SKIPPED, {o["action"] for o in result.objects if o["file"] == "B"})
        strange = "<Mystery><Thing value='{}'/></Mystery>"
        with self.assertRaisesRegex(C.CombineError, "'Mystery' element with different content"):
            self.combine(self.write("A", document(surface("EG"), other=strange.format(1))), self.write("B", document(other=strange.format(2))))

    def test_missing_references(self):
        roadway = '<Roadways><Roadway name="R" alignmentRefs="{}"/></Roadways>'
        a, b = document(alignments=alignment("CL1"), other=roadway.format("Gone")), document(surface("EG"))
        result = self.combine(self.write("A", a), self.write("B", b))
        self.assertTrue(result.combined and any("already missing" in text for _t, text in result.notes))


class WholeTests(Case):
    def test_vendors_mix_and_codes_stay(self):
        a = self.write("civil", document(surface("EG"), app="Autodesk Civil 3D"))
        b = self.write("openroads", document(alignments=alignment("CL1", inside='<Feature code="Road" source="OpenRoads"><Property label="k" value="v"/></Feature>'), app="OpenRoads Designer"))
        result = self.combine(a, b)
        self.assertEqual(next(descendants(self.tree(), "Alignment")).find("{*}Feature").get("source"), "OpenRoads")
        self.assertTrue(any("OpenRoads Designer" in text for _t, text in result.notes))

    def test_input_order_changes_names_only(self):
        files = [self.write("A", document(surface("EG") + surface("FG", level=1503), alignment("CL1"))),
                 self.write("B", document(surface("EG", shuffle=True) + surface("FG", level=1504), alignment("CL1", N0 + 20))),
                 self.write("C", document(surface("Pad", N0 + 50), alignment("CL1", inside=sections(0, 50))))]
        seen = set()
        for order in itertools.permutations(files):
            result = self.combine(*order, decide=lambda c: C.KEEP_BOTH)
            self.assertNothingLost(result)
            tree = self.tree()
            lines = sorted(n.text for n in descendants(tree, "Start"))
            levels = sorted(round(float(read_tin(self.output, name)[0][:, 2].min()), 3) for name in self.names("Surface"))
            seen.add((tuple(lines), tuple(levels), len(self.names("CrossSect"))))
            Path(self.output).unlink()
        self.assertEqual(len(seen), 1, seen)
        self.assertEqual(next(iter(seen))[1], (1500.0, 1500.0, 1503.0, 1504.0))

    def test_combining_again_changes_nothing(self):
        a = self.write("A", document(surface("EG"), alignment("CL1", profile=design("FRL"))))
        b = self.write("B", document(surface("FG", level=1503), other=f"<PipeNetworks>{pipes('S')}</PipeNetworks>"))
        self.combine(a, b)
        first = self.write("first", Path(self.output).read_text(encoding="utf-8"))
        result = self.combine(first, b)
        self.assertTrue(result.combined)
        self.assertEqual({o["action"] for o in result.objects if o["file"] == "B"}, {C.SKIPPED})
        self.assertEqual(self.names("Surface"), ["EG", "FG"])

    def test_reports(self):
        a, b = self.write("A <1>", document(surface("EG"))), self.write("B", document(surface("EG", level=1501)))
        asked = self.combine(a, b)
        page = C.report_html(asked)
        self.assertIn("Nothing was combined yet", page)
        self.assertIn("A &lt;1&gt;", page)
        table = self.folder / "objects.csv"
        C.write_objects_csv(str(table), asked)
        self.assertEqual(len(table.read_text(encoding="utf-8-sig").splitlines()), 1 + len(asked.objects))

    def test_check_only_writes_nothing(self):
        result = self.combine(self.write("A", document(surface("EG"))), self.write("B", document(surface("FG", level=1501))), check_only=True)
        self.assertFalse(result.combined or result.pending)
        self.assertFalse(Path(self.output).exists())


class CompareTests(unittest.TestCase):
    def check(self, a, b, metres=1.0, angular=""):
        return compare_elements(safe_xml.fromstring(a), safe_xml.fromstring(b), Tolerance(metres, angular))[0]

    def test_tolerances(self):
        line = '<L name="{}" dir="{}" length="{}"/>'
        base = line.format("a", "45.0", "100.0")
        self.assertEqual(self.check(base, line.format("other name", "45.000", "100.000")), SAME)
        self.assertEqual(self.check(base, line.format("a", "45.0002", "100.001")), WITHIN)       # 0.7 arc-second, 1 mm
        self.assertEqual(self.check(base, line.format("a", "45.0004", "100.0")), DIFFERENT)      # 1.4 arc-seconds
        self.assertEqual(self.check(base, line.format("a", "45.0", "100.0011")), DIFFERENT)
        self.assertEqual(self.check(base, line.format("a", "45.0", "100.003"), metres=0.3048), WITHIN)     # feet: 1 mm = 0.00328 ft
        self.assertEqual(self.check(base, line.format("a", "45.000006", "100.0"), angular="radians"), DIFFERENT)
        self.assertEqual(self.check("<L material='PVC'/>", "<L material='concrete'/>"), DIFFERENT)
        self.assertEqual(self.check("<L desc='x' oID='4'/>", "<L desc='y' oID='7'/>"), SAME)


if __name__ == "__main__":
    unittest.main()
