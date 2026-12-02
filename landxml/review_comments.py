"""Review comments made in the 3D viewer (pure Python, no Qt).

A reviewed copy of ``viewer.html`` carries its comments as JSON in ``<script id="review-data">``. This module reads
them, merges the copies of several reviewers (by comment id: newer fields win, replies are united), adds replies and
status changes, and writes a new copy of a page with the comments in it. Positions are in the scene's coordinates
(``anchor.world`` = easting, northing, level); a stretch comment also carries ``range.points`` along the road.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone

OPEN = '<script id="review-data" type="application/json">'
CLOSE = "</script>"
STATUSES = ("Open", "Answered", "Resolved", "Closed")


def _block(text):
    """(start, end) of the review JSON in a viewer page, or None for a page without a review block."""
    at = text.find(OPEN)
    if at < 0:
        return None
    start = at + len(OPEN)
    return start, text.index(CLOSE, start)


def normalise(review):
    review = dict(review or {})
    review["version"] = 1
    review["comments"] = [dict(c) for c in review.get("comments") or []]
    review["views"] = list(review.get("views") or [])
    for c in review["comments"]:
        c["thread"] = list(c.get("thread") or [])
        c.setdefault("status", "Open")
    return review


def read_review(path):
    """The review in a viewer page (an empty review when it has none yet). ValueError for a page with no review block."""
    with open(path, encoding="utf-8") as stream:
        text = stream.read()
    span = _block(text)
    if span is None:
        raise ValueError(f"{path} is not a 3D viewer page with review comments (an older viewer, or another page).")
    raw = text[span[0]:span[1]].strip()
    if not raw or raw == "__REVIEW__":
        return normalise({})
    return normalise(json.loads(raw))


def scene_crs(path):
    """The scene's CRS (authid or WKT) recorded in the viewer page, or None."""
    with open(path, encoding="utf-8") as stream:
        text = stream.read()
    match = re.search(r'"crs"\s*:\s*\{[^{}]*?"authid"\s*:\s*"([^"]*)"', text)
    return match.group(1) if match and match.group(1) else None


def merge(a, b):
    """``a`` with the comments and replies of ``b``: by id, the newer version of each comment, replies united."""
    out = normalise(json.loads(json.dumps(a)))
    by_id = {c["id"]: c for c in out["comments"]}
    for c in normalise(b)["comments"]:
        mine = by_id.get(c["id"])
        if mine is None:
            copy = json.loads(json.dumps(c))
            out["comments"].append(copy)
            by_id[c["id"]] = copy
            continue
        thread = {t["id"]: t for t in mine["thread"]}
        for t in c["thread"]:
            thread.setdefault(t["id"], t)
        if (c.get("updated") or "") > (mine.get("updated") or ""):
            for key, value in c.items():
                if key != "thread":
                    mine[key] = json.loads(json.dumps(value))
        mine["thread"] = sorted(thread.values(), key=lambda t: t.get("date") or "")
    views = {v["id"]: v for v in out["views"] if "id" in v}
    for v in normalise(b)["views"]:
        views.setdefault(v.get("id"), v)
    out["views"] = list(views.values())
    out["comments"].sort(key=lambda c: c.get("created") or "")
    return out


def live(review):
    return [c for c in review["comments"] if not c.get("deleted")]


def reply(review, comment_id, author, text="", status=None, when=None):
    """Add a reply (and optionally a new status) to comment ``comment_id``. Returns the comment."""
    if status and status not in STATUSES:
        raise ValueError(f"Status must be one of {', '.join(STATUSES)}.")
    comment = next((c for c in review["comments"] if c["id"] == comment_id), None)
    if comment is None:
        raise KeyError(comment_id)
    when = when or datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    entry = {"id": str(uuid.uuid4()), "author": author, "date": when, "text": text}
    if status:
        entry["status"] = status
        comment["status"] = status
    comment["thread"].append(entry)
    comment["updated"] = when
    return comment


def write_review(page, out, review):
    """Write ``out``: the viewer page ``page`` with ``review`` as its comments (the page is not changed)."""
    with open(page, encoding="utf-8") as stream:
        text = stream.read()
    span = _block(text)
    if span is None:
        raise ValueError(f"{page} has no review block: make the scene again with this plugin version.")
    payload = json.dumps(review, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    with open(out, "w", encoding="utf-8") as stream:
        stream.write(text[:span[0]] + payload + text[span[1]:])
    return out


def rows(review):
    """One flat record per comment (the register), numbered as the viewer numbers them."""
    out = []
    for n, c in enumerate(live(review), 1):
        a = c.get("anchor") or {}
        world = a.get("world") or [None, None, None]
        rng = c.get("range") or {}
        last = c["thread"][-1] if c["thread"] else None
        out.append({
            "number": n, "id": c["id"], "status": c.get("status", ""), "priority": c.get("priority", ""),
            "category": c.get("category", ""), "title": c.get("title", ""), "comment": c.get("text", ""),
            "author": c.get("author", ""), "created": c.get("created", ""), "updated": c.get("updated", ""),
            "path": rng.get("path") or a.get("path") or "", "station": a.get("station"), "offset": a.get("offset"),
            "from_sta": rng.get("from"), "to_sta": rng.get("to"), "easting": world[0], "northing": world[1],
            "level": world[2], "surface": a.get("surface", ""), "replies": len(c["thread"]),
            "last_reply": f"{last['author']}: {last.get('text', '')}" + (f" [{last['status']}]" if last.get("status") else "")
            if last else "",
            "thread": "\n".join(f"{t.get('date', '')[:16]} {t.get('author', '')}: {t.get('text', '')}"
                                + (f" [{t['status']}]" if t.get("status") else "") for t in c["thread"]),
            "sketch": bool(c.get("markup")), "stretch": [tuple(p) for p in rng.get("points") or []],
        })
    return out
