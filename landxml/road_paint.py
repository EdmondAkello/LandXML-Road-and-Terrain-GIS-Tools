"""Road paint for a finished design: the carriageway and shoulder edges read from the design itself.

A ``road`` surface style with no widths ('TOP = road') paints a finished road from the design rather than from
numbers typed into the tool. The edges come, in order of preference, from:

1. the design's coded feature lines (Civil 3D corridor feature lines and this plugin's corridors): the edge of
   the travelled way (``ETW``, ``EOP``), the edge of the paved shoulder (``EPS``, ``ESH``) and lane lines
   (``LANE``), each projected onto the alignment, side by side and station by station; or
2. the surface: at each station the flat formation either side of the alignment (the road surface before the
   batters, found where the surface first turns steeper than ``STEEP``), with the given shoulder width inside it.

The viewer paints a road from each vertex's offset with one carriageway and shoulder width (see ``viewer.html``),
so :func:`remap` stretches the offsets station by station: the design's carriageway edge lands on the painted
carriageway edge and its shoulder edge on the painted shoulder edge. Lanes, edge lines and the centre line then
follow the design wherever its width changes (widening, lay-bys, tapers).
"""

from __future__ import annotations

import numpy as np

EDGE_CODES = ("ETW", "EOP", "EDGE OF TRAVEL", "TRAVELLED WAY", "TRAVELED WAY", "CARRIAGEWAY EDGE")
SHOULDER_CODES = ("EPS", "ESH", "EOS", "EDGE OF SHOULDER", "SHOULDER EDGE", "PAVED SHOULDER")
LANE_CODES = ("LANE",)
STEEP = 0.15            # a formation ends where the surface first falls or rises more steeply than this (15 %)
BIN = 1.0               # stations are gathered in bins of this length (file units)


def classify(*texts):
    """'edge', 'shoulder' or 'lane' from a feature line's code, name or description; None otherwise.

    Codes are matched as whole words (``ETW L Lane 1`` is a carriageway edge, ``LANE R Lane 2`` a lane line)."""
    words = " ".join(str(t) for t in texts if t).upper().replace("_", " ").replace("-", " ")
    tokens = set(words.split())
    head = words.split()[0] if words.split() else ""

    def has(codes):
        return any((code in tokens) if " " not in code else (code in words) for code in codes)
    if head in EDGE_CODES or (has(EDGE_CODES) and head not in LANE_CODES + SHOULDER_CODES):
        return "edge"
    if head in SHOULDER_CODES or (has(SHOULDER_CODES) and head not in LANE_CODES):
        return "shoulder"
    if head in LANE_CODES:
        return "lane"
    return None


class Edges:
    """Per side ('L' / 'R') and kind ('edge', 'shoulder'): distances from the alignment against station."""

    def __init__(self):
        self.data = {}            # (side, kind) -> (stations, distances), sorted
        self.lanes = {"L": 0, "R": 0}
        self.source = ""

    def add(self, side, kind, stations, distances):
        stations, distances = np.asarray(stations, float), np.asarray(distances, float)
        ok = np.isfinite(stations) & np.isfinite(distances)
        if not ok.any():
            return
        old = self.data.get((side, kind))
        if old is not None:
            stations, distances = np.concatenate([old[0], stations[ok]]), np.concatenate([old[1], distances[ok]])
        else:
            stations, distances = stations[ok], distances[ok]
        # one distance per station bin: the widest (two lines at one station = a widening and its taper)
        key = np.floor(stations / BIN).astype(np.int64)
        order = np.lexsort((-distances, key))
        key, stations, distances = key[order], stations[order], distances[order]
        first = np.concatenate([[True], key[1:] != key[:-1]])
        self.data[(side, kind)] = (stations[first], distances[first])

    def at(self, side, kind, stations):
        """Distances at ``stations`` (NaN where the design has none: before its start, after its end)."""
        item = self.data.get((side, kind))
        stations = np.asarray(stations, float)
        if item is None or not len(item[0]):
            return np.full(len(stations), np.nan)
        s, d = item
        return np.interp(stations, s, d, left=np.nan, right=np.nan) if len(s) > 1 else np.full(len(stations), d[0])

    def __bool__(self):
        return any(len(v[0]) for k, v in self.data.items() if k[1] == "edge")

    def typical(self, kind):
        values = np.concatenate([v[1] for k, v in self.data.items() if k[1] == kind]) if any(
            k[1] == kind for k in self.data) else np.array([])
        return float(np.median(values)) if len(values) else None


