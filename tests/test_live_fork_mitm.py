"""C2.6 focused: LiveForkAddon triggers live_fork once inside addon flow (no mitmproxy needed)."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from cassetteagent.live_fork import LiveResponse
from cassetteagent.live_fork_mitm import LiveForkAddon
from cassetteagent.wal import WalWriter

URL1 = "https://api.example.com/1"
URL2 = "https://api.example.com/2"


class FakeReq:
    def __init__(self, url): self.url = url; self.method = "GET"; self.headers = {}; self.raw_content = b""


class FakeFlow:
    def __init__(self, url): self.request = FakeReq(url); self.response = None; self.error = None


def _src(path: str) -> None:
    with WalWriter(path, run_id="r") as w:
        s1 = w.write_request(kind="http", method="GET", url=URL1, body=None, step=1)
        w.write_response(parent_seq=s1, kind="http", status=200, body=b"a", step=1)
        s2 = w.write_request(kind="http", method="GET", url=URL2, body=None, step=2)
        w.write_response(parent_seq=s2, kind="http", status=200, body=b"b", step=2)


class LiveForkAddonTests(unittest.TestCase):
    def test_triggers_once_and_does_not_crash(self) -> None:
        tmp = tempfile.mkdtemp()
        src = os.path.join(tmp, "s.wal"); _src(src)
        before = Path(src).read_bytes()
        child = os.path.join(tmp, "child.wal")
        called = []
        def upstream(method, url, headers, body):
            called.append(url); return LiveResponse(200, {}, b"live")
        a = LiveForkAddon(src, at=1, upstream=upstream, child_wal=child)
        a.request(FakeFlow(URL1))
        self.assertTrue(a.is_done)
        self.assertIsNotNone(a.result)
        assert a.result is not None
        self.assertEqual(a.result.live_calls, 1)
        self.assertTrue(a.result.original_unchanged)
        self.assertEqual(Path(src).read_bytes(), before)  # original WAL unchanged
        n = len(called)
        a.request(FakeFlow(URL1))  # no second trigger
        self.assertEqual(len(called), n)
        self.assertEqual(a.errors, [])

    def test_trigger_url_filter_and_error_capture(self) -> None:
        tmp = tempfile.mkdtemp()
        src = os.path.join(tmp, "s.wal"); _src(src)
        a = LiveForkAddon(src, at=1, upstream=lambda *x: LiveResponse(200, {}, b"x"),
                          child_wal=os.path.join(tmp, "c.wal"), trigger_url_substring="/nomatch")
        a.request(FakeFlow(URL1))
        self.assertFalse(a.is_done)  # filtered out
        # bad source -> error captured, proxy not crashed
        b = LiveForkAddon(os.path.join(tmp, "nope.wal"), at=1, upstream=lambda *x: LiveResponse(200, {}, b"x"),
                          child_wal=os.path.join(tmp, "c2.wal"))
        b.request(FakeFlow(URL1))
        self.assertFalse(b.is_done)
        self.assertEqual(len(b.errors), 1)


if __name__ == "__main__":
    unittest.main()
