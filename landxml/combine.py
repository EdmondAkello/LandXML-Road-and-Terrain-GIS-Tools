"""Combine LandXML files that share one reference frame into one file (no QGIS).

Principles: nothing is guessed or converted, nothing disappears without a line in the report, the
inputs are never changed, and objects that need no renaming keep their numbers as written. When two
files hold different things under one name, the run lists the conflict and stops; the answers go in a
decisions file and the run is repeated with it.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import csv
import html
import json
import math
import os
import re
import tempfile
import xml.etree.ElementTree as ET  # nosec B405 - builds nodes; parsing uses hardened safe_xml

import numpy as np

from .combine_compare import (DIFFERENT, SAME, WITHIN, Tolerance, compare_elements, compare_surfaces, constant_shift, plan_points,
                              read_surface, signature)
from .combine_frame import ASK, METRES, STOP, UNIT_LABELS, CombineError, check_frame, open_sources, shift_hint
from .common import child, descendants, local_name
from .geometry import read_alignments
from .parser import load_document
from .tin_overlay import TinIndex
from .xml_io import adopt_namespace, metadata, tin_digest, write_tree, write_units

COLLECTIONS = {"Surfaces": "Surface", "Alignments": "Alignment", "Roadways": "Roadway", "PipeNetworks": "PipeNetwork",
               "Monuments": "Monument", "PlanFeatures": "PlanFeature", "Parcels": "Parcel"}
# Kinds whose names must be unique in the combined file. Pipe, Struct and Monument names are keys over
# the whole file in the LandXML schema; the others are looked up by name by every reader.
UNIQUE = ("Surface", "Alignment", "Roadway", "PipeNetwork", "Pipe", "Struct", "Monument")
KIND_LABELS = {"PlanFeature": "Feature line", "PipeNetwork": "Pipe network", "Struct": "Pipe structure", "CgPoint": "Point",
               "CgPoints": "Point group", "ProfAlign": "Design profile", "ProfSurf": "Surface profile", "CrossSects": "Cross-sections"}
ONE_ONLY = ("Units", "CoordinateSystem", "Project", "Application")
FRAME_TAGS = ("CoordGeom", "AlignPIs", "StaEquation", "Start")          # what makes an alignment that alignment
PART_ORDER = ("Start", "CoordGeom", "AlignPIs", "Cant", "StaEquation", "Profile", "CrossSects", "Superelevation", "Feature")
# attribute -> kind it names; a list holds several names separated by spaces
REFERENCES = {"surfaceRef": "Surface", "surfBase": "Surface", "surfCompare": "Surface", "surfaceRefs": "Surface",
              "alignmentRef": "Alignment", "alignmentRefs": "Alignment", "refStart": "Struct", "refEnd": "Struct",
              "refPipe": "Pipe", "mntRef": "Monument", "pntRef": "CgPoint"}
LISTS = ("surfaceRefs", "alignmentRefs")
KEEP_BOTH = "keep both"
NO_NAME = "(no name)"
JOIN_REACH_M = 100.0         # alignment ends closer than this are reported as a joint
KEPT, RENAMED, SKIPPED, REPLACED, DROPPED, NOTED = ("kept", "renamed", "skipped (already there)", "replaced (your choice)",
                                                    "left out (your choice)", "noted")
REFUSED = "refused"


class DecisionsNeeded(CombineError):
    """Conflicts without an answer; nothing was combined."""


@dataclass
class Result:
    sources: list
    frame: object
    objects: list = field(default_factory=list)      # dicts: file, kind, name, action, new_name, detail
    conflicts: list = field(default_factory=list)
    notes: list = field(default_factory=list)        # (topic, text)
    combined: bool = False

    @property
    def pending(self):
        return [c for c in self.conflicts if c["decision"] is None]

    def count(self, action):
        return sum(1 for o in self.objects if o["action"] == action)


def _label(kind):
    return KIND_LABELS.get(kind, kind)


def _tokens(value, names):
    """The names in a list attribute. LandXML separates them by spaces, yet names may hold spaces too."""
    if value in names:
        return [value]
    words, out, i = value.split(), [], 0
    while i < len(words):
        for j in range(len(words), i, -1):
            if " ".join(words[i:j]) in names:
                break
        out.append(" ".join(words[i:j]))
        i = j
    return out


def _references(root):
    """(attribute name, kind, element, key) of every reference below ``root``."""
    for node in root.iter():
        if isinstance(node.tag, str):
            for key in node.attrib:
                kind = REFERENCES.get(local_name(key))
                if kind:
                    yield local_name(key), kind, node, key


def _names_of(root):
    names = {kind: set() for kind in set(REFERENCES.values())}
    for node in root.iter():
        kind = local_name(node.tag)
        if kind in names and node.get("name"):
            names[kind].add(node.get("name"))
    return names


def _broken(root):
    names, found = _names_of(root), set()
    for attribute, kind, node, key in _references(root):
        value = node.get(key).strip()
        for name in (_tokens(value, names[kind]) if attribute in LISTS else [value]):
            if name and name not in names[kind]:
                found.add((attribute, name))
    return found


def _station_range(alignment):
    try:
        start = float(alignment.get("staStart", "nan"))
        return start, start + float(alignment.get("length", "nan"))
    except ValueError:
        return math.nan, math.nan


def _profile_stations(node):
    stations = []
    for item in node.iter():
        tag = local_name(item.tag)
        values = (item.text or "").split()
        try:
            if tag in ("PVI", "ParaCurve", "UnsymParaCurve", "CircCurve"):
                stations.append(float(values[0]))
            elif tag == "PntList2D":
                stations += [float(v) for v in values[::2]]
        except (ValueError, IndexError):
            continue
    return stations


class _Combiner:
    def __init__(self, sources, frame, decisions, log, cancel):
        self.result = Result(sources, frame)
        self.used = [s for s in sources if s.same_as is None]
        self.base = self.used[0]
        self.root = self.base.root
        self.log, self.cancel = log, cancel
        self.metres = METRES[frame.horizontal]
        units = child(self.root, "Units")
        declared = next((n for n in units if local_name(n.tag) in ("Metric", "Imperial")), None) if units is not None else None
        self.tolerance = Tolerance(self.metres, "" if declared is None else declared.get("angularUnit") or declared.get("directionUnit"))
        self.decisions = decisions or {}
        self.registry = {kind: {} for kind in UNIQUE + ("CgPoint",)}      # kind -> name -> element
        self.origin = {}                                  # id(element) -> source label
        self.surfaces = {}                                # id(element) -> (source, index in its file)
        self.tins = {}
        self.broken_inputs = set()
        self.signatures = {}                              # (kind, content) -> first element with it
        self.pipe_names = {}                              # id(pipe or structure) -> its name in the input
        self.variants = {}                                # (kind, name in the inputs) -> elements kept under another name
        self.expected = {s.label: 0 for s in self.used}
        self.design_profiles = {}                         # alignment name -> {profile name: source label}

    # -------------------------------------------------------------- bookkeeping
    def record(self, source, kind, name, action, new_name="", detail=""):
        self.result.objects.append({"file": source.label if hasattr(source, "label") else source, "kind": _label(kind),
                                    "name": name or NO_NAME, "action": action, "new_name": new_name, "detail": detail})

    def note(self, topic, text):
        self.result.notes.append((topic, text))

    def ask(self, kind, name, labels, finding, choices, suggested=""):
        """The user's decision, or None (the run then goes on only to list the remaining conflicts)."""
        key = " | ".join([_label(kind), name, *sorted(labels)])
        decision = self.decisions.get(key)
        if decision is not None and decision not in choices:
            raise CombineError(f"Decision '{decision}' for '{key}' is not one of: {', '.join(choices)}.")
        self.result.conflicts.append({"id": key, "kind": _label(kind), "name": name, "files": sorted(labels), "finding": finding,
                                      "choices": list(choices), "suggested": suggested, "decision": decision})
        return decision

    def new_name(self, kind, name, label, listed=False):
        """A readable unique name: 'CL1 [Lot 2]'; without spaces when a list attribute refers to it."""
        taken = self.registry.get(kind, {})
        stem, n = f"{name} [{label}]", 2
        candidate = stem
        while True:
            text = re.sub(r"\s+", "_", candidate) if listed else candidate
            if text not in taken:
                return text
            candidate, n = f"{stem} ({n})", n + 1

    def check_cancel(self):
        if self.cancel():
            raise RuntimeError("Combining cancelled; nothing was written.")

    # -------------------------------------------------------------- what a file holds
    def inventory(self, source):
        """Objects of a file: [(kind, element, collection)], and the duplicate-name check."""
        objects, names = [], {kind: set() for kind in UNIQUE}
        surfaces = {id(n): i for i, n in enumerate(descendants(source.root, "Surface"))}
        for top in source.root:
            tag = local_name(top.tag)
            if not tag or tag in ONE_ONLY:
                continue
            if tag in COLLECTIONS:
                for node in top:
                    kind = local_name(node.tag)
                    if not kind:
                        continue
                    objects.append((kind, node, top))
                    if kind == "Surface":
                        self.surfaces[id(node)] = (source, surfaces[id(node)])
            else:
                objects.append((tag, top, None))
        for kind in UNIQUE:
            for node in descendants(source.root, kind):
                name = node.get("name")
                if kind == "Surface" and id(node) not in self.surfaces:
                    continue
                if name and name in names[kind]:
                    raise CombineError(f"{source.label} holds two {_label(kind).lower()}s named '{name}'. "
                                       "Give them unique names before combining.")
                names[kind].add(name)
        return objects

    def tin(self, node):
        key = id(node)
        if key not in self.tins:
            source, index = self.surfaces[key]
            self.tins[key] = read_surface(source, index)
        return self.tins[key]

    def visible_digest(self, node):
        source, index = self.surfaces[id(node)]
        tin = read_surface(source, index, hidden=False)
        return None if tin is None else tin_digest(tin[0], tin[1].astype(np.int32))      # as the reader gives them to Prepare

    # -------------------------------------------------------------- placing objects
    def register(self, kind, node, source):
        self.origin[id(node)] = source.label
        if kind in self.registry and node.get("name"):
            self.registry[kind][node.get("name")] = node
        if kind == "PipeNetwork":
            for part in ("Struct", "Pipe"):
                for item in descendants(node, part):
                    self.registry[part][item.get("name")] = item
                    self.origin[id(item)] = source.label
        if kind == "CgPoints":
            for point in descendants(node, "CgPoint"):
                if id(point) not in self.origin:
                    self.origin[id(point)] = source.label
                    if point.get("name"):
                        self.registry["CgPoint"].setdefault(point.get("name"), point)
        if kind == "Alignment":
            for profile in descendants(node, "ProfAlign"):
                self.design_profiles.setdefault(node.get("name"), {})[profile.get("name") or NO_NAME] = source.label
        if kind in ("PlanFeature", "Parcel", "Roadway", "PipeNetwork", "Monument"):
            self.signatures.setdefault((kind, signature(node)), node)

    def container(self, collection):
        """The output collection an object goes into: the same tag and name, else a new one after the last."""
        tag, name = local_name(collection.tag), collection.get("name") or ""
        same = [n for n in self.root if local_name(n.tag) == tag]
        for node in same:
            if (node.get("name") or "") == name or not name:
                return node
        for node in same:
            if not node.get("name"):
                return node
        shell = ET.Element(collection.tag, dict(collection.attrib))
        adopt_namespace(shell, self.root)
        self.root.insert(list(self.root).index(same[-1]) + 1 if same else len(self.root), shell)
        return shell

    def place(self, kind, node, collection, source):
        copied = adopt_namespace(node, self.root)
        parent = self.root if collection is None else self.container(collection)
        feature = next((i for i, n in enumerate(parent) if local_name(n.tag) == "Feature"), None) if parent is not self.root else None
        if feature is None or kind == "Feature":
            parent.append(copied)
        else:
            parent.insert(feature, copied)
        self.register(kind, copied, source)
        return copied

    def swap(self, kind, old, new, source):
        """Put ``new`` where ``old`` stands in the output."""
        adopt_namespace(new, self.root)
        for parent in self.root.iter():
            for i, node in enumerate(parent):
                if node is old:
                    parent[i] = new
                    self.unregister(kind, old)
                    self.register(kind, new, source)
                    return
        raise RuntimeError("The object to replace is not in the output.")

    def unregister(self, kind, node):
        if kind in self.registry:
            self.registry[kind].pop(node.get("name"), None)
        if kind == "PipeNetwork":
            for part in ("Struct", "Pipe"):
                for item in descendants(node, part):
                    self.registry[part].pop(item.get("name"), None)
        if kind == "Alignment":
            self.design_profiles.pop(node.get("name"), None)

    def rename(self, kind, node, source, tree):
        """Rename ``node`` and every reference to it in its own file's tree."""
        old = node.get("name")
        names = _names_of(tree)
        listed = any(attribute in LISTS and k == kind and old in _tokens(n.get(key), names[kind])
                     for attribute, k, n, key in _references(tree))
        new = self.new_name(kind, old, source.label, listed)
        self.retarget(kind, old, new, tree)
        node.set("name", new)
        return new

    @staticmethod
    def retarget(kind, old, new, tree):
        """Point every reference to ``old`` in one file's tree to ``new``."""
        names = _names_of(tree).get(kind, set())
        for attribute, k, n, key in list(_references(tree)):
            if k != kind:
                continue
            if attribute in LISTS:
                n.set(key, " ".join(new if t == old else t for t in _tokens(n.get(key), names)))
            elif n.get(key) == old:
                n.set(key, new)

    # -------------------------------------------------------------- the run
    def run(self):
        first = True
        for source in self.used:
            self.check_cancel()
            self.log(f"Reading {source.label}")
            self.broken_inputs |= _broken(source.root)
            objects = self.inventory(source)
            if not objects:
                raise CombineError(f"{source.label} holds no surfaces, alignments, points or other objects. Nothing was written.")
            if first:
                self.take_base(objects, source)
                first = False
            else:
                self.header(source)
                for kind, node, collection in objects:
                    self.check_cancel()
                    self.add(kind, node, collection, source)
        for source in self.result.sources:
            if source.same_as is not None:
                self.note("Repeated file", f"{source.label} is byte for byte the same as {source.same_as}; it was used once.")
        self.governing_profiles()
        self.generated_data()
        self.cross_notes()
        self.references()
        return self.result

    def take_base(self, objects, source):
        for kind, node, _collection in objects:
            self.register(kind, node, source)
            self.record_all(kind, node, source, KEPT)

    def parts(self, kind, node):
        """The objects inside an object that the report counts on their own: [(kind, name, elements)]."""
        out = []
        if kind == "Alignment":
            for item in node:
                tag = local_name(item.tag)
                if not tag or tag in FRAME_TAGS:
                    continue
                if tag == "Profile":
                    for inner in item:
                        t = local_name(inner.tag)
                        if t:
                            out.append((t if t in ("ProfAlign", "ProfSurf") else f"Profile/{t}", inner.get("name") or "", inner))
                else:
                    out.append((tag, item.get("name") or "", item))
        elif kind == "PipeNetwork":
            for part in ("Struct", "Pipe"):
                out += [(part, n.get("name") or "", n) for n in descendants(node, part)]
        elif kind == "CgPoints":
            out += [("CgPoint", n.get("name") or n.get("pntRef") or "", n) for n in descendants(node, "CgPoint")]
        grouped = {}
        for k, name, element in out:
            unnamed = k in ("CgPoint",) or (not name and k not in ("Superelevation",))
            grouped.setdefault((k, name, id(element) if unnamed else 0), []).append(element)
        return [(k, name, elements) for (k, name, _i), elements in grouped.items()]

    def record_all(self, kind, node, source, action, detail=""):
        """One line for the object and one for each part."""
        self.expected[source.label] += 1
        self.record(source, kind, node.get("name"), action, "", detail)
        for part, name, _elements in self.parts(kind, node):
            self.expected[source.label] += 1
            self.record(source, part, name, action, "",
                        f"with {_label(kind).lower()} '{node.get('name') or '(no name)'}'")

    def header(self, source):
        for tag in ("Project", "Application"):
            theirs, ours = child(source.root, tag), child(self.root, tag)
            if theirs is None:
                continue
            text = theirs.get("name") or theirs.get("desc") or ""
            if ours is None:
                self.root.insert(sum(1 for n in self.root if local_name(n.tag) in ("Units", "CoordinateSystem")), adopt_namespace(deepcopy(theirs), self.root))
                self.note("File details", f"{tag} details ('{text}') taken from {source.label}; the base file has none.")
            elif compare_elements(ours, theirs, self.tolerance)[0] != SAME or (ours.get("name") or "") != (theirs.get("name") or ""):
                self.note("File details", f"{source.label} names its {tag.lower()} '{text}'. A LandXML file keeps the base file's: "
                          f"'{ours.get('name') or ''}'.")
        units, ours = child(source.root, "CoordinateSystem"), child(self.root, "CoordinateSystem")
        if units is not None and ours is None:
            self.note("File details", f"{source.label} declares a coordinate system ({units.get('epsgCode') or units.get('name') or units.get('desc') or ''}); "
                      "the base file does not, and the combined file is left without one.")

    def add(self, kind, node, collection, source):
        if kind == "CgPoints":
            return self.add_points(node, source)
        if collection is None or kind in ("Feature",) or kind not in COLLECTIONS.values():
            return self.add_other(kind, node, collection, source)
        name = node.get("name")
        ours = self.registry[kind].get(name) if kind in self.registry and name else None
        if kind in ("PlanFeature", "Parcel"):
            ours = self.named_once(kind, name, source)
        if ours is None:
            twin = self.twin(kind, node)
            if twin is not None and kind in ("PlanFeature", "Parcel") and (twin.get("name") or "") == (name or ""):
                return self.record_all(kind, node, source, SKIPPED, detail=f"identical to the one from {self.origin[id(twin)]}")
            if twin is not None:
                self.note("Renamed copy", f"{_label(kind)} '{name or '(no name)'}' from {source.label} is identical to "
                          f"'{twin.get('name') or '(no name)'}' from {self.origin[id(twin)]}. Both are kept; drop one if it is a copy.")
            return self.accept(kind, node, collection, source)
        variant = self.variant(kind, node, ours, source)
        if variant is not None:
            if kind != "Alignment":
                return self.record_all(kind, node, source, SKIPPED, detail=f"identical to '{variant.get('name')}' from {self.origin[id(variant)]}")
            ours = variant
        if kind == "Alignment":
            return self.add_alignment(node, ours, collection, source)
        found, detail = (compare_surfaces(ours, node, self.tin(ours), self.tin(node), self.tolerance) if kind == "Surface"
                         else compare_elements(ours, node, self.tolerance))
        other = self.origin[id(ours)]
        if found == SAME:
            return self.record_all(kind, node, source, SKIPPED, detail=f"identical to the one from {other}")
        keep_ours, keep_theirs = f"keep: {other}", f"keep: {source.label}"
        decision = self.ask(kind, name, (other, source.label), self.finding(found, detail, ours, node),
                            (KEEP_BOTH, keep_ours, keep_theirs), keep_ours if found == WITHIN and other == self.base.label else "")
        if decision == keep_ours:
            return self.record_all(kind, node, source, DROPPED, detail=f"the one from {other} was chosen")
        if decision == keep_theirs:
            self.supersede(kind, ours, source)
            self.swap(kind, ours, node, source)
            if kind == "PipeNetwork":
                self.free_pipe_names(node, source)
            return self.record_all(kind, node, source, KEPT, detail=f"chosen over the one from {other}")
        self.accept(kind, node, collection, source, rename=True)

    def variant(self, kind, node, ours, source):
        """An object already kept under a tagged name that this one repeats; references then follow it."""
        def same(other):
            if kind == "Alignment":
                return self.same_line(other, node)[0] == SAME
            if kind == "Surface":
                return compare_surfaces(other, node, self.tin(other), self.tin(node), self.tolerance)[0] == SAME
            return compare_elements(other, node, self.tolerance)[0] == SAME

        name = node.get("name")
        if kind not in self.registry or same(ours):
            return None
        for other in self.variants.get((kind, name), []):
            if self.registry[kind].get(other.get("name")) is other and same(other):
                self.retarget(kind, name, other.get("name"), source.root)
                return other
        return None

    def finding(self, found, detail, ours, theirs):
        text = ("The same within 1 mm and 1 arc-second" if found == WITHIN else "Different content under the same name")
        if detail:
            text += f" ({detail})"
        if found == DIFFERENT:
            if id(ours) in self.surfaces and self.tin(ours) is not None and self.tin(theirs) is not None:
                shift = constant_shift(self.tin(ours)[0], self.tin(theirs)[0], 1.0 / self.metres)
            else:
                shift = constant_shift(plan_points(ours), plan_points(theirs), 1.0 / self.metres)
            if shift is not None:
                a, b = shift[0] * self.metres, shift[1] * self.metres
                hint = shift_hint(a, b)
                text += f". Every point is moved by ({a:+,.3f}, {b:+,.3f}) m" + (f": {hint}" if hint else "")
        return text

    def supersede(self, kind, ours, source):
        """Change the earlier object's report lines to 'replaced'."""
        label, name = self.origin[id(ours)], ours.get("name") or NO_NAME
        inside = f"{_label(kind).lower()} '{name}'"
        for line in self.result.objects:
            itself = line["file"] == label and line["kind"] == _label(kind) and (line["new_name"] or line["name"]) == name
            if line["action"] in (KEPT, RENAMED) and (itself or inside in line["detail"]):
                line.update(action=REPLACED, detail=f"the one from {source.label} was chosen")

    def named_once(self, kind, name, source):
        """Feature lines and parcels may repeat names; only a name used once on each side can clash."""
        if not name:
            return None
        theirs = [n for n in descendants(source.root, kind) if n.get("name") == name]
        ours = [n for n in descendants(self.root, kind) if n.get("name") == name and self.origin.get(id(n)) != source.label]
        return ours[0] if len(ours) == 1 and len(theirs) == 1 else None

    def twin(self, kind, node):
        """An object of the output with the same content (whatever its name), or None."""
        if kind not in ("Surface", "Alignment"):
            return self.signatures.get((kind, signature(node))) if len(node) else None
        for ours in descendants(self.root, kind):
            if id(ours) not in self.origin:
                continue
            if kind == "Surface":
                a, b = self.tin(ours), self.tin(node)
                if a is None or b is None or a[0].shape != b[0].shape or a[1].shape != b[1].shape:
                    continue
                if compare_surfaces(ours, node, a, b, self.tolerance)[0] == SAME:
                    return ours
            elif kind == "Alignment":
                if child(ours, "CoordGeom") is not None and self.same_line(ours, node)[0] == SAME:
                    return ours
        return None

    def accept(self, kind, node, collection, source, rename=False):
        old, new = node.get("name"), ""
        if rename:
            new = self.rename(kind, node, source, source.root)
        if kind == "PipeNetwork":
            self.free_pipe_names(node, source)
        parts = self.parts(kind, node)
        placed = self.place(kind, node, collection, source)
        if new:
            self.variants.setdefault((kind, old), []).append(placed)
        self.expected[source.label] += 1
        self.record(source, kind, old, RENAMED if new else KEPT, new)
        for part, name, elements in parts:
            self.expected[source.label] += 1
            was = self.pipe_names.get(id(elements[0]))
            self.record(source, part, was or name, RENAMED if was else KEPT, name if was else "",
                        f"with {_label(kind).lower()} '{placed.get('name') or '(no name)'}'")

    def free_pipe_names(self, network, source):
        """Pipe and structure names are keys over the whole file: rename the ones already taken."""
        for part in ("Struct", "Pipe"):
            for item in descendants(network, part):
                name = item.get("name")
                holder = self.registry[part].get(name)
                if holder is not None and holder is not item:
                    self.pipe_names[id(item)] = name
                    new = self.rename(part, item, source, network)
                    self.registry[part][new] = item

    def add_other(self, kind, node, collection, source):
        """Elements without rules of their own: identical ones once, others passed through unchanged."""
        known = kind in ("GradeModel", "Survey", "Amendment", "Monuments", "Feature", "FeatureDictionary") or collection is not None
        parent = self.root if collection is None else next(
            (n for n in self.root if local_name(n.tag) == local_name(collection.tag)), None)
        ours = [] if parent is None else [n for n in parent if local_name(n.tag) == kind]
        for item in ours:
            if (item.get("name") or "") == (node.get("name") or "") and compare_elements(item, node, self.tolerance)[0] == SAME:
                return self.record_all(kind, node, source, SKIPPED, detail=f"identical to the one from {self.origin.get(id(item), self.base.label)}")
        if ours and not known:
            raise CombineError(f"Both {self.origin.get(id(ours[0]), self.base.label)} and {source.label} hold a '{kind}' element with "
                               "different content, and this tool has no rule for joining them. Nothing was written.")
        self.place(kind, node, collection, source)
        self.record_all(kind, node, source, KEPT, detail="passed through unchanged")

    def add_points(self, group, source):
        """Points: the same number and place once; the same number elsewhere is renamed and listed."""
        name = group.get("name")
        ours = next((g for g in self.root if local_name(g.tag) == "CgPoints" and (g.get("name") or "") == (name or "")), None)
        self.expected[source.label] += 1
        keep = []
        for point in list(descendants(group, "CgPoint")):
            self.expected[source.label] += 1
            number = point.get("name")
            other = self.registry["CgPoint"].get(number) if number else None
            if other is None:
                twin = None if number or ours is None else next(
                    (p for p in descendants(ours, "CgPoint") if not p.get("name") and p.get("pntRef") == point.get("pntRef")
                     and compare_elements(p, point, self.tolerance)[0] == SAME), None)
                if twin is not None:
                    self.record(source, "CgPoint", point.get("pntRef"), SKIPPED, detail="already in the group")
                    continue
                keep.append(point)
                self.record(source, "CgPoint", number or point.get("pntRef"), KEPT)
                continue
            found, detail = compare_elements(other, point, self.tolerance)
            holder = self.origin.get(id(other), self.base.label)
            if found in (SAME, WITHIN):
                self.record(source, "CgPoint", number, SKIPPED, detail=f"the same point as in {holder}"
                            + (f" within 1 mm ({detail})" if found == WITHIN else ""))
                continue
            new = self.rename("CgPoint", point, source, source.root)
            keep.append(point)
            self.record(source, "CgPoint", number, RENAMED, new, f"point {number} in {holder} is another one ({detail})")
        total = sum(1 for _ in descendants(group, "CgPoint"))
        if ours is None and (keep or not total):
            for point in list(group):
                if local_name(point.tag) == "CgPoint" and not any(point is k for k in keep):
                    group.remove(point)
            self.place("CgPoints", group, None, source)
            self.record(source, "CgPoints", name, KEPT)
        elif keep:
            for point in keep:
                ours.append(adopt_namespace(point, self.root))
            self.record(source, "CgPoints", name, KEPT, detail=f"its new points were added to the group from {self.origin.get(id(ours), self.base.label)}")
        else:
            self.record(source, "CgPoints", name, SKIPPED, detail="every point is already there")
            return
        for point in keep:
            self.origin[id(point)] = source.label
            if point.get("name"):
                self.registry["CgPoint"][point.get("name")] = point

    # -------------------------------------------------------------- alignments
    def same_line(self, a, b):
        """Geometry, start station and station equations only."""
        def shell(node):
            out = ET.Element("Alignment", {k: node.get(k) for k in ("staStart", "length") if node.get(k) is not None})
            out.extend([item for item in node if local_name(item.tag) in FRAME_TAGS])
            return out
        return compare_elements(shell(a), shell(b), self.tolerance)

    def add_alignment(self, node, ours, collection, source):
        name, other = node.get("name"), self.origin[id(ours)]
        found, detail = self.same_line(ours, node)
        keep_ours, keep_theirs = f"keep: {other}", f"keep: {source.label}"
        if found == SAME:
            self.expected[source.label] += 1
            self.record(source, "Alignment", name, SKIPPED, detail=f"identical to the one from {other}; its profiles and sections follow")
            return self.join_parts(ours, node, source)
        decision = self.ask("Alignment", name, (other, source.label), self.finding(found, detail, ours, node),
                            (KEEP_BOTH, keep_ours, keep_theirs), keep_ours if found == WITHIN and other == self.base.label else "")
        if decision == KEEP_BOTH or decision is None:
            return self.accept("Alignment", node, collection, source, rename=True)
        if found == WITHIN:                              # one line kept, the parts of both joined on it
            self.expected[source.label] += 1
            if decision == keep_ours:
                self.record(source, "Alignment", name, DROPPED, detail=f"the line from {other} was chosen; its profiles and sections follow")
                return self.join_parts(ours, node, source)
            self.record(source, "Alignment", name, KEPT, detail=f"its line was chosen over the one from {other}")
            for line in self.result.objects:
                if line["file"] == other and line["kind"] == "Alignment" and (line["new_name"] or line["name"]) == name:
                    line.update(action=REPLACED, detail=f"the line from {source.label} was chosen")
            for tag in FRAME_TAGS:
                for item in [n for n in ours if local_name(n.tag) == tag]:
                    ours.remove(item)
            for item in reversed([n for n in node if local_name(n.tag) in FRAME_TAGS]):
                ours.insert(0, adopt_namespace(deepcopy(item), self.root))
            for key in ("staStart", "length"):
                if node.get(key) is not None:
                    ours.set(key, node.get(key))
            self.origin[id(ours)] = source.label
            return self.join_parts(ours, node, source)
        if decision == keep_ours:
            return self.record_all("Alignment", node, source, DROPPED, detail=f"the one from {other} was chosen")
        self.supersede("Alignment", ours, source)
        self.swap("Alignment", ours, node, source)
        self.record_all("Alignment", node, source, KEPT, detail=f"chosen over the one from {other}")

    def insert_part(self, alignment, node):
        tag = local_name(node.tag)
        rank = PART_ORDER.index(tag) if tag in PART_ORDER else len(PART_ORDER) - 1
        at = len(alignment)
        for i, item in enumerate(alignment):
            t = local_name(item.tag)
            if t in PART_ORDER and PART_ORDER.index(t) > rank:
                at = i
                break
        alignment.insert(at, adopt_namespace(node, self.root))

    def join_parts(self, ours, node, source):
        """Attach another file's profiles, sections and the rest to the same alignment."""
        name = ours.get("name")
        start, end = _station_range(ours)
        mine = {}
        for kind, part, elements in self.parts("Alignment", ours):
            mine.setdefault(kind, []).append((part, elements))
        for kind, part, elements in self.parts("Alignment", node):
            self.expected[source.label] += 1
            where = f"on alignment '{name}'"
            if kind in ("ProfAlign", "ProfSurf"):
                stations = [s for e in elements for s in _profile_stations(e)]
                if stations and math.isfinite(end) and not any(local_name(n.tag) == "StaEquation" for n in ours):
                    if min(stations) < start - self.tolerance.length or max(stations) > end + self.tolerance.length:
                        raise CombineError(f"{_label(kind)} '{part}' from {source.label} runs from station {min(stations):.3f} to "
                                           f"{max(stations):.3f}, outside alignment '{name}' ({start:.3f} to {end:.3f}). Nothing was written.")
            present = mine.get(kind, [])
            existing = next((e for p, e in present if p == part), None) if part or kind in ("CrossSects", "Superelevation") else None
            if existing is None and not part:
                existing = next((e for _p, e in present if len(e) == len(elements) and all(
                    compare_elements(a, b, self.tolerance)[0] == SAME for a, b in zip(e, elements))), None)
            if existing is None:
                self.attach(ours, kind, elements)
                if kind == "ProfAlign":
                    self.design_profiles.setdefault(name, {})[part or NO_NAME] = source.label
                self.record(source, kind, part, KEPT, detail=f"added {where}")
                continue
            if kind == "CrossSects":
                self.join_sections(ours, existing[0], elements[0], source, where)
                continue
            results = [compare_elements(a, b, self.tolerance) for a, b in zip(existing, elements)]
            same = len(existing) == len(elements) and all(r[0] == SAME for r in results)
            other = self.part_origin(name, kind, part)
            if same:
                self.record(source, kind, part, SKIPPED, detail=f"identical {where} from {other}")
                continue
            detail = next((r[1] for r in results if r[0] != SAME), f"{len(existing)} parts against {len(elements)}")
            within = len(existing) == len(elements) and all(r[0] != DIFFERENT for r in results)
            keep_ours, keep_theirs = f"keep: {other}", f"keep: {source.label}"
            both = (KEEP_BOTH,) if kind in ("ProfAlign", "ProfSurf") else ()
            decision = self.ask(kind, f"{name} / {part}" if part else name, (other, source.label),
                                self.finding(WITHIN if within else DIFFERENT, detail, existing[0], elements[0]),
                                both + (keep_ours, keep_theirs), keep_ours if within and other == self.base.label else "")
            if decision == keep_ours or (decision is None and not both):
                self.record(source, kind, part, DROPPED, detail=f"{where}; the one from {other} was chosen")
            elif decision == keep_theirs:
                self.detach(ours, existing)
                self.attach(ours, kind, elements)
                self.replaced_part(other, kind, part, source, name)
                if kind == "ProfAlign":
                    self.design_profiles[name][part or NO_NAME] = source.label
                self.record(source, kind, part, KEPT, detail=f"{where}; chosen over the one from {other}")
            else:
                new, n = f"{part} [{source.label}]", 2
                while any(new == p for p, _e in present):
                    new, n = f"{part} [{source.label}] ({n})", n + 1
                for element in elements:
                    element.set("name", new)
                self.attach(ours, kind, elements)
                if kind == "ProfAlign":
                    self.design_profiles.setdefault(name, {})[new] = source.label
                self.record(source, kind, part, RENAMED, new, where)

    def part_origin(self, alignment, kind, part):
        """The file a profile or section set of the output came from, by the report's own lines."""
        for line in reversed(self.result.objects):
            if line["kind"] == _label(kind) and (line["new_name"] or line["name"]) == (part or NO_NAME) and line["action"] in (KEPT, RENAMED) \
                    and f"alignment '{alignment}'" in line["detail"]:
                return line["file"]
        return self.origin[id(self.registry["Alignment"][alignment])]

    def replaced_part(self, label, kind, part, source, alignment):
        for line in self.result.objects:
            if line["file"] == label and line["kind"] == _label(kind) and (line["new_name"] or line["name"]) == (part or NO_NAME) \
                    and line["action"] in (KEPT, RENAMED) and f"alignment '{alignment}'" in line["detail"]:
                line.update(action=REPLACED, detail=f"on alignment '{alignment}'; the one from {source.label} was chosen")

    def attach(self, alignment, kind, elements):
        if kind in ("ProfAlign", "ProfSurf") or kind.startswith("Profile/"):
            parent = child(alignment, "Profile")
            if parent is None:
                shell = ET.Element(alignment.tag.rsplit("}", 1)[0] + "}Profile" if alignment.tag.startswith("{") else "Profile",
                                   {"name": alignment.get("name") or ""})
                self.insert_part(alignment, shell)
                parent = child(alignment, "Profile")
            for element in elements:
                adopt_namespace(element, self.root)
                feature = next((i for i, n in enumerate(parent) if local_name(n.tag) == "Feature"), len(parent))
                parent.insert(feature, element)
        else:
            for element in elements:
                self.insert_part(alignment, element)

    @staticmethod
    def detach(alignment, elements):
        for parent in alignment.iter():
            for element in elements:
                for item in list(parent):
                    if item is element:
                        parent.remove(item)

    def join_sections(self, alignment, ours, theirs, source, where):
        """Two sets of cross-sections are never interleaved."""
        def made(node):
            return local_name(node.tag) == "CrossSectSurf" and bool(metadata(node))

        def original(container):
            stripped = deepcopy(container)
            for section in list(stripped):
                for item in [n for n in section if made(n)]:
                    section.remove(item)
                if local_name(section.tag) == "CrossSect" and not any(local_name(n.tag) in ("CrossSectSurf", "DesignCrossSectSurf") for n in section):
                    stripped.remove(section)
            return stripped

        name = alignment.get("name")
        other = self.part_origin(name, "CrossSects", "")
        found, detail = compare_elements(ours, theirs, self.tolerance)
        if found == SAME:
            return self.record(source, "CrossSects", "", SKIPPED, detail=f"identical {where} from {other}")
        generated = [any(made(n) for n in c.iter()) for c in (ours, theirs)]
        if any(generated) and compare_elements(original(ours), original(theirs), self.tolerance)[0] == SAME:
            if generated[1] and not generated[0]:        # the other file is this one, prepared: it holds these and more
                self.detach(alignment, [ours])
                self.attach(alignment, "CrossSects", [theirs])
                self.replaced_part(other, "CrossSects", "", source, name)
                for line in self.result.objects:
                    if line["file"] == other and line["kind"] == _label("CrossSects") and line["action"] == REPLACED:
                        line.update(action=SKIPPED, detail=f"{where}; contained in the sections prepared from them in {source.label}")
                return self.record(source, "CrossSects", "", KEPT, detail=f"{where}; the same sections with generated terrain")
            return self.record(source, "CrossSects", "", SKIPPED, detail=f"{where}; contained in the sections from {other}")
        keep_ours, keep_theirs = f"keep: {other}", f"keep: {source.label}"
        decision = self.ask("CrossSects", name, (other, source.label), "Two sets of cross-sections for one alignment; they are never mixed "
                            f"({detail})", (keep_ours, keep_theirs))
        if decision == keep_theirs:
            self.detach(alignment, [ours])
            self.attach(alignment, "CrossSects", [theirs])
            self.replaced_part(other, "CrossSects", "", source, name)
            return self.record(source, "CrossSects", "", KEPT, detail=f"{where}; chosen over the ones from {other}")
        self.record(source, "CrossSects", "", DROPPED, detail=f"{where}; the ones from {other} were chosen")

    def governing_profiles(self):
        """Design profiles from several files on one alignment: readers take the first, so the user says which."""
        for name, profiles in self.design_profiles.items():
            files = {label for label in profiles.values()}
            if any(c["kind"] == _label("ProfAlign") and c["name"].startswith(f"{name} / ") for c in self.result.pending):
                continue                                  # which profiles there are is itself undecided
            if len(profiles) < 2 or len(files) < 2 or name not in self.registry["Alignment"]:
                continue
            decision = self.ask("Governing design profile", name, files, "This alignment now has design profiles from several files: "
                                + "; ".join(f"'{p}' from {f}" for p, f in profiles.items())
                                + ". Most programs use the first one; say which one governs", sorted(profiles))
            if decision is not None:
                parent = child(self.registry["Alignment"][name], "Profile")
                chosen = next(n for n in parent if local_name(n.tag) == "ProfAlign" and (n.get("name") or NO_NAME) == decision)
                first = next(i for i, n in enumerate(parent) if local_name(n.tag) == "ProfAlign")
                parent.remove(chosen)
                parent.insert(first, chosen)
                self.note("Governing design profile", f"'{decision}' is written first on alignment '{name}' (your choice).")

    def generated_data(self):
        """Profiles and sections our Prepare tool sampled stay only with the surface they were sampled from."""
        marked = [(parent, node) for parent in self.root.iter() for node in parent
                  if local_name(node.tag) in ("ProfSurf", "CrossSectSurf") and metadata(node).get("digest")]
        if not marked:
            return
        digests = {self.visible_digest(n) for n in self.registry["Surface"].values()} - {None}
        stale = [(parent, node) for parent, node in marked if metadata(node).get("digest") not in digests]
        names = {}
        for parent, node in stale:
            parent.remove(node)
            names[(local_name(node.tag), node.get("name"))] = names.get((local_name(node.tag), node.get("name")), 0) + 1
        for container in list(descendants(self.root, "CrossSects")):          # stations that held nothing else
            for section in list(container):
                if any(section is parent for parent, _n in stale) and not any(
                        local_name(n.tag) in ("CrossSectSurf", "DesignCrossSectSurf") for n in section):
                    container.remove(section)
        for (kind, name), number in names.items():
            self.note("Generated data", f"{number} {'terrain profile(s)' if kind == 'ProfSurf' else 'terrain section(s)'} '{name}' made by Prepare "
                      "LandXML were left out: the surface they were sampled from is not among these files, or has changed. Run Prepare LandXML again.")
            for line in self.result.objects:
                if kind == "ProfSurf" and line["kind"] == _label(kind) and (line["new_name"] or line["name"]) == name and line["action"] in (KEPT, RENAMED):
                    line.update(action=REFUSED, detail="generated from a surface that is not here or has changed")
        kept = len(marked) - len(stale)
        if kept:
            self.note("Generated data", f"{kept} profile(s) and section surface(s) made by Prepare LandXML are kept: their source surface is here unchanged.")

    # -------------------------------------------------------------- facts across files
    def cross_notes(self):
        surfaces = [n for n in self.registry["Surface"].values() if id(n) in self.surfaces and self.tin(n) is not None and len(self.tin(n)[1])]
        for i, a in enumerate(surfaces):
            for b in surfaces[i + 1:]:
                self.check_cancel()
                if self.origin[id(a)] == self.origin[id(b)]:
                    continue
                stats = overlap(self.tin(a), self.tin(b))
                if stats and stats["largest"] > 0:
                    unit = METRES[self.result.frame.vertical]
                    self.note("Overlapping surfaces", f"'{a.get('name')}' ({self.origin[id(a)]}) and '{b.get('name')}' ({self.origin[id(b)]}): level of the second "
                              f"above the first at {stats['points']:,} points: median {stats['median'] * unit:+.3f} m, 95th percentile of the "
                              f"difference {stats['p95'] * unit:.3f} m, largest {stats['largest'] * unit:.3f} m. They stay separate surfaces."
                              + (" A nearly constant difference can mean different vertical datums or a level shift."
                                 if stats["constant"] and abs(stats["median"]) * unit > 0.05 else ""))
        self.joints()

    def joints(self):
        lines = {}
        for source in self.used:
            if next(descendants(source.document.root, "Alignment"), None) is None:
                continue
            for record in read_alignments(source.path, 5.0 / self.metres, cancel=self.cancel)[0]:
                lines.setdefault(source.label, []).append(record)
        placed = {(o["file"], o["name"]) for o in self.result.objects if o["kind"] == "Alignment" and o["action"] in (KEPT, RENAMED)}
        found = [(label, r) for label, records in lines.items() for r in records if (label, r["name"]) in placed]
        for i, (label_a, a) in enumerate(found):
            for label_b, b in found[i + 1:]:
                if label_a == label_b:
                    continue
                pa, pb = np.asarray(a["points"], float), np.asarray(b["points"], float)
                shared = _shared_length(pa, pb, 1.0 / self.metres) * self.metres
                if shared > 20:
                    self.note("Overlapping alignments", f"'{a['name']}' ({label_a}) and '{b['name']}' ({label_b}) run within 1 m of each other for about "
                              f"{shared:,.0f} m. Both are kept.")
                    continue
                text = joint(a, b, self.metres)
                if text:
                    self.note("Joint", f"'{a['name']}' ({label_a}) and '{b['name']}' ({label_b}): {text}. They stay separate alignments.")

    def references(self):
        now = _broken(self.root)
        new = sorted(now - self.broken_inputs)
        if new and not self.result.pending:
            raise CombineError("The combined file would refer to objects that are not in it: "
                               + ", ".join(f"{attribute} '{name}'" for attribute, name in new) + ". Nothing was written.")
        for attribute, name in sorted(now & self.broken_inputs):
            self.note("Reference", f"{attribute} '{name}' names an object that is in none of the files; it was already missing in an input.")
        dropped = {(o["kind"], o["name"]) for o in self.result.objects if o["action"] in (DROPPED, REPLACED)}
        for attribute, kind, node, key in _references(self.root):
            for name in _tokens(node.get(key), self.registry.get(kind, {})) if attribute in LISTS else [node.get(key)]:
                if (_label(kind), name) in dropped:
                    self.note("Reference", f"{local_name(node.tag)} '{node.get('name') or ''}' refers to {_label(kind).lower()} '{name}', for which you "
                              "chose one of two versions. Check that it is the version this object was designed with.")


