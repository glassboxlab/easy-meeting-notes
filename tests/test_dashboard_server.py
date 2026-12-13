"""The dashboard over real HTTP, in demo mode: what a browser (or another website) gets."""

import csv
import datetime as dt
import http.client
import io
import json
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parent.parent), str(Path(__file__).resolve().parent)]
import dashboard  # noqa: E402
import process_meeting as pm  # noqa: E402


class DemoServer(unittest.TestCase):
    def setUp(self):
        # configure() points these at a throwaway folder; put them back afterwards.
        self.patches = [mock.patch.object(pm, name, getattr(pm, name)) for name in ("SUPPORT", "RECORDINGS", "HEALTH")]
        self.patches += [mock.patch.object(dashboard, name, getattr(dashboard, name)) for name in
                         ("PORT", "TRANSCRIPTS", "CONFIG_FILE", "TRUSTED_ORIGINS", "DEMO_MODE", "RECORDER")]
        for patch in self.patches:
            patch.start()
        self.server = dashboard.ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        self.port = self.server.server_address[1]
        dashboard.configure(port=self.port, demo=True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        for patch in reversed(self.patches):
            patch.stop()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Host": f"localhost:{self.port}", **(headers or {})}
        if body is not None:
            headers.setdefault("Content-Type", "application/json")
            body = json.dumps(body) if not isinstance(body, (bytes, str)) else body
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response, data

    def json(self, path, body=None, **kwargs):
        response, data = self.request("POST" if body is not None else "GET", path, body, **kwargs)
        return response.status, json.loads(data)

    def test_demo_has_meetings_moved_to_this_week(self):
        status, meetings = self.json("/api/meetings")
        self.assertEqual(status, 200)
        self.assertEqual(len(meetings), 5)
        yesterday = (dt.date.today() - dt.timedelta(days=1)).isoformat()
        self.assertEqual(meetings[0]["date"], yesterday)
        self.assertTrue(meetings[0]["id"].startswith(yesterday[:4] + "/" + yesterday))
        self.assertTrue(str(dashboard.TRANSCRIPTS).startswith(str(pm.SUPPORT.parent)))   # not the real folder
        _, status_ = self.json("/api/status")
        self.assertTrue(status_["demo"])

    def test_page_is_served(self):
        response, data = self.request("GET", "/")
        self.assertEqual(response.status, 200)
        self.assertIn(b"Easy Meeting Notes", data)

    def test_search_needs_every_word_and_keeps_phrases_whole(self):
        _, found = self.json("/api/meetings?q=csv+finance")
        self.assertEqual([m["name"] for m in found], ["Customer call: Northwind"])
        self.assertIn("finance", found[0]["snippet"].lower())
        _, found = self.json("/api/meetings?q=%22finance+csv%22")
        self.assertEqual(found, [])
        _, found = self.json("/api/meetings?q=PRIYA")
        self.assertGreaterEqual(len(found), 3)

    def test_export_a_meeting(self):
        _, meetings = self.json("/api/meetings")
        meeting = next(m for m in meetings if m["name"] == "Weekly product sync")
        response, data = self.request("GET", f"/api/export?format=md&id={meeting['id']}")
        self.assertEqual(response.status, 200)
        self.assertIn("attachment", response.getheader("Content-Disposition"))
        self.assertTrue(data.startswith(b"---\n"))
        response, data = self.request("GET", f"/api/export?format=txt&id={meeting['id']}")
        text = data.decode()
        self.assertTrue(text.startswith("Weekly product sync\n"))
        self.assertIn("[00:00:04] Maya Chen: Okay, let's start.", text)
        self.assertIn("[done] Maya Chen: share the test numbers", text)
        self.assertNotIn("**", text)
        self.assertNotIn("date:", text)
        self.assertIn(".txt", response.getheader("Content-Disposition"))
        response, _ = self.request("GET", "/api/export?format=txt&id=../../etc/passwd")
        self.assertEqual(response.status, 404)

    def test_export_action_items_as_csv(self):
        response, data = self.request("GET", "/api/export/actions.csv")
        self.assertEqual(response.status, 200)
        rows = list(csv.DictReader(io.StringIO(data.decode())))
        self.assertEqual(len(rows), 6)          # open items only
        self.assertEqual([r["due"] != "" for r in rows], [True] * 4 + [False] * 2)   # due dates first
        self.assertEqual(rows[0]["owner"], "Me")
        self.assertNotIn("(due", rows[0]["task"])
        _, data = self.request("GET", "/api/export/actions.csv?done=1&q=northwind")
        rows = list(csv.DictReader(io.StringIO(data.decode())))
        self.assertEqual({r["meeting"] for r in rows}, {"Customer call: Northwind"})
        self.assertEqual(len(rows), 2)

    def test_tick_an_item_whose_line_moved(self):
        _, meetings = self.json("/api/meetings")
        meeting = next(m for m in meetings if m["name"] == "Design review: settings page")
        item = meeting["actions"][1]
        # The page holds an old line number; the text still finds the item.
        status, result = self.json("/api/toggle", {"id": meeting["id"], "line": item["line"] - 1,
                                                   "text": item["text"], "done": True})
        self.assertEqual((status, result["done"], result["line"]), (200, True, item["line"]))
        status, result = self.json("/api/toggle", {"id": meeting["id"], "line": 0, "text": "no such item", "done": True})
        self.assertEqual(status, 404)

    def test_other_websites_and_hosts_are_refused(self):
        response, _ = self.request("GET", "/api/meetings", headers={"Host": "evil.example:80"})
        self.assertEqual(response.status, 403)
        status, _ = self.json("/api/delete", {"id": "x.md"}, headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 403)
        response, _ = self.request("POST", "/api/delete", body='{"id": "x.md"}', headers={"Content-Type": "text/plain"})
        self.assertEqual(response.status, 403)

    def test_recording_and_finder_are_off_in_the_demo(self):
        status, result = self.json("/api/record", {"action": "start"})
        self.assertEqual(status, 400)
        self.assertIn("demo", result["error"])
        status, result = self.json("/api/notes", {"id": self.json("/api/meetings")[1][1]["id"]})
        self.assertIn("demo", result["error"])

    def test_bad_requests_get_an_answer_not_a_dropped_connection(self):
        response, _ = self.request("POST", "/api/rename", body="{not json")
        self.assertEqual(response.status, 400)
        with mock.patch.dict(dashboard.POSTS, {"/api/rename": mock.Mock(side_effect=KeyError("boom"))}):
            status, result = self.json("/api/rename", {"id": "x"})
        self.assertEqual(status, 500)
        self.assertIn("boom", result["error"])

    def test_settings_are_the_demo_copy(self):
        status, result = self.json("/api/settings", {"myName": "Alex"})
        self.assertEqual((status, result["myName"]), (200, "Alex"))
        self.assertEqual(json.loads(dashboard.CONFIG_FILE.read_text())["myName"], "Alex")
        self.assertTrue(str(dashboard.CONFIG_FILE).startswith(str(pm.SUPPORT)))

    def test_broken_settings_file_is_a_warning_not_a_crash(self):
        dashboard.CONFIG_FILE.write_text("{oops")
        status, warnings = self.json("/api/health")
        self.assertEqual(status, 200)
        self.assertIn("settings file cannot be read", warnings[0]["title"])
        status, meetings = self.json("/api/meetings")
        self.assertEqual((status, len(meetings)), (200, 5))


class Parts(unittest.TestCase):
    def test_formulas_in_action_items_stay_text_in_the_csv(self):
        meeting = {"name": "M", "date": "2026-12-01", "id": "m.md",
                   "actions": [{"text": "=HYPERLINK(\"x\")", "done": False, "line": 1}]}
        with mock.patch.object(dashboard, "all_meetings", return_value=[meeting]):
            rows = list(csv.DictReader(io.StringIO(dashboard.actions_csv())))
        self.assertEqual(rows[0]["task"], "'=HYPERLINK(\"x\")")

    def test_snippet_cuts_at_words(self):
        text = "Their finance team needs invoices by cost centre.\n\n**[00:00:12] Omar:** Well, finance is fine here"
        self.assertEqual(dashboard.snippet(text, text.find("finance"), 4, 22), "finance team needs")
        self.assertTrue(dashboard.snippet(text, text.rfind("finance"), 22, 30).startswith("Omar: Well, finance"))

    def test_search_terms(self):
        self.assertEqual(dashboard.search_terms('CSV "cost centre"  export'), ["csv", "cost centre", "export"])

    def test_port_in_use_is_explained(self):
        with dashboard.ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler) as busy, \
                mock.patch.object(dashboard, "configure"), mock.patch.object(dashboard, "PORT", busy.server_address[1]):
            with self.assertRaises(SystemExit) as end:
                dashboard.main([])
        self.assertIn("--port", str(end.exception.code))


if __name__ == "__main__":
    unittest.main()
