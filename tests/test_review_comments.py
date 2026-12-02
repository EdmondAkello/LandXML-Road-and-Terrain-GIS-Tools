"""Review comments in the 3D viewer page: read, merge, answer and write them; the viewer embeds the review block."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if "landxml_plugin" not in sys.modules:
    spec = importlib.util.spec_from_file_location("landxml_plugin", ROOT / "__init__.py",
                                                  submodule_search_locations=[str(ROOT)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

from landxml_plugin.landxml import review_comments as rc  # noqa: E402


def comment(cid, title, updated, author="A", thread=(), **extra):
    return dict({"id": cid, "created": updated, "updated": updated, "author": author, "title": title, "text": "",
                 "category": "Geometry", "priority": "Medium", "status": "Open", "thread": list(thread),
                 "anchor": {"world": [500100.0, 9900200.0, 1503.2], "station": 120.0, "offset": -3.5, "path": "Road",
                            "surface": "Corridor Top"}}, **extra)


def page(folder, review, name="viewer.html"):
    """A minimal viewer page: the same review block (and scene CRS) as the real one."""
    path = os.path.join(folder, name)
    payload = json.dumps(review).replace("<", "\\u003c")
    with open(path, "w", encoding="utf-8") as stream:
        stream.write('<!doctype html><html><body><script id="scene-data" type="application/json">'
                     '{"crs":{"authid":"EPSG:32737","wkt":""},"title":"T"}</script>'
                     f'<script id="review-data" type="application/json">{payload}</script>'
                     '<script>if (t === "__REVIEW__") {}</script></body></html>')
    return path


class ReviewCommentsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_merge_keeps_every_comment_and_reply_and_the_newer_fields(self):
        one = {"comments": [comment("a", "Raise the sag", "2026-12-01T10:00:00Z",
                                    thread=[{"id": "r1", "author": "D", "date": "2026-12-01T11:00:00Z", "text": "OK"}])]}
        two = {"comments": [comment("a", "Raise the sag by 1.2 m", "2026-12-02T09:00:00Z", status="Resolved",
                                    thread=[{"id": "r2", "author": "R", "date": "2026-12-02T09:00:00Z", "text": "Done"}]),
                            comment("b", "Check the batter", "2026-12-02T08:00:00Z", author="B")]}
        merged = rc.merge(one, two)
        a = next(c for c in merged["comments"] if c["id"] == "a")
        self.assertEqual((a["title"], a["status"]), ("Raise the sag by 1.2 m", "Resolved"))
        self.assertEqual([t["id"] for t in a["thread"]], ["r1", "r2"])
        self.assertEqual(len(merged["comments"]), 2)
        self.assertEqual(rc.merge(merged, two), merged)                    # merging again changes nothing

    def test_answer_in_a_new_copy_and_read_back(self):
        source = page(self.folder, {"version": 1, "comments": [comment("a", "Raise </script> the sag", "2026-12-01T10:00:00Z")]})
        review = rc.read_review(source)
        rc.reply(review, "a", "Designer", "Raised in Rev B", "Answered")
        out = rc.write_review(source, os.path.join(self.folder, "answered.html"), review)
        again = rc.read_review(out)
        self.assertEqual(again["comments"][0]["status"], "Answered")
        self.assertEqual(again["comments"][0]["thread"][0]["author"], "Designer")
        self.assertEqual(again["comments"][0]["title"], "Raise </script> the sag")         # safe inside the script tag
        text = Path(out).read_text(encoding="utf-8")
        self.assertEqual(text.count("</script>"), 3)
        self.assertIn('if (t === "__REVIEW__")', text)                                     # the page's code untouched
        self.assertEqual(rc.read_review(source)["comments"][0]["thread"], [])             # the source is kept
        self.assertEqual(rc.scene_crs(source), "EPSG:32737")
        with self.assertRaises(ValueError):
            rc.reply(review, "a", "D", "", "Maybe")

    def test_rows_number_live_comments_and_carry_the_stretch(self):
        review = rc.normalise({"comments": [
            comment("a", "One", "2026-12-01T10:00:00Z"),
            comment("b", "Gone", "2026-12-01T11:00:00Z", deleted=True),
            comment("c", "Stretch", "2026-12-01T12:00:00Z",
                    range={"path": "Road", "from": 100.0, "to": 400.0, "points": [[1, 2, 3], [4, 5, 6]]})]})
        rows = rc.rows(review)
        self.assertEqual([(r["number"], r["title"]) for r in rows], [(1, "One"), (2, "Stretch")])
        self.assertEqual(rows[1]["stretch"], [(1, 2, 3), (4, 5, 6)])
        self.assertEqual((rows[1]["from_sta"], rows[1]["to_sta"]), (100.0, 400.0))

    def test_a_page_without_a_review_block_is_refused(self):
        path = os.path.join(self.folder, "old.html")
        Path(path).write_text("<html><script id='scene-data'>{}</script></html>", encoding="utf-8")
        with self.assertRaises(ValueError):
            rc.read_review(path)

    def test_the_viewer_template_has_one_review_block_and_the_writer_fills_only_it(self):
        template = (ROOT / "landxml" / "viewer.html").read_text(encoding="utf-8")
        self.assertEqual(template.count('<script id="review-data" type="application/json">__REVIEW__</script>'), 1)
        self.assertGreater(template.count("__REVIEW__"), 1)          # the viewer's own code names the placeholder too
        source = (ROOT / "landxml" / "scene_viewer.py").read_text(encoding="utf-8")
        self.assertIn('split(holder, 1)', source)


if __name__ == "__main__":
    unittest.main()