def overlap(a, b, most=4000):
    """Level statistics where two TINs overlap, sampled at the second one's points and triangle centres; None without overlap."""
    points = np.vstack([b[0], b[0][b[1]].mean(axis=1)])
    low, high = a[0][:, :2].min(axis=0), a[0][:, :2].max(axis=0)
    points = points[np.all((points[:, :2] >= low) & (points[:, :2] <= high), axis=1)]
    if len(points) > most:
        points = points[np.linspace(0, len(points) - 1, most).astype(int)]
    if not len(points):
        return None
    difference = points[:, 2] - TinIndex(*a).sample(points)
    difference = difference[np.isfinite(difference)]
    if len(difference) < 3:
        return None
    size = np.abs(difference)
    return {"points": len(difference), "median": float(np.median(difference)), "p95": float(np.percentile(size, 95)), "largest": float(size.max()),
            "constant": bool(np.std(difference) < 0.1 * max(abs(np.median(difference)), 1e-9))}


def _shared_length(a, b, reach):
    """Length of polyline ``a`` that lies within ``reach`` of polyline ``b`` (straight chords)."""
    if (a.min(axis=0) > b.max(axis=0) + reach).any() or (b.min(axis=0) > a.max(axis=0) + reach).any():
        return 0.0
    steps = np.hypot(*np.diff(a, axis=0)[:, :2].T)
    middle = (a[1:, :2] + a[:-1, :2]) / 2
    p, d = b[:-1, :2], np.diff(b[:, :2], axis=0)
    size = np.maximum((d ** 2).sum(axis=1), 1e-12)
    near = np.zeros(len(middle), bool)
    for start in range(0, len(middle), 500):
        block = middle[start:start + 500, None, :] - p[None]
        t = np.clip((block * d).sum(axis=2) / size, 0, 1)
        near[start:start + 500] = np.hypot(*np.moveaxis(block - t[..., None] * d, 2, 0)).min(axis=1) <= reach
    return float(steps[near].sum())


