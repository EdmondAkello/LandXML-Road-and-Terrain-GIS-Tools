"""Processing entry point for joining LandXML files that share one reference frame."""

from __future__ import annotations

import os

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsProcessing,
    QgsProcessingException,
    QgsProcessingOutputNumber,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterEnum,
    QgsProcessingParameterFile,
    QgsProcessingParameterFileDestination,
    QgsProcessingParameterMultipleLayers,
    QgsProcessingUtils,
)

from .landxml.combine import KEPT, RENAMED, SKIPPED, combine, report_html, write_decisions, write_objects_csv
from .landxml.combine_frame import ASK, STOP
from .project_settings import ProjectSettingsAlgorithm

UNIT_VALUES = (None, "meter", "foot", "usSurveyFoot")
FILTER = "LandXML (*.xml *.landxml)"


def resolve_crs(code, name):
    """'EPSG:n' for a declared code (or a name that is itself a code) that QGIS knows; names are never guessed."""
    text = f"EPSG:{code}" if code else name if name.upper().startswith("EPSG:") else ""
    crs = QgsCoordinateReferenceSystem(text) if text else None
    return crs.authid() if crs is not None and crs.isValid() else None


class CombineLandXMLAlgorithm(ProjectSettingsAlgorithm):
    def createInstance(self):
        return CombineLandXMLAlgorithm()

    def name(self):
        return "landxml_combine"

    def displayName(self):
        return "Combine LandXML Files"

    def group(self):
        return "1. Inspect and prepare"

    def groupId(self):
        return "utilities"

    def shortHelpString(self):
        return (
            "Joins two or more LandXML files of one project into one file: lots end to end, a main road and its side roads, "
            "a road and its drainage, survey batches, or a design split over several exports.\n\n"
            "The files must share one reference frame. Units, coordinate system, datums, grid or ground marking and axis order "
            "are compared first and the run stops on any disagreement. Nothing is converted, moved or swapped.\n\n"
            "Identical objects are kept once. When two files hold different things under one name, nothing is combined: the "
            "conflicts are written to a report and to a decisions file (JSON). Write your choice for each conflict as its "
            "'decision', give that file as 'Decisions file', and run again. An object kept beside another one of the same name is "
            "tagged with its file, such as 'CL1 [Lot 2]', and references to it follow. Points with a number that is used elsewhere "
            "for another place are tagged the same way without a question, and listed.\n\n"
            "Surfaces are never merged, alignments are never joined end to end, and cross-sections of two files are never mixed. "
            "The report gives the level difference where surfaces overlap and the gap, bearing and station differences where "
            "alignments meet. Every object of every file has a line in the objects table.\n\n"
            "Try 'Check only' first: it writes the reports and no LandXML."
        )

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFile("INPUT", "Base LandXML file (its header and names are kept)", fileFilter=FILTER))
        self.addParameter(QgsProcessingParameterMultipleLayers("OTHERS", "LandXML files to add", QgsProcessing.SourceType.TypeFile))
        for name, label in (("HORIZONTAL_UNIT", "Horizontal unit of files that do not declare it"),
                            ("VERTICAL_UNIT", "Vertical unit of files that do not declare it")):
            self.addParameter(QgsProcessingParameterEnum(
                name, label, options=["Declared in every file", "Metres", "International feet", "US survey feet"], defaultValue=0))
        self.addParameter(QgsProcessingParameterBoolean(
            "CONFIRM_MATCHING", "I verified that all files share coordinates, axis order, units and vertical datum", defaultValue=False))
        self.addParameter(QgsProcessingParameterBoolean(
            "CONFIRM_EXTENTS", "Files more than 100 m apart belong together", defaultValue=False))
        self.addParameter(QgsProcessingParameterFile("DECISIONS", "Decisions file from an earlier run", fileFilter="JSON (*.json)", optional=True))
        self.addParameter(QgsProcessingParameterBoolean("CHECK_ONLY", "Check only (reports, no LandXML)", defaultValue=False))
        self.addParameter(QgsProcessingParameterFileDestination("OUTPUT", "Combined LandXML", fileFilter="LandXML (*.xml)", optional=True))
        for name, label, kind in (("REPORT", "Combination report (blank = beside the combined file)", "HTML files (*.html)"),
                                  ("OBJECTS", "Objects table", "CSV files (*.csv)"),
                                  ("DECISIONS_OUT", "Decisions file to fill in (blank = beside the combined file)", "JSON (*.json)")):
            self.addParameter(QgsProcessingParameterFileDestination(name, label, fileFilter=kind, optional=True, createByDefault=False))
        for name, label in (("KEPT", "Objects kept under their own name"), ("RENAMED", "Objects renamed"),
                            ("REPEATED", "Objects already there"), ("CONFLICTS", "Conflicts"), ("PENDING", "Conflicts without a decision")):
            self.addOutput(QgsProcessingOutputNumber(name, label))

    def processAlgorithm(self, p, c, fb):
        paths = [self.parameterAsFile(p, "INPUT", c), *self.parameterAsFileList(p, "OTHERS", c)]
        check_only = self.parameterAsBool(p, "CHECK_ONLY", c)
        output = self.parameterAsFileOutput(p, "OUTPUT", c)
        try:
            result = combine(
                paths, "" if check_only else output,
                UNIT_VALUES[self.parameterAsEnum(p, "HORIZONTAL_UNIT", c)], UNIT_VALUES[self.parameterAsEnum(p, "VERTICAL_UNIT", c)],
                self.parameterAsBool(p, "CONFIRM_MATCHING", c), self.parameterAsBool(p, "CONFIRM_EXTENTS", c),
                self.parameterAsFile(p, "DECISIONS", c), check_only, fb.pushInfo, fb.isCanceled, resolve_crs,
            )
            outputs = self.write_reports(p, c, fb, result, output, paths)
        except (OSError, ValueError, RuntimeError, SyntaxError) as exc:
            raise QgsProcessingException(str(exc)) from exc
        for check, state, finding in result.frame.checks:
            (fb.pushInfo if state == "ok" else fb.pushWarning)(f"{check}: {finding}")
        for topic, note in result.notes:
            fb.pushInfo(f"{topic}: {note}")
        blocked = [f"{check}: {finding}" for check, state, finding in result.frame.checks if state in (STOP, ASK)]
        where = f" Report: {outputs['REPORT']}"
        if blocked and not check_only:
            raise QgsProcessingException("The files do not pass the reference frame check, and nothing was combined. " + ". ".join(blocked) + "." + where)
        for conflict in result.pending:
            fb.pushWarning(f"{conflict['kind']} '{conflict['name']}' ({', '.join(conflict['files'])}): {conflict['finding']}. "
                           f"Choices: {'; '.join(conflict['choices'])}")
        if result.pending and not check_only:
            raise QgsProcessingException(
                f"{len(result.pending)} conflict(s) need your decision, and nothing was combined. Fill in the decisions file "
                f"{outputs['DECISIONS_OUT']}, choose it as 'Decisions file' and run again.{where}")
        if result.combined:
            outputs["OUTPUT"] = output
        outputs.update(KEPT=result.count(KEPT), RENAMED=result.count(RENAMED), REPEATED=result.count(SKIPPED),
                       CONFLICTS=len(result.conflicts), PENDING=len(result.pending))
        return outputs

    def write_reports(self, p, c, fb, result, output, paths):
        """The report always; the decisions file whenever there are conflicts, also when the run then stops."""
        def beside(suffix):
            stem = os.path.splitext(output)[0] if output else os.path.splitext(QgsProcessingUtils.generateTempFilename("combined.xml", c))[0]
            return stem + suffix

        out = {"REPORT": self.parameterAsFileOutput(p, "REPORT", c) or beside("_report.html")}
        table = self.parameterAsFileOutput(p, "OBJECTS", c)
        if table and result.objects:
            out["OBJECTS"] = table
        if result.conflicts:
            out["DECISIONS_OUT"] = self.parameterAsFileOutput(p, "DECISIONS_OUT", c) or beside("_decisions.json")
        real = {os.path.normcase(os.path.realpath(path)) for path in paths}
        for path in out.values():
            if os.path.normcase(os.path.realpath(path)) in real:
                raise ValueError(f"'{os.path.basename(path)}' is one of the input files; choose another file for the reports.")
        with open(out["REPORT"], "w", encoding="utf-8") as stream:
            stream.write(report_html(result, output))
        fb.pushInfo(f"Report: {out['REPORT']}")
        if "OBJECTS" in out:
            write_objects_csv(out["OBJECTS"], result)
        if "DECISIONS_OUT" in out:
            write_decisions(out["DECISIONS_OUT"], result)
            fb.pushInfo(f"Decisions file: {out['DECISIONS_OUT']}")
        return out
