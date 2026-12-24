"""Combine LandXML, gate 1: do the files share one reference frame? (no QGIS)

Nothing is converted and nothing is guessed. A value a file does not declare has to be stated or
confirmed by the user, and the report says so. A disagreement stops the run; the text may name what
the mismatch looks like, as a hint only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import math
import os
import re

from .common import child, descendants, local_name
from .parser import _bounds, load_document
from .xml_io import UNITS, read_tree

METRES = {"meter": 1.0, "foot": 0.3048, "usSurveyFoot": 1200.0 / 3937.0}
UNIT_LABELS = {"meter": "metres", "foot": "international feet", "usSurveyFoot": "US survey feet"}
# Attributes of the Units declaration that change the meaning of stored numbers. The combined file
# can hold one declaration only, so all inputs have to agree on them.
OTHER_UNITS = ("areaUnit", "volumeUnit", "diameterUnit", "widthUnit", "heightUnit", "velocityUnit", "flowUnit",
               "angularUnit", "directionUnit", "latLongAngularUnit")
ARC_1960 = {"4210", "21035", "21036", "21037", "21095", "21096", "21097"}
WGS84_UTM = {str(32600 + z) for z in range(1, 61)} | {str(32700 + z) for z in range(1, 61)}
_LOCAL = re.compile(r"\b(local|assumed|ground|arbitrary|site grid)\b", re.I)
STOP, ASK, WARN, OK = "stop", "needs your answer", "warning", "ok"


class CombineError(ValueError):
    """The files cannot be combined as they are; the message says why."""


@dataclass
class Source:
    path: str
    label: str
    checksum: str
    document: object = None
    root: object = None                 # editable tree (TIN blocks stay on disk)
    extent: tuple | None = None         # (min, min, max, max) of the two plan coordinates as stored
    levels: tuple | None = None
    same_as: str | None = None          # label of the file this one repeats byte for byte


@dataclass
class Frame:
    horizontal: str | None = None
    vertical: str | None = None
    checks: list = field(default_factory=list)      # (check, status, message)

    def add(self, check, status, message):
        self.checks.append((check, status, message))

    def having(self, status):
        return [f"{check}: {message}" for check, found, message in self.checks if found == status]


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while chunk := stream.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _labels(paths):
    stems = [os.path.splitext(os.path.basename(p))[0].strip() or "file" for p in paths]
    labels = []
    for i, (path, stem) in enumerate(zip(paths, stems)):
        if [s.casefold() for s in stems].count(stem.casefold()) > 1:
            stem = f"{os.path.basename(os.path.dirname(os.path.abspath(path)))} {stem}".strip()
        base, n = stem, 2
        while stem.casefold() in {x.casefold() for x in labels}:
            stem, n = f"{base} ({n})", n + 1
        labels.append(stem)
    return labels


def _plan_extent(root, path):
    extent, levels = _bounds(root, path)
    xs, ys = ([extent[0], extent[2]], [extent[1], extent[3]]) if extent else ([], [])
    for node in descendants(root, "CgPoint"):
        parts = (node.text or "").split()
        try:
            values = [float(v) for v in parts]
        except ValueError:
            continue
        if len(values) >= 2 and all(math.isfinite(v) for v in values):
            xs.append(values[0])
            ys.append(values[1])
    return ((min(xs), min(ys), max(xs), max(ys)) if xs else None), levels


def open_sources(paths):
    """The input files, read and fingerprinted. A file given twice is read once."""
    sources, seen = [], {}
    for path, label in zip(paths, _labels(paths)):
        if not os.path.isfile(path):
            raise CombineError(f"'{path}' was not found.")
        source = Source(path, label, sha256(path))
        sources.append(source)
        if source.checksum in seen:
            source.same_as = seen[source.checksum]
            continue
        seen[source.checksum] = label
        try:
            source.document = load_document(path)
            if local_name(source.document.root.tag) != "LandXML":
                raise ValueError("its root element is not LandXML")
            source.root = read_tree(path)
        except (OSError, SyntaxError, ValueError) as exc:
            raise CombineError(f"'{os.path.basename(path)}' cannot be read as LandXML: {exc}. Nothing was written.") from exc
        source.extent, source.levels = _plan_extent(source.document.root, path)
    return sources


# ------------------------------------------------------------------ what a mismatch looks like

NEAR_M = 100.0               # files further apart than this need the user's confirmation


def _gap(a, b):
    dx = max(a[0] - b[2], b[0] - a[2], 0.0)
    dy = max(a[1] - b[3], b[1] - a[3], 0.0)
    return math.hypot(dx, dy)


def _swapped(extent):
    return extent[1], extent[0], extent[3], extent[2]


def extent_hint(a, b):
    """What the two extents' disagreement usually means, or ''. Never used to change anything."""
    centre_a = ((a[0] + a[2]) / 2, (a[1] + a[3]) / 2)
    centre_b = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
    ratios = [q / p for p, q in zip(centre_a, centre_b) if p and q]
    if len(ratios) == 2:
        for factor in (3.28084, 1 / 3.28084):
            if all(abs(r / factor - 1) < 0.002 for r in ratios):
                return "the coordinates differ by a factor of 3.28: metres against feet"
    size_a, size_b = max(map(abs, a)), max(map(abs, b))
    if min(size_a, size_b) < 100_000 < 500_000 < max(size_a, size_b):
        return "one file has small coordinates and the other full map coordinates: a local or ground grid against a map grid"
    for north, east in ((0, 1), (1, 0)):
        overlap = a[north] <= b[north + 2] and b[north] <= a[north + 2]
        apart = abs(centre_a[east] - centre_b[east])
        if overlap and 300_000 < apart < 900_000:
            return "the same northing but eastings several hundred kilometres apart: neighbouring UTM zones"
    return ""