def edges_from_lines(lines, station_offset, max_distance=60.0):
    """Edges from coded lines: ``lines`` [(kind, (n, 2+) plan points)] with kind from :func:`classify`;
    ``station_offset(xy) -> (stations, offsets)`` against the road's alignment (right positive)."""
    edges = Edges()
    lane_lines = {"L": [], "R": []}
    for kind, points in lines:
        if kind is None:
            continue
        points = np.asarray(points, float)
        if len(points) < 2:
            continue
        station, offset = station_offset(points[:, :2])
        ok = np.isfinite(station) & np.isfinite(offset) & (np.abs(offset) <= max_distance)
        if ok.sum() < 2:
            continue
        side = "R" if np.median(offset[ok]) > 0 else "L"
        if kind == "lane" and np.median(np.abs(offset[ok])) < 0.5:
            continue                                         # the centre line: not a lane boundary on either side
        if kind == "lane":
            lane_lines[side].append(float(np.median(np.abs(offset[ok]))))
            continue
        edges.add(side, kind, station[ok], np.abs(offset[ok]))
    for side, found in lane_lines.items():                  # distinct lane lines on a side (parts of one line merge)
        found = sorted(found)
        edges.lanes[side] = sum(1 for k, d in enumerate(found) if k == 0 or d - found[k - 1] > 0.5)
    edges.source = "feature lines"
    return edges


def edges_from_surface(sample, path_xy, path_stations, step=5.0, reach=60.0, spacing=0.25, steep=STEEP):
    """Edges of the flat formation of a road surface: ``sample(xy) -> z`` (NaN off the surface); the path in plan
    with its stations. At each ``step`` the surface is walked out from the alignment on both sides until it turns
    steeper than ``STEEP`` or ends; that is the edge of the paved road (carriageway and shoulders)."""
    path_xy = np.asarray(path_xy, float)[:, :2]
    path_stations = np.asarray(path_stations, float)
    stations = np.arange(path_stations[0], path_stations[-1] + 1e-9, step)
    x = np.interp(stations, path_stations, path_xy[:, 0])
    y = np.interp(stations, path_stations, path_xy[:, 1])
    ahead = np.minimum(stations + step / 2, path_stations[-1])
    behind = np.maximum(stations - step / 2, path_stations[0])
    tx = np.interp(ahead, path_stations, path_xy[:, 0]) - np.interp(behind, path_stations, path_xy[:, 0])
    ty = np.interp(ahead, path_stations, path_xy[:, 1]) - np.interp(behind, path_stations, path_xy[:, 1])
    length = np.hypot(tx, ty)
    length[length == 0] = 1.0
    nx, ny = ty / length, -tx / length                       # to the right of the direction of travel
    offsets = np.arange(spacing, reach + spacing / 2, spacing)
    edges = Edges()
    for side, sign in (("R", 1.0), ("L", -1.0)):
        px = x[:, None] + sign * nx[:, None] * offsets[None, :]
        py = y[:, None] + sign * ny[:, None] * offsets[None, :]
        centre = sample(np.column_stack([x, y]))
        z = sample(np.column_stack([px.ravel(), py.ravel()])).reshape(len(stations), len(offsets))
        z = np.concatenate([centre[:, None], z], axis=1)
        slope = np.abs(np.diff(z, axis=1)) / spacing
        bad = ~np.isfinite(slope) | (slope > steep)
        bad[:, -1] = True
        first = np.argmax(bad, axis=1)                        # the first steep (or missing) step from the centre
        width = first * spacing
        ok = np.isfinite(centre) & (width > 4 * spacing)
        edges.add(side, "edge", stations[ok], width[ok])
    edges.source = "surface"
    return edges


