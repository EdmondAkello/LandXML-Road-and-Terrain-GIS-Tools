"""Combine LandXML, gate 2: are two objects the same thing? (no QGIS)

Two elements are ``same`` when every number is equal, ``within`` when lengths, levels and stations
differ by at most 1 mm and directions by at most 1 arc-second, and ``different`` otherwise. Surfaces
are compared as triangles, whatever the order of their points.
"""

from __future__ import annotations

import math
import re

import numpy as np

from ..core import read_tin
from . import tin_stream
from .common import local_name
from .xml_io import MARKER, SOURCE_ATTRIBUTE

SAME, WITHIN, DIFFERENT = "same", "within tolerance", "different"
LENGTH_TOLERANCE_M = 0.001
IGNORED = {"oID", "timeStamp", "desc", tin_stream.SPAN_ATTRIBUTE, SOURCE_ATTRIBUTE}
_ANGLE = re.compile(r"^(dir\w*|delta|theta|azimuth|rotation\w*|\w*[aA]ngle)$")
_RATIO = re.compile(r"(slope|grade|ratio|volume|area|elev(Max|Min)$)", re.I)


class Tolerance:
    def __init__(self, metres_per_unit=1.0, angular_unit=""):
        self.length = LENGTH_TOLERANCE_M / metres_per_unit * (1 + 1e-6)
        text = (angular_unit or "").lower()
        # 1 arc-second in radians, in dd.mmss notation, or in decimal degrees
        self.angle = math.radians(1 / 3600) if "radian" in text else 1.01e-4 if "dd.mm" in text else 1.0001 / 3600

    def of(self, name, value):
        if name and _ANGLE.match(name):
            return self.angle
        if name and _RATIO.search(name):
            return 1e-6 * max(1.0, abs(value))
        return self.length


def _generated(node):
    return local_name(node.tag) == "Feature" and node.get("name") == MARKER


def _flat(element, skip):
    """(tag, attributes, text tokens) of every element below ``element``, in order."""
    out = []

    def visit(node, top):
        if not isinstance(node.tag, str) or _generated(node) or (not top and skip(node)):
            return
        attributes = {local_name(k): v for k, v in node.attrib.items() if local_name(k) not in IGNORED}
        if top:
            attributes.pop("name", None)
        span, source = node.get(tin_stream.SPAN_ATTRIBUTE), node.get(SOURCE_ATTRIBUTE)
        if span and source:                      # a TIN block left on disk
            start, end = (int(v) for v in span.split(":"))
            with open(source, "rb") as stream:
                stream.seek(start)
                text = [str(hash(stream.read(end - start)))]
        else:
            text = (node.text or "").split()
        out.append((local_name(node.tag), attributes, text))
        for item in node:
            visit(item, False)

    visit(element, True)
    return out


def compare_elements(a, b, tolerance, skip=lambda node: False):
    """-> (SAME / WITHIN / DIFFERENT, what differs first). The objects' own names are not compared."""
    left, right = _flat(a, skip), _flat(b, skip)
    if [t for t, _a, _x in left] != [t for t, _a, _x in right]:
        return DIFFERENT, f"{len(left)} elements against {len(right)}" if len(left) != len(right) else "their elements differ"
    result, detail = SAME, ""
    for (tag, attrs_a, text_a), (_tag, attrs_b, text_b) in zip(left, right):
        if len(text_a) != len(text_b):
            return DIFFERENT, f"{tag}: {len(text_a)} values against {len(text_b)}"
        pairs = [(k, attrs_a.get(k), attrs_b.get(k)) for k in sorted(set(attrs_a) | set(attrs_b))]
        pairs += [(None, p, q) for p, q in zip(text_a, text_b)]
        for name, p, q in pairs:
            if p == q:
                continue
            where = f"{tag} {name}" if name else tag
            try:
                x, y = float(p), float(q)
            except (TypeError, ValueError):
                return DIFFERENT, f"{where}: {p if p is not None else 'missing'} against {q if q is not None else 'missing'}"
            if x == y:
                continue
            if not abs(x - y) <= tolerance.of(name, x):
                return DIFFERENT, f"{where}: {p} against {q}"
            result, detail = WITHIN, f"{where}: {p} against {q}"
    return result, detail


