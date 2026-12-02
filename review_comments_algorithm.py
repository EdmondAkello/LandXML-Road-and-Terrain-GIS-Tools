"""Design review comments from the 3D viewer: load reviewed copies into QGIS, and answer them in a new copy."""

from __future__ import annotations

import csv
import os

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsFeatureSink,
    QgsField,
    QgsFields,
    QgsGeometry,
    QgsLineString,
    QgsPoint,
    QgsProcessing,
    QgsProcessingException,
    QgsProcessingOutputNumber,
    QgsProcessingParameterCrs,
    QgsProcessingParameterFeatureSink,
    QgsProcessingParameterFeatureSource,
    QgsProcessingParameterFile,
    QgsProcessingParameterFileDestination,
    QgsProcessingParameterMultipleLayers,
    QgsProcessingParameterString,
    QgsWkbTypes,
)

from .compat import FIELD_DOUBLE, FIELD_INT, FIELD_STRING
from .landxml import review_comments as rc
from .project_settings import ProjectSettingsAlgorithm

TEXT = ("id", "status", "priority", "category", "title", "comment", "author", "created", "updated", "path", "surface",
        "last_reply", "thread", "source")
NUMBERS = ("station", "offset", "from_sta", "to_sta", "easting", "northing", "level")
ANSWER = ("reply", "new_status")          # left empty for the designer to fill, then 'Answer Review Comments'


def _fields():
    fields = QgsFields()
    fields.append(QgsField("number", FIELD_INT))
    for name in TEXT:
        fields.append(QgsField(name, FIELD_STRING, len=4000 if name in ("comment", "thread") else 254))
    for name in NUMBERS:
        fields.append(QgsField(name, FIELD_DOUBLE))
    fields.append(QgsField("replies", FIELD_INT))
    fields.append(QgsField("sketch", FIELD_INT))
    for name in ANSWER:
        fields.append(QgsField(name, FIELD_STRING, len=2000))
    return fields


