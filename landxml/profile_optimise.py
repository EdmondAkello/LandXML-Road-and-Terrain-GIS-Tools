"""An optimised first design profile from the ground long section, and profile advisories (pure Python, no Qt).

``optimise_profile`` fits PVIs to the ground within a vertical tolerance, keeps them apart, holds the grade within a
limit, passes over narrow dips (where a culvert or bridge is likely) and over user control levels, and puts a vertical
curve at every PVI from the standard's K for the design speed (never shorter than its minimum curve length). Every
value is a starting point: the result is an ordinary ``ProfileDesign`` that the user edits.

``profile_advisories`` reads a design against the ground and the standard: long steep upgrades (climbing lanes, for
traffic in either direction), long steep descents (descending lanes and truck escape ramps), high fills over dips
(structures) and deep cuts. Thresholds that the standard does not give are configurable defaults in the criteria
file (``profile_advisories``), and are named as such in the text.

Stations and levels are in the file's units; grades are in % where named so, fractions otherwise.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .profile_design import MIN_GAP, ProfileDesign

# Used when the criteria file has no "profile_advisories" block. These are configurable defaults, not values from a
# design standard: the text of an advisory says so.
PAST_CREST = 200.0          # a suggested lane runs on past the end of the grade (a default, edited in the Section Editor)

DEFAULT_ADVISORIES = {
    "descending_lane_grade_percent": 4.0,
    "escape_ramp_grade_percent": 5.0,
    "escape_ramp_drop": 150.0,
    "high_fill": 6.0,
    "deep_cut": 8.0,
}


@dataclass
class OptimiseOptions:
    """Settings of the optimised profile. Lengths and levels are in the file's units; grades in %."""

    speed: float | None = None           # design speed (for K and curve lengths)
    max_grade: float | None = None       # % (None: the standard's, else no limit)
    min_grade: float | None = None       # % for drainage: advisory only
    tolerance: float = 1.0               # how far the fitted tangents may stray from the (smoothed) ground
    spacing: float = 0.0                 # least distance between PVIs (0: from the curve lengths)
    smoothing: float = 0.0               # moving-average window over the ground (0: from the tolerance)
    above_ground: float = 0.0            # lift of the whole design over the ground (embankment / drainage)
    k_factor: float = 1.0                # multiplier on the standard's minimum K (1.5 for a more comfortable design)
    bridge_dips: bool = True             # pass over narrow dips instead of following the ground down
    dip_width: float = 300.0             # widest dip passed over
    dip_depth: float = 3.0               # shallowest dip passed over
    dip_clearance: float = 0.0           # extra height over the dip's shoulders line
    controls: list = field(default_factory=list)   # [{"start", "end", "level", "mode": "min"|"fix", "note"}]