def _plain(text):
    try:
        return float(text) + 0.0
    except ValueError:
        return text


def signature(element):
    """Equal for elements that compare_elements calls SAME."""
    return hash(tuple((tag, tuple(sorted((k, _plain(v)) for k, v in attributes.items())), tuple(_plain(t) for t in text))
                      for tag, attributes, text in _flat(element, lambda node: False)))


# ------------------------------------------------------------------ surfaces

def read_surface(source, index, hidden=True):
    """(vertices, faces) of the file's ``index``-th surface, or None for a surface without triangles."""
    try:
        vertices, faces, _info = read_tin(source.path, surface_index=index, include_invisible=hidden, document=source.document)
    except ValueError:
        return None
    return np.asarray(vertices, float), np.asarray(faces, np.int64)


def _canonical(tin):
    """The TIN with points in coordinate order and triangles as sorted point triples."""
    vertices, faces = tin
    points, index = np.unique(vertices, axis=0, return_inverse=True)
    triangles = np.unique(np.sort(index.reshape(-1)[faces], axis=1), axis=0)
    return points, triangles


def compare_surfaces(a, b, tin_a, tin_b, tolerance):
    """As compare_elements, for two Surface elements and their triangles."""
    def blocks(node):
        return local_name(node.tag) in ("Pnts", "Faces", "Contours", "Definition")

    if tin_a is None or tin_b is None:
        return compare_elements(a, b, tolerance)
    rest, detail = compare_elements(a, b, tolerance, blocks)
    if tin_a[0].shape == tin_b[0].shape and np.array_equal(tin_a[0], tin_b[0]) and np.array_equal(tin_a[1], tin_b[1]):
        found = SAME
    else:
        (pa, fa), (pb, fb) = _canonical(tin_a), _canonical(tin_b)
        if pa.shape == pb.shape and fa.shape == fb.shape and np.array_equal(pa, pb) and np.array_equal(fa, fb):
            found = SAME
        elif tin_a[0].shape == tin_b[0].shape and tin_a[1].shape == tin_b[1].shape and np.array_equal(tin_a[1], tin_b[1]):
            miss = float(np.abs(tin_a[0] - tin_b[0]).max()) if len(tin_a[0]) else 0.0
            found = WITHIN if miss <= tolerance.length else DIFFERENT
            detail = f"points differ by up to {miss:.4g}"
        else:
            return DIFFERENT, (f"{len(tin_a[0]):,} points and {len(tin_a[1]):,} triangles against "
                               f"{len(tin_b[0]):,} and {len(tin_b[1]):,}")
    if found == SAME and rest != SAME:
        return WITHIN, "the triangles are the same, but the source data or boundaries differ" + (f" ({detail})" if detail else "")
    return found, detail if found != SAME else ""


def plan_points(element):
    """Every plan coordinate pair written directly below an element, as stored."""
    points = []
    for node in element.iter():
        name = local_name(node.tag)
        if name in ("Start", "End", "Center", "PI", "CgPoint", "Location"):
            parts = (node.text or "").split()[:2]
        elif name in ("PntList2D", "PntList3D"):
            step = 2 if name == "PntList2D" else 3
            values = (node.text or "").split()
            if step == 2:                       # station and elevation, or a plan list: not told apart
                continue
            for i in range(0, len(values) - step + 1, step):
                points.append((float(values[i]), float(values[i + 1])))
            continue
        else:
            continue
        try:
            if len(parts) == 2:
                points.append((float(parts[0]), float(parts[1])))
        except ValueError:
            continue
    return points


def constant_shift(points_a, points_b, spread):
    """(first, second) when every point is moved by the same plan shift, else None."""
    if not len(points_a) or len(points_a) != len(points_b):
        return None
    difference = np.asarray(points_b, float)[:, :2] - np.asarray(points_a, float)[:, :2]
    mean = difference.mean(axis=0)
    if np.abs(difference - mean).max() > max(spread, 1e-4 * float(np.hypot(*mean))) or float(np.hypot(*mean)) == 0:
        return None
    return float(mean[0]), float(mean[1])