def shift_hint(first, second):
    """A hint for a constant plan shift (metres) between two versions of the same object, or ''."""
    size = math.hypot(first, second)
    if 280 <= size <= 340:
        return ("the shift is about 300 m, as between Arc 1960 and WGS 84 UTM coordinates in East Africa; "
                "check the datum of both files")
    return ""


# ------------------------------------------------------------------ the checks

def _names(sources):
    return ", ".join(s.label for s in sources)


def _unit_check(frame, title, attribute, sources, stated):
    declared = {}
    for source in sources:
        raw = getattr(source.document, attribute)
        unit = UNITS.get(raw.lower()) if raw else None
        if raw and unit is None:
            frame.add(title, STOP, f"{source.label} uses '{raw}', which is not supported")
            return None
        declared[source.label] = unit
    known = {u for u in declared.values() if u}
    missing = [s for s in sources if declared[s.label] is None]
    if len(known) > 1 or (stated and known - {stated}):
        parts = [f"{label}: {UNIT_LABELS[u]}" for label, u in declared.items() if u]
        if stated:
            parts.append(f"stated by user: {UNIT_LABELS[stated]}")
        hint = ". International and US survey feet are different units" if {"foot", "usSurveyFoot"} <= (known | {stated}) else ""
        frame.add(title, STOP, "the files disagree (" + "; ".join(parts) + ")" + hint)
        return None
    if missing and not stated:
        frame.add(title, ASK, f"not declared in {_names(missing)}; state it")
        return None
    unit = stated or next(iter(known))
    if missing:
        frame.add(title, OK, f"{UNIT_LABELS[unit]}, stated by user for {_names(missing)}")
    else:
        frame.add(title, OK, f"{UNIT_LABELS[unit]} in every file")
    return unit


def _declared_units(source):
    units = child(source.root, "Units")
    node = None if units is None else next((n for n in units if local_name(n.tag) in ("Metric", "Imperial")), None)
    return {} if node is None else dict(node.attrib)