def optimise_profile(ground, start, end, criteria=None, options=None, name="Design FRL"):
    """(ProfileDesign, notes): an optimised design over ``ground`` [(station, level)] from ``start`` to ``end``.

    ``notes`` are [(severity, station, text)] about what the optimiser could not meet (a curve shorter than the
    standard's because the PVIs are close, a control level above the grade limit)."""
    options = options or OptimiseOptions()
    ground = sorted((float(s), float(z)) for s, z in ground)
    if len(ground) < 2 or end <= start:
        raise ValueError("An optimised profile needs a ground profile and an end station beyond the start.")
    notes = []
    length = end - start
    step = max(min(length / 4000.0, 10.0), 0.5)
    stations = [start + k * step for k in range(int(length / step) + 1)]
    if stations[-1] < end - 1e-9:
        stations.append(end)
    raw = [_interp(ground, s) for s in stations]
    window = options.smoothing or max(4 * options.tolerance * 20.0, 40.0)
    smooth = _moving_average(stations, raw, window)
    if options.bridge_dips:
        smooth, dips = _bridge_dips(stations, smooth, options.dip_width, options.dip_depth, options.dip_clearance)
        for a, b, depth in dips:
            notes.append(("info", (a + b) / 2, f"Dip {a:.0f}-{b:.0f} ({depth:.1f} deep) is passed over: a culvert or "
                                                f"bridge is likely here."))
    levels = [z + options.above_ground for z in smooth]
    levels = _apply_controls(stations, levels, options.controls)

    max_grade = options.max_grade
    speed = options.speed
    k_crest = k_sag = shortest = None
    if criteria is not None and speed:
        k_crest = (criteria.k_crest(speed) or 0.0) * options.k_factor
        k_sag = (criteria.k_sag(speed) or 0.0) * options.k_factor
        shortest = criteria.min_vc_length(speed) if hasattr(criteria, "min_vc_length") else 0.0
    spacing = options.spacing
    if not spacing:
        spacing = max(2.0 * (shortest or 0.0), 0.0) or max(length / 50.0, 50.0)
        spacing = min(spacing, length / 2.0)

    forced = set()
    for control in options.controls or ():                   # PVIs at the ends of every control range
        a, b = float(control["start"]), float(control.get("end", control["start"]))
        inside = [k for k, st in enumerate(stations) if a - 1e-9 <= st <= b + 1e-9 and 0 < k < len(stations) - 1]
        if not inside and start < a < end:
            inside = [min(range(1, len(stations) - 1), key=lambda k: abs(stations[k] - a))]
        if inside:
            forced.update((inside[0], inside[-1]))
    picked = _douglas_peucker(stations, levels, options.tolerance, forced)
    picked = _thin_spacing(stations, levels, picked, spacing, forced)
    pvis = [[stations[i], levels[i], 0.0] for i in picked]
    if max_grade:
        _limit_grades(pvis, max_grade / 100.0)
    pvis = _drop_collinear(pvis, keep={stations[i] for i in forced})
    _fit_curves(pvis, k_crest, k_sag, shortest, [])
    for _round in range(3):                                   # the curves round off crests: lift the controls back
        if not _lift_controls(pvis, options.controls):
            break
        if max_grade:
            _limit_grades(pvis, max_grade / 100.0, keep={stations[i] for i in forced})
        _fit_curves(pvis, k_crest, k_sag, shortest, [])
    for control in options.controls:
        notes.extend(_control_notes(pvis, control))

    keep = {stations[i] for i in forced}
    for _round in range(len(pvis)):                           # curves that do not fit: fewer PVIs
        short = _fit_curves(pvis, k_crest, k_sag, shortest, [])
        if not short or not _make_room(pvis, short, keep):
            break
    _fit_curves(pvis, k_crest, k_sag, shortest, notes)
    design = ProfileDesign([[round(s, 3), round(z, 3), length_] for s, z, length_ in pvis], name)
    if max_grade:
        notes.extend(_too_steep(design, stations, raw, max_grade, options.tolerance))
    return design, notes


