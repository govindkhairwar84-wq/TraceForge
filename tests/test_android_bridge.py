"""Tests for the Android demo bridge (android-demo/app/src/main/python).

The bridge is plain Python on top of the cassetteagent library, so it can be
tested on any platform with stdlib unittest. These tests lock in the
redaction guarantees the phone app relies on: report exports and detail
views must never leak header values.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
BRIDGE_PATH = ROOT / "android-demo" / "app" / "src" / "main" / "python" / "cassetteagent_bridge.py"

spec = importlib.util.spec_from_file_location("cassetteagent_bridge", BRIDGE_PATH)
bridge = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(bridge)

from cassetteagent import WalWriter  # noqa: E402


def _make_wal(directory: str) -> str:
    path = os.path.join(directory, "sample.wal")
    with WalWriter(path, run_id="test-run") as wal:
        s1 = wal.write_request(
            kind="llm",
            method="POST",
            url="https://api.example.com/v1/chat",
            body=b'{"messages":[{"role":"user","content":"hi"}]}',
            headers={"Authorization": "Bearer TOP-SECRET-KEY"},
        )
        wal.write_response(
            parent_seq=s1, kind="llm", status=200,
            body=b'{"answer":"hello"}', duration_ms=12.0,
        )
        wal.write_request(kind="http", method="GET", url="https://example.com/other")
    return path


class BridgeInspectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.wal = _make_wal(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_inspect_lists_entries(self):
        out = bridge.inspect_wal(self.wal)
        self.assertIn("entries: 2", out)
        self.assertIn("#1 POST https://api.example.com/v1/chat -> 200", out)
        self.assertIn("#2 GET https://example.com/other -> pending", out)

    def test_inspect_selected_redacts_header_value(self):
        out = bridge.inspect_wal(self.wal, 1)
        self.assertIn("Authorization: [REDACTED]", out)
        self.assertNotIn("TOP-SECRET-KEY", out)

    def test_inspect_selected_unknown_index_is_safe(self):
        out = bridge.inspect_wal(self.wal, 99)
        self.assertIn("entries: 2", out)


class BridgeExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.wal = _make_wal(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_export_writes_markdown_without_secrets_or_bodies(self):
        out_path = os.path.join(self.tmp.name, "report.md")
        written = bridge.export_report(self.wal, out_path)
        self.assertEqual(written, out_path)
        md = Path(out_path).read_text(encoding="utf-8")
        self.assertIn("# CassetteAgent trace report", md)
        self.assertIn("POST", md)
        self.assertIn("https://api.example.com/v1/chat", md)
        self.assertNotIn("TOP-SECRET-KEY", md)
        # Bodies are never rendered into reports.
        self.assertNotIn("hello", md)


class BridgeSearchAndListTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.wal = _make_wal(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_search_filters_by_url_substring(self):
        out = bridge.inspect_wal_search(self.wal, "other")
        self.assertIn("#2", out)
        self.assertNotIn("#1 POST", out)

    def test_search_no_match(self):
        out = bridge.inspect_wal_search(self.wal, "zzz-no-match")
        self.assertIn("no matches", out)

    def test_list_wals_sorted_newest_first(self):
        p2 = os.path.join(self.tmp.name, "newer.wal")
        with WalWriter(p2, run_id="r2") as wal:
            s = wal.write_request(kind="http", method="GET", url="https://example.com/")
            wal.write_response(parent_seq=s, kind="http", status=200, body=b"ok", duration_ms=1.0)
        # Force an unambiguous mtime order (both files may share a second).
        os.utime(self.wal, (1000000000, 1000000000))
        os.utime(p2, (2000000000, 2000000000))
        names = bridge.list_download_wals(self.tmp.name)
        self.assertEqual(names[0], "newer.wal")
        self.assertIn("sample.wal", names)


class BridgeStatsReplayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.wal = _make_wal(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_stats_counts_status_and_hosts(self):
        out = bridge.wal_stats(self.wal)
        self.assertIn("entries: 2", out)
        self.assertIn("200: 1", out)
        self.assertIn("api.example.com: 1", out)
        self.assertNotIn("TOP-SECRET-KEY", out)

    def test_replay_check_hits_recorded_call(self):
        body = b'{"messages":[{"role":"user","content":"hi"}]}'
        out = bridge.replay_check(
            self.wal, "POST", "https://api.example.com/v1/chat", body.decode())
        self.assertIn("status: 200", out)
        self.assertNotIn("TOP-SECRET-KEY", out)

    def test_replay_check_miss_is_reported(self):
        out = bridge.replay_check(self.wal, "GET", "https://nope.example/x", "")
        self.assertIn("MISS", out)


class BridgeExportWalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.wal = _make_wal(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_export_writes_regression_wal_without_request_bodies_or_secrets(self):
        out = os.path.join(self.tmp.name, "regression.wal")
        summary = bridge.export_regression_wal(self.wal, out)
        self.assertIn("exported:", summary)
        raw = Path(out).read_text(encoding="utf-8")
        self.assertNotIn("TOP-SECRET-KEY", raw)
        # Request bodies are stripped by default (CLI export policy).
        self.assertNotIn('"content":"hi"', raw)


if __name__ == "__main__":
    unittest.main()