def _value_check(frame, title, values, confirmed, hint=lambda known: "", what="declared"):
    """values: {label: text or None}. Equal ignoring case; missing ones need the confirmation."""
    known = {}
    for label, value in values.items():
        if value:
            known.setdefault(value.strip().casefold(), []).append((label, value.strip()))
    if len(known) > 1:
        text = "; ".join(f"{', '.join(label for label, _v in group)}: {group[0][1]}" for group in known.values())
        note = hint({group[0][1] for group in known.values()})
        frame.add(title, STOP, f"the files disagree ({text})" + (f". This looks like {note}" if note else ""))
        return
    missing = [label for label, value in values.items() if not value]
    agreed = next(iter(known.values()))[0][1] if known else None
    if not missing:
        frame.add(title, OK, f"{agreed} in every file")
    elif confirmed:
        frame.add(title, OK, f"{agreed or 'not declared'}; confirmed by user for {', '.join(missing)}")
    else:
        frame.add(title, ASK, f"not {what} in {', '.join(missing)}; confirm that all files share it")


def _crs_hint(known):
    codes = {k.upper().replace("EPSG:", "").strip() for k in known}
    if codes & ARC_1960 and codes & WGS84_UTM:
        return ("Arc 1960 against WGS 84: about 300 m apart in East Africa, so the files still overlap on the map. "
                "Transform one of them with a survey-approved transformation first")
    if len(codes & WGS84_UTM) > 1:
        return "different UTM zones"
    return ""