def _too_steep(design, stations, ground, max_grade, tolerance, depth=20.0):
    """Notes where the design runs at the grade limit and still leaves the ground by more than ``depth``: the ground
    is steeper than the limit allows, and no vertical profile can follow it there."""
    notes, run = [], []
    limit = max_grade / 100.0 * (1 - 1e-3)
    for k in range(0, len(stations), max(len(stations) // 2000, 1)):
        s = stations[k]
        i = next((j for j in range(len(design.pvis) - 1) if design.pvis[j][0] <= s <= design.pvis[j + 1][0]), None)
        at_limit = i is not None and abs(design.grade(i)) >= limit
        off = design.level(s) - ground[k]
        if at_limit and abs(off) > max(depth, 5 * tolerance):
            run.append((s, off))
        elif run:
            notes.append(_steep_note(run, max_grade))
            run = []
    if run:
        notes.append(_steep_note(run, max_grade))
    return notes


def _steep_note(run, max_grade):
    a, b = run[0][0], run[-1][0]
    worst = max(run, key=lambda r: abs(r[1]))[1]
    word = "fill" if worst > 0 else "cut"
    return ("high", a, f"The ground between {a:.0f} and {b:.0f} is steeper than the {max_grade:g} % limit: the design "
                       f"leaves it by up to {abs(worst):.0f} ({word}). No vertical profile can follow it here: consider "
                       f"realigning the road (a longer line or switchbacks), a structure, or a steeper limit if the "
                       f"standard allows.")


def _fit_curves(pvis, k_crest, k_sag, shortest, notes):
    """Curves from K at every PVI. Where two curves want more than the gap between their PVIs, both are shortened in
    proportion. Returns [(index, wanted length)] of the curves left shorter than wanted (notes name them)."""
    n = len(pvis)
    wants, kinds = [0.0] * n, [None] * n
    for i in range(1, n - 1):
        g0 = (pvis[i][1] - pvis[i - 1][1]) / (pvis[i][0] - pvis[i - 1][0])
        g1 = (pvis[i + 1][1] - pvis[i][1]) / (pvis[i + 1][0] - pvis[i][0])
        change = (g1 - g0) * 100.0
        if abs(change) < 1e-6:
            continue
        crest = change < 0
        k = (k_crest if crest else k_sag) or 0.0
        want = max(k * abs(change), shortest or 0.0)
        if not want:                                         # no standard: a modest curve, a third of the room
            want = min(pvis[i][0] - pvis[i - 1][0], pvis[i + 1][0] - pvis[i][0]) / 3.0
        wants[i], kinds[i] = float(math.ceil(want - 1e-9)), ("Crest" if crest else "Sag", k)
    left = [w / 2.0 for w in wants]
    right = [w / 2.0 for w in wants]
    for j in range(n - 1):                                    # the gap from PVI j to j + 1
        gap = pvis[j + 1][0] - pvis[j][0] - MIN_GAP
        need = right[j] + left[j + 1]
        if need > gap > 0:
            factor = gap / need
            right[j] *= factor
            left[j + 1] *= factor
        elif gap <= 0:
            right[j] = left[j + 1] = 0.0
    short = []
    for i in range(1, n - 1):
        length_ = min(wants[i], 2.0 * min(left[i], right[i]))
        if length_ < wants[i]:
            length_ = float(math.floor(length_))
        pvis[i][2] = max(length_, 0.0)
        if wants[i] - length_ > 0.5 and kinds[i] and kinds[i][1]:
            short.append((i, wants[i]))
            notes.append(("medium", pvis[i][0], f"{kinds[i][0]} at {pvis[i][0]:.0f} wants a {wants[i]:.0f} curve "
                                               f"(K {kinds[i][1]:.0f}) but only {length_:.0f} fits between its neighbours: "
                                               f"move or delete a PVI."))
    return short


def _make_room(pvis, short, forced_stations):
    """Delete one PVI next to the worst short curve (the one whose grade change matters least). False when none can go."""
    worst = max(short, key=lambda item: item[1] - pvis[item[0]][2])[0]

    def change(i):
        g0 = (pvis[i][1] - pvis[i - 1][1]) / (pvis[i][0] - pvis[i - 1][0])
        g1 = (pvis[i + 1][1] - pvis[i][1]) / (pvis[i + 1][0] - pvis[i][0])
        return abs(g1 - g0)

    candidates = [i for i in (worst - 1, worst, worst + 1)
                  if 0 < i < len(pvis) - 1 and pvis[i][0] not in forced_stations]
    if not candidates:
        return False
    del pvis[min(candidates, key=change)]
    return True


def _lift_controls(pvis, controls):
    """Raise the PVIs inside or at the ends of each 'min' control range by the design's shortfall there (a crest curve
    runs below its PVI). True when something was lifted."""
    lifted = False
    for control in controls or ():
        if control.get("mode", "min") == "fix":
            continue
        a, b = float(control["start"]), float(control.get("end", control["start"]))
        level = float(control["level"])
        design = ProfileDesign([[s, z, l] for s, z, l in pvis])
        stations = [a + (b - a) * k / 20.0 for k in range(21)] if b > a else [a]
        short = max(level - design.level(s) for s in stations)
        if short <= 0.01:
            continue
        for p in pvis[1:-1]:
            if a - 1e-6 <= p[0] <= b + 1e-6:
                p[1] += short
                lifted = True
    return lifted


def profile_advisories(design, ground=None, criteria=None, speed=None):
    """[(severity, station, text, feature)]: climbing and descending lanes, escape ramps, high fills and deep cuts.

    ``feature`` is None, or the Section Editor feature that answers the advisory ({"type", "at", "side", "bay"}):
    lanes start full width at ``at`` in the direction of their traffic and run ``bay`` on, past the crest."""
    found = []
    limits = dict(DEFAULT_ADVISORIES)
    if criteria is not None:
        limits.update((criteria.data.get("profile_advisories") or {}))
    pvis = design.pvis
    tangents = [(pvis[i][0], pvis[i + 1][0], design.grade(i) * 100.0) for i in range(len(pvis) - 1)]
    has_table = criteria is not None and bool(criteria.data.get("max_grade_length"))
    table_ref = criteria.ref("max_grade_length", "") if criteria is not None else ""
    for sign, uphill in ((1, "increasing"), (-1, "decreasing")):
        # runs of tangents climbing for traffic in this direction
        for run in _runs(tangents, lambda g, s=sign: g * s > 0):
            a, b = run[0][0], run[-1][1]
            rise = sum((t[1] - t[0]) * t[2] * sign for t in run) / 100.0
            mean = rise / (b - a) * 100.0
            steep = max(t[2] * sign for t in run)
            if has_table:
                critical = criteria.max_grade_length(mean)
                if critical is not None and b - a > critical * criteria.length_scale:
                    critical *= criteria.length_scale
                    begin = a + critical if sign == 1 else b - critical
                    bay = (b - begin if sign == 1 else begin - a) + PAST_CREST
                    feature = {"type": "climbing_lane", "at": round(begin, 1), "side": "uphill", "bay": round(bay)}
                    found.append(("advice", begin, f"Climbing lane for traffic in the {uphill}-station direction from about "
                                               f"{begin:.0f} (upgrade {a:.0f}-{b:.0f}, {b - a:.0f} long at {mean:.1f} % mean, "
                                               f"steepest {steep:.1f} %): longer than the "
                                               f"{critical:.0f} critical length of grade ({table_ref}). The lane "
                                               f"continues past the crest.", feature))
        for run in _runs(tangents, lambda g, s=sign: g * s < 0):
            a, b = run[0][0], run[-1][1]
            drop = -sum((t[1] - t[0]) * t[2] * sign for t in run) / 100.0
            mean = drop / (b - a) * 100.0
            downhill = "increasing" if sign == 1 else "decreasing"
            if mean >= limits["escape_ramp_grade_percent"] and drop >= limits["escape_ramp_drop"]:
                at = a + 0.75 * (b - a) if sign == 1 else b - 0.75 * (b - a)    # in the lower part of the descent
                feature = {"type": "escape_ramp", "at": round(at, 1), "side": "downhill"}
                found.append(("advice", a, f"Truck escape ramp to consider on the {downhill}-station descent {a:.0f}-{b:.0f}: "
                                           f"{drop:.0f} drop at {mean:.1f} % mean (configurable default: "
                                           f"{limits['escape_ramp_grade_percent']:g} % and {limits['escape_ramp_drop']:g} drop).", feature))
            elif has_table and mean >= limits["descending_lane_grade_percent"]:
                critical = criteria.max_grade_length(mean)
                if critical is not None and b - a > critical * criteria.length_scale:
                    critical *= criteria.length_scale
                    begin = a + critical if sign == 1 else b - critical
                    feature = {"type": "descending_lane", "at": round(begin, 1), "side": "downhill",
                               "bay": round((b - begin if sign == 1 else begin - a) + PAST_CREST)}
                    found.append(("advice", a, f"Descending lane to consider on the {downhill}-station descent {a:.0f}-{b:.0f}: "
                                               f"{b - a:.0f} at {mean:.1f} % mean, beyond the {critical:.0f} "
                                               f"critical length ({table_ref}).", feature))
    if ground:
        ground = sorted((float(s), float(z)) for s, z in ground)
        samples = design.sample(max((pvis[-1][0] - pvis[0][0]) / 2000.0, 2.0))
        depth = [(s, z - _interp(ground, s)) for s, z in samples if ground[0][0] <= s <= ground[-1][0]]
        for test, limit, word in ((lambda d, h=limits["high_fill"]: d >= h, limits["high_fill"], "fill"),
                                  (lambda d, h=limits["deep_cut"]: -d >= h, limits["deep_cut"], "cut")):
            for run in _runs(depth, lambda d, t=test: t(d[1]) if isinstance(d, tuple) else t(d), key=lambda r: r):
                a, b = run[0][0], run[-1][0]
                worst = max(abs(r[1]) for r in run)
                text = (f"High fill up to {worst:.1f} over {a:.0f}-{b:.0f}: an embankment or a structure (culvert, bridge); "
                        f"check the waterway." if word == "fill" else
                        f"Deep cut up to {worst:.1f} over {a:.0f}-{b:.0f}: check slope stability, or raise the grade.")
                found.append(("advice", a, text + f" (configurable default: {limit:g})", None))
    return sorted(found, key=lambda item: item[1])


# ---------------------------------------------------------------------- helpers
def _runs(items, test, key=None):
    """Consecutive runs of items for which ``test`` holds. Items are tangents (a, b, grade) or rows (s, d)."""
    runs, current = [], []
    for item in items:
        value = item if key else item[2]
        if test(value):
            current.append(item)
        elif current:
            runs.append(current)
            current = []
    if current:
        runs.append(current)
    return runs


def _interp(points, s):
    if s <= points[0][0]:
        return points[0][1]
    if s >= points[-1][0]:
        return points[-1][1]
    lo, hi = 0, len(points) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if points[mid][0] <= s:
            lo = mid
        else:
            hi = mid
    (s0, z0), (s1, z1) = points[lo], points[hi]
    return z0 + (z1 - z0) * (s - s0) / ((s1 - s0) or 1.0)


def _moving_average(stations, values, window):
    half = window / 2.0
    out, lo, hi, total = [], 0, 0, 0.0
    for s in stations:
        while hi < len(stations) and stations[hi] <= s + half:
            total += values[hi]
            hi += 1
        while stations[lo] < s - half:
            total -= values[lo]
            lo += 1
        out.append(total / max(hi - lo, 1))
    out[0], out[-1] = values[0], values[-1]            # the ends stay on the ground
    return out


def _bridge_dips(stations, levels, max_width, min_depth, clearance):
    """Replace narrow dips (no wider than ``max_width``, at least ``min_depth`` below the line over their shoulders)
    with that line plus ``clearance``. Returns (levels, [(start, end, depth)])."""
    levels = list(levels)
    dips = []
    n = len(stations)
    i = 1
    while i < n - 1:
        if not (levels[i] <= levels[i - 1] and levels[i] < levels[i + 1]):
            i += 1
            continue
        # shoulders: the highest points within half the width either side
        left = max(range(max(0, _index_before(stations, stations[i] - max_width / 2)), i + 1), key=lambda k: levels[k])
        right = max(range(i, min(n - 1, _index_after(stations, stations[i] + max_width / 2)) + 1), key=lambda k: levels[k])
        if left == i or right == i:
            i += 1
            continue
        line = [levels[left] + (levels[right] - levels[left]) * (stations[k] - stations[left]) /
                ((stations[right] - stations[left]) or 1.0) for k in range(left, right + 1)]
        depth = max(line[k - left] - levels[k] for k in range(left, right + 1))
        if depth >= min_depth and stations[right] - stations[left] <= max_width:
            for k in range(left, right + 1):
                levels[k] = max(levels[k], line[k - left] + clearance)
            dips.append((stations[left], stations[right], depth))
            i = right + 1
        else:
            i += 1
    return levels, dips


def _index_before(stations, s):
    lo, hi = 0, len(stations) - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if stations[mid] <= s:
            lo = mid
        else:
            hi = mid - 1
    return lo


def _index_after(stations, s):
    lo, hi = 0, len(stations) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if stations[mid] >= s:
            hi = mid
        else:
            lo = mid + 1
    return lo


def _apply_controls(stations, levels, controls):
    levels = list(levels)
    for control in controls or ():
        a, b = float(control["start"]), float(control.get("end", control["start"]))
        level = float(control["level"])
        fix = control.get("mode", "min") == "fix"
        for k, s in enumerate(stations):
            if a - 1e-9 <= s <= b + 1e-9:
                levels[k] = level if fix else max(levels[k], level)
    return levels


def _control_notes(pvis, control):
    design = ProfileDesign([[s, z, 0.0] for s, z, _l in pvis])
    a, b = float(control["start"]), float(control.get("end", control["start"]))
    level = float(control["level"])
    worst = None
    s = a
    while s <= b + 1e-9:
        z = design.level(s)
        short = level - z if control.get("mode", "min") != "fix" else abs(level - z)
        if short > 0.05 and (worst is None or short > worst[1]):
            worst = (s, short)
        s += max((b - a) / 20.0, 1.0) if b > a else 1.0
    if worst is None:
        return []
    note = f" ({control['note']})" if control.get("note") else ""
    return [("high", worst[0], f"The control level {level:.2f} at {a:.0f}-{b:.0f}{note} is missed by {worst[1]:.2f}: "
                               f"the grade limit does not let the design reach it. Add a PVI or relax the limit.")]


def _douglas_peucker(stations, levels, tolerance, forced=()):
    """Indices kept by Douglas-Peucker with a vertical tolerance (the ends and ``forced`` always)."""
    keep = {0, len(stations) - 1} | set(forced)
    ordered = sorted(keep)
    stack = list(zip(ordered, ordered[1:]))
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        sa, za, sb, zb = stations[a], levels[a], stations[b], levels[b]
        best, index = -1.0, None
        for k in range(a + 1, b):
            z = za + (zb - za) * (stations[k] - sa) / ((sb - sa) or 1.0)
            d = abs(levels[k] - z)
            if d > best:
                best, index = d, k
        if best > tolerance and index is not None:
            keep.add(index)
            stack.append((a, index))
            stack.append((index, b))
    return sorted(keep)


def _thin_spacing(stations, levels, picked, spacing, forced=()):
    """Remove PVIs closer than ``spacing``, each time the one whose removal changes the line least (never a
    ``forced`` one)."""
    picked = list(picked)
    forced = set(forced)
    done = set()                                  # gaps that cannot be widened (both ends kept)
    while len(picked) > 2:
        gaps = [(stations[picked[k + 1]] - stations[picked[k]], k) for k in range(len(picked) - 1)
                if (picked[k], picked[k + 1]) not in done]
        if not gaps:
            break
        gap, short = min(gaps)
        if gap >= spacing:
            break
        candidates = [k for k in (short, short + 1) if 0 < k < len(picked) - 1 and picked[k] not in forced]
        if not candidates:
            done.add((picked[short], picked[short + 1]))
            continue

        def cost(k):
            a, m, b = picked[k - 1], picked[k], picked[k + 1]
            z = levels[a] + (levels[b] - levels[a]) * (stations[m] - stations[a]) / ((stations[b] - stations[a]) or 1.0)
            return abs(levels[m] - z)

        del picked[min(candidates, key=cost)]
    return picked


def _drop_collinear(pvis, tolerance=1e-4, keep=()):
    """Without the inner PVIs where the grade does not change (left by the grade limit), except at ``keep`` stations."""
    out = [pvis[0]]
    for i in range(1, len(pvis) - 1):
        g0 = (pvis[i][1] - out[-1][1]) / (pvis[i][0] - out[-1][0])
        g1 = (pvis[i + 1][1] - pvis[i][1]) / (pvis[i + 1][0] - pvis[i][0])
        if abs(g1 - g0) > tolerance or pvis[i][0] in keep:
            out.append(pvis[i])
    out.append(pvis[-1])
    return out


def _limit_grades(pvis, limit, keep=()):
    """Keep every tangent within ``limit`` (a fraction) with the least change of level: a too-steep tangent is
    shared out between its two PVIs (alternating projections), so a steep descent is neither lifted into a high fill
    nor dug into a deep cut from one end. The alignment's ends stay where they are when the whole run allows it, and
    PVIs at ``keep`` stations (control levels) only move up."""
    limit *= 1.0 - 1e-6                                        # a hair inside the limit, so rounding stays within it
    n = len(pvis)
    span = pvis[-1][0] - pvis[0][0]
    ends_fixed = span > 0 and abs(pvis[-1][1] - pvis[0][1]) <= limit * span
    for _sweep in range(2000):
        worst = 0.0
        for i in range(n - 1):
            ds = pvis[i + 1][0] - pvis[i][0]
            dz = pvis[i + 1][1] - pvis[i][1]
            excess = abs(dz) - limit * ds
            if excess <= 1e-9:
                continue
            worst = max(worst, excess)
            sign = 1.0 if dz > 0 else -1.0
            # how much each end may take: a fixed end none; a control PVI only moves up
            a_free = not (ends_fixed and i == 0)
            b_free = not (ends_fixed and i + 1 == n - 1)
            a_up_only = pvis[i][0] in keep            # PVI i would move by +sign*share (towards i+1)
            b_up_only = pvis[i + 1][0] in keep        # PVI i+1 would move by -sign*share
            if a_up_only and sign < 0:
                a_free = False
            if b_up_only and sign > 0:
                b_free = False
            if a_free and b_free:
                pvis[i][1] += sign * excess / 2.0
                pvis[i + 1][1] -= sign * excess / 2.0
            elif a_free:
                pvis[i][1] += sign * excess
            elif b_free:
                pvis[i + 1][1] -= sign * excess
        if worst <= 1e-7:
            break