class LoadReviewCommentsAlgorithm(ProjectSettingsAlgorithm):
    def createInstance(self):
        return LoadReviewCommentsAlgorithm()

    def name(self):
        return "landxml_load_review"

    def displayName(self):
        return "Load Review Comments (3D Viewer)"

    def group(self):
        return "6. Design review"

    def groupId(self):
        return "design_review"

    def shortHelpString(self):
        return ("Loads the comments that reviewers pinned in the 3D viewer (<b>Save reviewed copy</b> in the viewer's "
                "Review panel) into QGIS: the comments as points on the model (easting, northing, level), the comments "
                "on a stretch of road as lines, and the register as a table.\n\n"
                "Give one or more reviewed copies: they are merged by comment (the newer version of each, all replies "
                "kept), as the viewer's Merge does. Each comment has its number, status, priority, category, title, "
                "text, author, station and offset, the replies, and two empty fields, <b>reply</b> and "
                "<b>new_status</b>: fill them in the attribute table, then run <b>Answer Review Comments</b> to write "
                "the answers into a new copy of the page for the reviewers.\n\n"
                "The CRS is the scene's (recorded in the page), or the one you choose.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterMultipleLayers(
            "INPUT", "Reviewed 3D viewer pages (HTML)", QgsProcessing.SourceType.TypeFile))
        self.addParameter(QgsProcessingParameterCrs("CRS", "CRS (blank = the scene's)", optional=True))
        self.addParameter(QgsProcessingParameterFeatureSink("OUTPUT", "Review comments",
                                                            type=QgsProcessing.SourceType.TypeVectorPoint))
        self.addParameter(QgsProcessingParameterFeatureSink("STRETCHES", "Comments on a stretch of road",
                                                            type=QgsProcessing.SourceType.TypeVectorLine, optional=True,
                                                            createByDefault=True))
        self.addParameter(QgsProcessingParameterFileDestination("REGISTER", "Comment register (CSV)", fileFilter="CSV (*.csv)",
                                                                optional=True))
        self.addParameter(QgsProcessingParameterFileDestination(
            "MERGED", "Merged page (all the reviewers' comments in one copy)", fileFilter="HTML (*.html)", optional=True))
        for key, label in (("COMMENTS", "Comments"), ("OPEN", "Open or answered"), ("FILES", "Pages read")):
            self.addOutput(QgsProcessingOutputNumber(key, label))

    def processAlgorithm(self, p, c, fb):
        pages = [f for f in (self.parameterAsFileList(p, "INPUT", c) or []) if f]
        if not pages:
            raise QgsProcessingException("Give at least one reviewed 3D viewer page.")
        review, sources = None, {}
        for page in pages:
            try:
                one = rc.read_review(page)
            except (OSError, ValueError) as error:
                raise QgsProcessingException(str(error)) from error
            for comment in one["comments"]:
                sources.setdefault(comment["id"], os.path.basename(page))
            review = one if review is None else rc.merge(review, one)
            fb.pushInfo(f"{os.path.basename(page)}: {len(rc.live(one))} comment(s).")
        crs = self.parameterAsCrs(p, "CRS", c)
        if not crs.isValid():
            recorded = rc.scene_crs(pages[0])
            crs = QgsCoordinateReferenceSystem(recorded) if recorded else QgsCoordinateReferenceSystem()
            if not crs.isValid():
                fb.pushWarning("The page records no CRS: the layers have none. Choose the CRS to place them on the map.")
        fields = _fields()
        sink, dest = self.parameterAsSink(p, "OUTPUT", c, fields, QgsWkbTypes.Type.PointZ, crs)
        lines, lines_dest = self.parameterAsSink(p, "STRETCHES", c, fields, QgsWkbTypes.Type.LineStringZ, crs)
        records = rc.rows(review)
        for r in records:
            attrs = [r["number"]] + [sources.get(r["id"], "") if name == "source" else r.get(name, "") for name in TEXT]
            attrs += [r[name] for name in NUMBERS] + [r["replies"], int(r["sketch"]), "", ""]
            feature = QgsFeature(fields)
            feature.setAttributes(attrs)
            if r["easting"] is not None:
                feature.setGeometry(QgsGeometry(QgsPoint(r["easting"], r["northing"], r["level"] or 0.0)))
            sink.addFeature(feature, QgsFeatureSink.Flag.FastInsert)
            if lines is not None and len(r["stretch"]) > 1:
                line = QgsFeature(fields)
                line.setAttributes(attrs)
                line.setGeometry(QgsGeometry(QgsLineString([QgsPoint(*xyz) for xyz in r["stretch"]])))
                lines.addFeature(line, QgsFeatureSink.Flag.FastInsert)
        register = self.parameterAsFileOutput(p, "REGISTER", c)
        if register:
            with open(register, "w", newline="", encoding="utf-8-sig") as stream:
                columns = [k for k in records[0] if k != "stretch"] if records else ["number"]
                writer = csv.DictWriter(stream, columns, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(records)
        merged = self.parameterAsFileOutput(p, "MERGED", c)
        if merged:
            if os.path.abspath(merged) in {os.path.abspath(x) for x in pages}:
                raise QgsProcessingException("Write the merged page to a new file: the reviewers' copies are kept as they are.")
            rc.write_review(pages[0], merged, review)
        open_ = sum(1 for r in records if r["status"] in ("Open", "Answered"))
        fb.pushInfo(f"{len(records)} comment(s), {open_} open or answered, from {len(pages)} page(s).")
        return {"OUTPUT": dest, "STRETCHES": lines_dest, "REGISTER": register or None, "MERGED": merged or None,
                "COMMENTS": len(records), "OPEN": open_, "FILES": len(pages)}


class AnswerReviewCommentsAlgorithm(ProjectSettingsAlgorithm):
    def createInstance(self):
        return AnswerReviewCommentsAlgorithm()

    def name(self):
        return "landxml_answer_review"

    def displayName(self):
        return "Answer Review Comments (3D Viewer)"

    def group(self):
        return "6. Design review"

    def groupId(self):
        return "design_review"

    def shortHelpString(self):
        return ("Writes the designer's answers into a new copy of a reviewed 3D viewer page, for the next round of "
                "review.\n\nLoad the comments with <b>Load Review Comments</b>, type a <b>reply</b> and, where it "
                "changes, a <b>new_status</b> (Open, Answered, Resolved or Closed) in the comments layer's attribute "
                "table, then run this tool with that layer and the page. Each filled row becomes a reply under its "
                "comment, signed with your name and dated; the reviewers see it in the comment's thread when they open "
                "the new copy. The page you give is not changed.")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFile("PAGE", "Reviewed 3D viewer page (HTML)",
                                                     fileFilter="HTML (*.html *.htm)"))
        self.addParameter(QgsProcessingParameterFeatureSource("COMMENTS", "Comments layer with reply / new_status filled",
                                                              [QgsProcessing.SourceType.TypeVector]))
        self.addParameter(QgsProcessingParameterString("AUTHOR", "Your name (signs the replies)"))
        self.addParameter(QgsProcessingParameterFileDestination("OUTPUT", "New copy of the page", fileFilter="HTML (*.html)"))
        self.addOutput(QgsProcessingOutputNumber("ANSWERED", "Comments answered"))

    def processAlgorithm(self, p, c, fb):
        page = self.parameterAsFile(p, "PAGE", c)
        out = self.parameterAsFileOutput(p, "OUTPUT", c)
        if os.path.abspath(out) == os.path.abspath(page):
            raise QgsProcessingException("Write a new copy: the reviewed page is kept as it is.")
        author = self.parameterAsString(p, "AUTHOR", c).strip()
        if not author:
            raise QgsProcessingException("Give your name: it signs the replies.")
        source = self.parameterAsSource(p, "COMMENTS", c)
        names = source.fields().names()
        for need in ("id", "reply", "new_status"):
            if need not in names:
                raise QgsProcessingException(f"The layer has no '{need}' field: use the layer from Load Review Comments.")
        try:
            review = rc.read_review(page)
        except (OSError, ValueError) as error:
            raise QgsProcessingException(str(error)) from error
        answered = 0
        for feature in source.getFeatures():
            text = str(feature["reply"] or "").strip() if feature["reply"] not in (None, "NULL") else ""
            status = str(feature["new_status"] or "").strip().capitalize() if feature["new_status"] not in (None, "NULL") else ""
            if not text and not status:
                continue
            if status and status not in rc.STATUSES:
                raise QgsProcessingException(f"Comment {feature['number']}: status '{status}' is not one of "
                                             f"{', '.join(rc.STATUSES)}.")
            try:
                rc.reply(review, str(feature["id"]), author, text, status or None)
            except KeyError:
                fb.pushWarning(f"Comment {feature['number']} is not in this page: skipped (load the comments from it).")
                continue
            answered += 1
        rc.write_review(page, out, review)
        fb.pushInfo(f"{answered} comment(s) answered in {os.path.basename(out)}.")
        return {"OUTPUT": out, "ANSWERED": answered}