def joint(a, b, metres):
    """How two alignments meet end to end, or ''."""
    pa, pb = np.asarray(a["points"], float), np.asarray(b["points"], float)
    ends = [(float(np.hypot(*(pa[i][:2] - pb[j][:2]))), i, j) for i in (0, -1) for j in (0, -1)]
    gap, i, j = min(ends)
    if gap * metres > JOIN_REACH_M:
        return ""

    def heading(points, end):
        step = points[1] - points[0] if end == 0 else points[-1] - points[-2]
        return math.degrees(math.atan2(step[1], step[0]))

    turn = heading(pb, j) - heading(pa, i) + (180 if i == j else 0)      # both starting or both ending here: opposite directions
    turn = (turn + 180) % 360 - 180

    def station(record, end):
        try:
            return float(record["sta_start"]) + (0 if end == 0 else record["vertex_distances"][-1])
        except (TypeError, ValueError):
            return None

    sa, sb = station(a, i), station(b, j)
    text = f"they meet with a gap of {gap * metres:.3f} m and a bearing difference of {abs(turn):.4f}°"
    if sa is not None and sb is not None:
        text += f"; stations {sa:,.3f} and {sb:,.3f} (difference {abs(sa - sb):,.3f})"
    return text + ("; one of them runs the other way" if i == j else "")