def check_frame(sources, horizontal=None, vertical=None, confirmed=False, extents_confirmed=False, resolve_crs=None):
    """All of gate 1. ``horizontal`` / ``vertical`` are units stated by the user for files that declare none;
    ``confirmed`` covers what LandXML cannot declare or a file leaves out. ``resolve_crs(code, name)`` may
    turn a coordinate system's name into a code."""
    used = [s for s in sources if s.same_as is None]
    base = used[0]
    frame = Frame()

    # version: the output is written in the base file's version
    versions = {s.label: (s.root.get("version") or "").strip() for s in used}
    known = {v for v in versions.values() if v}
    if len(known) <= 1:
        frame.add("LandXML version", OK, f"{next(iter(known), 'not declared')} in every file" if known else "not declared")
    else:
        newer = [label for label, v in versions.items() if v > versions[base.label]]
        listing = "; ".join(f"{label}: {v or 'not declared'}" for label, v in versions.items())
        if newer:
            frame.add("LandXML version", STOP, f"{listing}. The output takes the base file's version, and an older version may lack "
                      f"elements of a newer one; choose {newer[0]} as the base file")
        else:
            frame.add("LandXML version", WARN, f"{listing}. The output is written as {versions[base.label] or 'the base file'}")

    frame.horizontal = _unit_check(frame, "Horizontal unit", "horizontal_unit", used, horizontal)
    frame.vertical = _unit_check(frame, "Vertical unit", "vertical_unit", used, vertical)
    declared = {s.label: _declared_units(s) for s in used}
    differing, partial = [], []
    for name in OTHER_UNITS:
        found = {label: d[name].strip() for label, d in declared.items() if (d.get(name) or "").strip()}
        if len({v.casefold() for v in found.values()}) > 1:
            differing.append(f"{name} (" + "; ".join(f"{k}: {v}" for k, v in found.items()) + ")")
        elif found and len(found) < len(used):
            partial.append(name)
    if differing:
        frame.add("Other units", STOP, "the files disagree on " + ", ".join(differing)
                  + ". A LandXML file holds one declaration, and numbers would change meaning")
    elif partial and not confirmed:
        frame.add("Other units", ASK, f"{', '.join(partial)} not declared in every file; confirm that all files share them")
    else:
        frame.add("Other units", OK, f"{', '.join(partial)} declared in some files, confirmed by user" if partial else "agree")

    systems = {s.label: child(s.root, "CoordinateSystem") for s in used}

    def identity(node):
        if node is None:
            return None
        code, name = (node.get("epsgCode") or "").strip(), (node.get("name") or node.get("desc") or "").strip()
        resolved = resolve_crs(code, name) if resolve_crs else None
        return resolved or (f"EPSG:{code}" if code else name or None)

    identities = {label: identity(node) for label, node in systems.items()}
    codes = {v for v in identities.values() if v and v.upper().startswith("EPSG:")}
    names = {v for v in identities.values() if v and v not in codes}
    if len(codes) == 1 and names:
        # a code in one file and a name nobody can resolve in another: not comparable, so the user confirms
        frame.add("Coordinate system", OK if confirmed else ASK,
                  f"{next(iter(codes))} and the name(s) {', '.join(sorted(names))} cannot be compared; "
                  + ("confirmed by user" if confirmed else "confirm that they are the same system"))
    else:
        _value_check(frame, "Coordinate system", identities, confirmed, _crs_hint)
    _value_check(frame, "Horizontal datum", {k: None if n is None else n.get("horizontalDatum") for k, n in systems.items()}, confirmed)
    _value_check(frame, "Vertical datum", {k: None if n is None else n.get("verticalDatum") or n.get("verticalDatumName")
                                           for k, n in systems.items()}, confirmed)

    marked = [label for label, node in systems.items() if node is not None and _LOCAL.search(
        " ".join(node.get(k) or "" for k in ("name", "desc", "horizontalCoordinateSystemName", "horizontalDatum")))]
    if marked and len(marked) < len(used):
        frame.add("Grid or ground coordinates", STOP, f"{', '.join(marked)} is marked local, assumed or ground; the other files are not")
    elif marked:
        frame.add("Grid or ground coordinates", OK if confirmed else ASK, "every file is marked local, assumed or ground; "
                  + ("confirmed by user to be the same grid" if confirmed else "confirm that it is the same grid"))
    else:
        frame.add("Grid or ground coordinates", OK, "no file is marked local, assumed or ground")
    for source in used:
        node = systems[source.label]
        if source.extent and node is not None and (node.get("epsgCode") or "") in ("4326", "4210") and max(map(abs, source.extent)) > 360:
            frame.add("Coordinate system", STOP, f"{source.label} declares a system in degrees but stores much larger numbers; "
                      "its declaration is wrong")

    # axis order: LandXML has no declaration for it
    placed = [s for s in used if s.extent]
    exchanged = [(a, b) for i, a in enumerate(placed) for b in placed[i + 1:]
                 if _gap(a.extent, b.extent) > 0 and _gap(a.extent, _swapped(b.extent)) == 0]
    if exchanged:
        a, b = exchanged[0]
        frame.add("Axis order", STOP, f"{a.label} and {b.label} overlap only when the two plan coordinates of one are exchanged: "
                  "one is northing first and the other easting first")
    elif confirmed or len(used) == 1:
        frame.add("Axis order", OK, "the same in every file, confirmed by user (LandXML cannot declare it)")
    else:
        frame.add("Axis order", ASK, "LandXML cannot declare it; confirm that every file writes the same coordinate first")

    unit = METRES.get(frame.horizontal, 1.0)
    groups = []                                          # files linked by gaps of up to NEAR_M
    for source in placed:
        linked = [g for g in groups if any(_gap(source.extent, o.extent) * unit <= NEAR_M for o in g)]
        groups = [g for g in groups if g not in linked] + [[o for g in linked for o in g] + [source]]
    far = []
    groups.sort(key=lambda g: min(placed.index(o) for o in g))
    for group in groups[1:]:
        gap, nearest, source = min(((_gap(a.extent, b.extent), a, b) for a in placed if a not in group for b in group), key=lambda item: item[0])
        hint = extent_hint(nearest.extent, source.extent)
        far.append(f"{_names(group)}: {gap * unit:,.0f} m from the nearest other file ({nearest.label})" + (f"; {hint}" if hint else ""))
    if far:
        frame.add("Extents", WARN if extents_confirmed else ASK, "; ".join(far)
                  + (". Confirmed by user" if extents_confirmed else ". Confirm that the files belong together"))
    else:
        frame.add("Extents", OK, f"no file is more than {NEAR_M:.0f} m from the others" if len(placed) > 1 else "nothing to compare")
    return frame