def remap(station, offset, edges, half, shoulder, default_shoulder):
    """Offsets stretched so the design's edges land on the painted ones: carriageway edge -> ``half``, shoulder
    edge -> ``half + shoulder``; beyond the shoulder the distance continues unchanged (verge, batters).
    Stations the design does not cover keep their offsets."""
    station = np.asarray(station, float)
    offset = np.asarray(offset, float)
    out = offset.copy()
    for side, sign in (("R", 1.0), ("L", -1.0)):
        mask = (offset * sign > 0) & np.isfinite(station) & np.isfinite(offset)
        if not mask.any():
            continue
        a = np.abs(offset[mask])
        e = edges.at(side, "edge", station[mask])
        p = edges.at(side, "shoulder", station[mask])
        known = np.isfinite(e) & (e > 0.1)
        p = np.where(np.isfinite(p) & (p > e + 0.05), p, e + default_shoulder)
        scaled = np.where(a <= e, a * half / np.where(known, e, 1.0),
                          np.where(a <= p, half + (a - e) * shoulder / np.maximum(p - e, 1e-6),
                                   half + shoulder + (a - p)))
        out[mask] = np.where(known, sign * scaled, offset[mask])
    return out


def paint(station, offset, edges, default_shoulder=1.5, default_lane=3.5):
    """(remapped offsets, carriageway, shoulder, lanes, note) for a road style taken from ``edges``."""
    edge = edges.typical("edge")
    if edges.source == "surface":
        # the surface gives the paved edge; the shoulder (typed, or the default) is inside it
        formation = edge
        shoulder = min(default_shoulder, 0.35 * formation)
        for key in list(edges.data):
            s, d = edges.data[key]
            edges.data[(key[0], "shoulder")] = (s, d)
            edges.data[key] = (s, np.maximum(d - shoulder, 0.2))
        edge = formation - shoulder
    else:
        widths = edges.typical("shoulder")
        shoulder = max(widths - edge, 0.0) if widths is not None else default_shoulder
    half = edge
    lanes = edges.lanes["L"] + edges.lanes["R"] + 2 if (edges.lanes["L"] or edges.lanes["R"]) else \
        max(2, int(round(2 * edge / default_lane)))
    if lanes % 2 and not (edges.lanes["L"] or edges.lanes["R"]):
        lanes += 1
    mapped = remap(station, offset, edges, half, shoulder, default_shoulder)
    note = (f"Road painted from the design's {edges.source}: carriageway {2 * edge:.2f} (typical), shoulders "
            f"{shoulder:.2f}, {lanes} lanes; widths follow the design station by station.")
    return mapped, 2 * half, shoulder, lanes, note


GROUND_WORDS = ("EG", "EXISTING", "GROUND", "OG", "NATURAL", "SURVEY", "TOPO", "TOPOGRAPHY", "NGL")
FINISHED_WORDS = ("TOP", "FINISHED", "FG", "FRL", "FINAL", "DESIGN", "FS", "PROPOSED")
UNDER_WORDS = ("DATUM", "BOTTOM", "SUBGRADE", "SUBBASE", "BASE", "FORMATION", "PAVEMENT")


def _words(name):
    text = str(name).upper()
    for ch in "_-()[].,/":
        text = text.replace(ch, " ")
    return set(text.split())


def default_surfaces(names):
    """The surfaces a scene shows when none are chosen, for a finished design: ([(name, style, over)], note).

    The existing ground is drawn as ground and the finished (top) surface as the road over it, with its widths
    from the design; datum and other layer surfaces (under the top) are left out. Without both a ground and a
    finished surface every surface is drawn plain, as before."""
    grounds = [n for n in names if _words(n) & set(GROUND_WORDS) and not _words(n) & set(UNDER_WORDS)]
    finished = [n for n in names if _words(n) & set(FINISHED_WORDS) and not _words(n) & set(UNDER_WORDS)
                and n not in grounds]
    under = [n for n in names if _words(n) & set(UNDER_WORDS)]
    if not grounds or not finished:
        return [(n, "", "") for n in names], ""
    chosen = [(g, "", "") for g in grounds] + [(f, "road", grounds[0]) for f in finished]
    others = [n for n in names if n not in grounds and n not in finished and n not in under]
    chosen += [(n, "", "") for n in others]
    note = (f"Finished design: {', '.join(repr(f) for f in finished)} painted as the road over {grounds[0]!r} "
            f"(widths from the design)" + (f"; {', '.join(repr(u) for u in under)} left out (under the top)" if under
                                          else "") + ". Choose surfaces to change this.")
    return chosen, note