# ------------------------------------------------------------------ decisions, reports and the output

def read_decisions(path, sources):
    """{conflict id: decision}. Answers that involve a file whose content has changed are asked again."""
    if not path:
        return {}, []
    try:
        with open(path, encoding="utf-8-sig") as stream:
            data = json.load(stream)
        inputs = {item["file"]: item["sha256"] for item in data["inputs"]}
        conflicts = data["conflicts"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise CombineError(f"'{os.path.basename(path)}' is not a decisions file of this tool: {exc}") from exc
    now = {s.label: s.checksum for s in sources}
    changed = [label for label, checksum in now.items() if label in inputs and inputs[label] != checksum]
    out = {}
    for conflict in conflicts:
        if conflict.get("decision") not in (None, "") and all(inputs.get(label) == now.get(label) for label in conflict.get("files", [])):
            out[conflict["id"]] = conflict["decision"]
    return out, changed


def write_decisions(path, result):
    data = {"about": "Combine LandXML: write one of the listed choices, exactly as spelled, as each conflict's decision and run the tool again "
                     "with this file.",
            "inputs": [{"file": s.label, "path": s.path, "sha256": s.checksum} for s in result.sources],
            "conflicts": result.conflicts}
    with open(path, "w", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False)
        stream.write("\n")


def write_objects_csv(path, result):
    with open(path, "w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow(["file", "kind", "name", "action", "new_name", "detail"])
        for item in result.objects:
            writer.writerow([item[k] for k in ("file", "kind", "name", "action", "new_name", "detail")])


def report_html(result, output=""):
    from .reports import _cards, _document, _table

    frame, pending = result.frame, result.pending
    body = []
    if result.combined:
        body.append(f"<p>The files were combined into <b>{html.escape(os.path.basename(output))}</b>.</p>")
    elif frame.having(STOP) or frame.having(ASK):
        body.append("<p><b>Nothing was combined.</b> The reference frame check below has to pass first.</p>")
    elif pending:
        body.append(f"<p><b>Nothing was combined yet.</b> {len(pending)} conflict(s) need your decision. Write one of the choices into the "
                    "decisions file for each, and run the tool again with it.</p>")
    else:
        body.append("<p>Check only: nothing was written.</p>")
    if result.objects:
        body.append(_cards([(title, str(result.count(action))) for title, action in (
            ("Kept", KEPT), ("Renamed", RENAMED), ("Already there", SKIPPED), ("Replaced", REPLACED), ("Left out", DROPPED), ("Refused", REFUSED))]))
    body.append("<h2>Input files</h2>")
    body.append(_table(["File", "Exporter", "Path", "SHA-256"], [
        [s.label + (" (base)" if i == 0 else ""), f"same as {s.same_as}" if s.same_as else s.document.vendor, s.path, s.checksum[:16] + "…"]
        for i, s in enumerate(result.sources)]))
    body.append("<h2>One reference frame?</h2>")
    body.append(_table(["Check", "Result", "Finding"], [list(row) for row in frame.checks]))
    if result.conflicts:
        body.append("<h2>Conflicts and decisions</h2>")
        body.append(_table(["Kind", "Name", "Files", "Finding", "Choices", "Decision"], [
            [c["kind"], c["name"], ", ".join(c["files"]), c["finding"], "; ".join(c["choices"]) + (f" (suggested: {c['suggested']})" if c["suggested"] else ""),
             c["decision"] or "not decided"] for c in result.conflicts]))
    if result.notes:
        body.append("<h2>Notes</h2>")
        body.append(_table(["Topic", "Note"], [list(n) for n in result.notes]))
    if result.objects:
        body.append("<h2>Every object</h2>")
        if pending:
            body.append("<p>Provisional: it shows both versions kept where a decision is missing.</p>")
        points = [o for o in result.objects if o["kind"] == _label("CgPoint") and o["action"] in (KEPT, SKIPPED)]
        rows = [o for o in result.objects if o not in points] if len(points) > 200 else result.objects
        if len(points) > 200:
            body.append(f"<p>{len(points):,} points kept or already there are listed in the CSV only.</p>")
        body.append(_table(["File", "Kind", "Name", "What happened", "New name", "Detail"],
                           [[o[k] for k in ("file", "kind", "name", "action", "new_name", "detail")] for o in rows]))
    unit = UNIT_LABELS.get(frame.horizontal)
    return _document("LandXML combination", "".join(body), meta=[("Files", str(len(result.sources)))] + ([("Units", unit)] if unit else []))


def _verify(path, combiner):
    """Reopen the written file: every object there once, every name unique, no new broken reference."""
    root = load_document(path).root
    for kind in UNIQUE:
        names = [n.get("name") for n in descendants(root, kind) if n.get("name")]
        if kind == "Surface":
            names = [n.get("name") for c in descendants(root, "Surfaces") for n in c if local_name(n.tag) == "Surface" and n.get("name")]
        if len(names) != len(set(names)) or set(names) != {k for k in combiner.registry[kind] if k}:
            raise RuntimeError(f"The combined file failed its own check: {_label(kind).lower()} names do not match. Nothing was written.")
    if _broken(root) - combiner.broken_inputs:
        raise RuntimeError("The combined file failed its own check: a reference is broken. Nothing was written.")


def combine(paths, output="", horizontal=None, vertical=None, confirmed=False, extents_confirmed=False, decisions="",
            check_only=False, log=lambda text: None, cancel=lambda: False, resolve_crs=None):
    """Check and combine ``paths`` (the first is the base file). Returns a :class:`Result`.

    The result says whether anything was written (``combined``). It is not when the frame check stops
    or needs an answer, when conflicts wait for a decision, or with ``check_only``. Files that cannot be
    combined at all raise :class:`CombineError`."""
    if len(paths) < 2:
        raise CombineError("Choose at least two LandXML files.")
    if not check_only and not output:
        raise CombineError("Choose the combined LandXML output file.")
    for path in paths:
        if output and (os.path.normcase(os.path.realpath(path)) == os.path.normcase(os.path.realpath(output))
                       or (os.path.exists(output) and os.path.exists(path) and os.path.samefile(path, output))):
            raise CombineError("The output must be a new file, different from every input.")
    sources = open_sources(paths)
    frame = check_frame(sources, horizontal, vertical, confirmed, extents_confirmed, resolve_crs)
    if frame.having(STOP) or frame.having(ASK):
        return Result(sources, frame)
    answers, changed = read_decisions(decisions, sources)
    combiner = _Combiner(sources, frame, answers, log, cancel)
    result = combiner.run()
    for label in changed:
        result.notes.append(("Decisions", f"{label} has changed since the decisions were made; its conflicts are asked again."))
    lines = {label: sum(1 for o in result.objects if o["file"] == label) for label in combiner.expected}
    if lines != combiner.expected:
        raise RuntimeError(f"Internal check failed: objects read and objects reported differ ({combiner.expected} against {lines}).")
    if result.pending or check_only:
        return result
    root = combiner.root
    write_units(root, frame.horizontal, frame.vertical)
    origin = "; ".join(f"{s.label} (SHA-256 {s.checksum})" for s in sources)
    root.insert(0, ET.Comment(" Combined by LandXML Road & Terrain GIS Tools from: " + re.sub("-{2,}", "-", origin) + " "))
    if root.tag.startswith("{"):
        ET.register_namespace("", root.tag[1:].split("}")[0])
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=os.path.dirname(os.path.abspath(output)), suffix=".xml", delete=False) as stream:
            temporary = stream.name
            write_tree(root, stream)
        _verify(temporary, combiner)
        if cancel():
            raise RuntimeError("Combining cancelled; nothing was written.")
        os.replace(temporary, output)
        temporary = None
    finally:
        if temporary is not None:
            os.unlink(temporary)
    result.combined = True
    return result
