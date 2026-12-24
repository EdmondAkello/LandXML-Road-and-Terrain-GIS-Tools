"""Combine LandXML Files through Processing: the question-and-answer round trip and use by the other tools."""

# ruff: noqa: E402 - bootstrap QGIS and the plugin through the runtime test module

import json
from pathlib import Path
import tempfile
import unittest

from . import test_qgis_processing as runtime

from qgis.core import QgsProcessingContext, QgsProcessingException, QgsProcessingFeedback

from landxml_plugin.combine_algorithm import resolve_crs
from landxml_plugin.landxml.common import descendants
from landxml_plugin.landxml.corridor import read_corridor_sections
from landxml_plugin.landxml.parser import load_document
from landxml_plugin.project_settings import NEVER_REMEMBERED
from tests.test_combine import E0, N0, alignment, design, document, surface


class CombineToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        runtime.QgisProcessingTests.setUpClass()
        cls.algorithms = runtime.QgisProcessingTests.algorithms

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.output = self.folder / "all.xml"
        self.context, self.feedback = QgsProcessingContext(), QgsProcessingFeedback()

    def write(self, name, text):
        path = self.folder / f"{name}.xml"
        path.write_text(text, encoding="utf-8")
        return str(path)

    def run_tool(self, *paths, **values):
        parameters = {"INPUT": paths[0], "OTHERS": list(paths[1:]), "CONFIRM_MATCHING": True, "OUTPUT": str(self.output), **values}
        algorithm = self.algorithms["landxml_combine"].create()
        ok, message = algorithm.checkParameterValues(parameters, self.context)
        self.assertTrue(ok, message)
        return algorithm.processAlgorithm(parameters, self.context, self.feedback)

    def test_questions_are_answered_in_a_file_and_the_run_repeated(self):
        a = self.write("Lot 1", document(surface("EG"), alignment("CL1")))
        b = self.write("Lot 2", document(surface("EG", east=E0 + 200), alignment("CL1", east=E0 + 200, start=200)))
        with self.assertRaisesRegex(QgsProcessingException, "2 conflict.s. need your decision"):
            self.run_tool(a, b)
        self.assertFalse(self.output.exists())
        decisions, report = self.folder / "all_decisions.json", self.folder / "all_report.html"
        self.assertTrue(decisions.is_file() and report.is_file())
        data = json.loads(decisions.read_text(encoding="utf-8"))
        for conflict in data["conflicts"]:
            conflict["decision"] = "keep both"
        decisions.write_text(json.dumps(data), encoding="utf-8")
        table = self.folder / "objects.csv"
        result = self.run_tool(a, b, DECISIONS=str(decisions), OBJECTS=str(table))
        self.assertEqual((result["OUTPUT"], result["KEPT"], result["RENAMED"], result["CONFLICTS"], result["PENDING"]), (str(self.output), 2, 2, 2, 0))
        self.assertIn("CL1 [Lot 2]", table.read_text(encoding="utf-8-sig"))
        self.assertIn("were combined into", report.read_text(encoding="utf-8"))

    def test_check_only_reports_and_does_not_fail(self):
        a, b = self.write("A", document(surface("EG"))), self.write("B", document(surface("EG", level=1501)))
        result = self.run_tool(a, b, CHECK_ONLY=True)
        self.assertEqual((result["PENDING"], result.get("OUTPUT"), self.output.exists()), (1, None, False))
        result = self.run_tool(a, self.write("C", document(surface("EG"), epsg="32736")), CHECK_ONLY=True)
        self.assertIn("Nothing was combined", Path(result["REPORT"]).read_text(encoding="utf-8"))

    def test_mismatch_is_refused_and_inputs_are_safe(self):
        a, b = self.write("A", document(surface("EG"))), self.write("B", document(surface("FG"), epsg="21037"))
        with self.assertRaisesRegex(QgsProcessingException, "Arc 1960"):
            self.run_tool(a, b)
        with self.assertRaisesRegex(QgsProcessingException, "one of the input files"):
            self.run_tool(a, self.write("C", document(surface("FG"))), REPORT=a, CHECK_ONLY=True)
        self.assertIn("LandXML", Path(a).read_text(encoding="utf-8"))
        with self.assertRaisesRegex(QgsProcessingException, "different from every input"):
            self.run_tool(a, self.write("D", document(surface("FG"))), OUTPUT=a)

    def test_prepared_files_and_later_tools(self):
        road = self.write("road", document(alignments=alignment("CL1", profile=design("FRL"))))
        ground = self.write("ground", document(surface("EG", N0 - 100)))
        prepared = str(self.folder / "prepared.xml")
        prepare = self.algorithms["prepare_landxml"].create()
        prepare.processAlgorithm({"INPUT": road, "EXISTING_FILE": ground, "EXISTING_SURFACE": "EG", "LEFT_WIDTH": 20, "RIGHT_WIDTH": 20,
                                  "CONFIRM_MATCHING": True, "OUTPUT": prepared}, self.context, self.feedback)
        with open(prepared, encoding="utf-8") as stream:
            made = stream.read().count("<CrossSectSurf")
        self.assertGreater(made, 5)
        self.run_tool(road, prepared, self.write("side", document(alignments=alignment("Side", N0 + 40))))
        root = load_document(str(self.output)).root
        self.assertEqual(len(list(descendants(root, "CrossSectSurf"))), made)              # Prepare's own fingerprint is recognised
        self.assertEqual([n.get("name") for n in descendants(root, "Alignment")], ["CL1", "Side"])
        self.assertTrue(read_corridor_sections(root))
        inspect = self.algorithms["inspect_landxml"].create()
        inspect.processAlgorithm({"INPUT": str(self.output), "OUTPUT_HTML": str(self.folder / "i.html")}, self.context, self.feedback)

    def test_declared_codes_are_compared_and_names_are_not_guessed(self):
        self.assertEqual(resolve_crs("32737", "anything"), "EPSG:32737")
        self.assertIsNone(resolve_crs("", "UTM84-37S"))
        self.assertIsNone(resolve_crs("999999", ""))

    def test_confirmations_are_never_remembered(self):
        names = {d.name() for d in self.algorithms["landxml_combine"].parameterDefinitions()}
        self.assertLessEqual(NEVER_REMEMBERED, names)
        dialog = self.algorithms["landxml_combine"].create().createCustomParametersWidget(None)
        self.addCleanup(dialog.deleteLater)
        self.assertFalse(NEVER_REMEMBERED & set(dialog._inputs))
        self.assertIn("INPUT", dialog._inputs)


if __name__ == "__main__":
    unittest.main()
