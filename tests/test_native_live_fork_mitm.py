"""TF-06 NativeLiveForkAddon regression (FakeFlow; no injected upstream; no C1/C3 change)."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from cassetteagent.fork import ConnectionReset
from cassetteagent.native_live_fork_mitm import NativeLiveForkAddon
from cassetteagent.wal import WalWriter

TRIG = "http://127.0.0.1:18080/trigger"
L1 = "http://127.0.0.1:18080/live1"
L2 = "http://127.0.0.1:18080/live2"


class FakeHeaders(dict):
    def clear(self): super().clear()
    def __setitem__(self, k, v): super().__setitem__(k, v)


class FakeRequest:
    def __init__(self, url, method="GET", content=b""):
        self.url = url; self.method = method; self.headers = FakeHeaders(); self.content = content


class FakeResponse:
    def __init__(self, status_code=200, content=b"ok", headers=None):
        self.status_code = status_code; self.content = content; self.headers = headers or {}


class FakeFlow:
    def __init__(self, url, response=None, error=None):
        self.request = FakeRequest(url); self.response = response; self.error = error; self.killed = False
    def kill(self):
        self.killed = True


def _build_source(path: str) -> None:
    with WalWriter(path, run_id="r") as w:
        s1 = w.write_request(kind="http", method="GET", url=TRIG, body=None, step=1)
        w.write_response(parent_seq=s1, kind="http", status=200, body=b"a", step=1)
        s2 = w.write_request(kind="http", method="GET", url=L1, body=None, step=2)
        w.write_response(parent_seq=s2, kind="http", status=200, body=b"r2", step=2)
        s3 = w.write_request(kind="http", method="GET", url=L2, body=None, step=3)
        w.write_response(parent_seq=s3, kind="http", status=200, body=b"r3", step=3)


class NativeLiveForkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(); self.src = os.path.join(self.tmp, "s.wal")
        _build_source(self.src); self.before = Path(self.src).read_bytes()
        self.child = os.path.join(self.tmp, "child.wal")

    def _addon(self, **kw) -> NativeLiveForkAddon:
        return NativeLiveForkAddon(self.src, at=1, child_wal=self.child, trigger_url_substring="/trigger", **kw)

    def test_native_rewrite_and_record_sequential_and_atomic(self) -> None:
        a = self._addon()
        trig = FakeFlow(TRIG)
        a.request(trig)
        # native forwarding: flow.request rewritten to first N+1; no synthetic response; no injected upstream
        self.assertEqual(trig.request.url, L1)
        self.assertIsNone(trig.response)
        # actual forwarded responses recorded; sequential incoming forwarded + recorded
        trig.response = FakeResponse(200, b"live1")
        a.response(trig)
        f2 = FakeFlow(L2)
        a.request(f2)
        f2.response = FakeResponse(201, b"live2")
        a.response(f2)
        a.done()
        # original byte-for-byte unchanged
        self.assertEqual(Path(self.src).read_bytes(), self.before)
        raw = [json.loads(l) for l in Path(self.child).read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertEqual([r["seq"] for r in raw], list(range(len(raw))))   # ordered sequence
        resp = [r for r in raw if r["phase"] == "response"]
        statuses = [(r.get("response") or {}).get("status") for r in resp]
        self.assertIn(200, statuses); self.assertIn(201, statuses)         # actual live responses recorded
        # forked_from in-band on first request
        self.assertEqual(raw[0]["forked_from"]["step"], 1)
        self.assertEqual(raw[0]["forked_from"]["wal_sha256"], a.original_sha256)
        self.assertEqual(a.errors, [])

    def test_live_post_gets_idempotency_key_get_does_not(self) -> None:
        p = os.path.join(self.tmp, "post_src.wal")
        with WalWriter(p, run_id="r") as w:
            s1 = w.write_request(kind="http", method="GET", url=TRIG, body=None, step=1)
            w.write_response(parent_seq=s1, kind="http", status=200, body=b"a", step=1)
            s2 = w.write_request(kind="http", method="POST", url=L1, body=b"pay", step=2)
            w.write_response(parent_seq=s2, kind="http", status=200, body=b"r2", step=2)
            s3 = w.write_request(kind="http", method="GET", url=L2, body=None, step=3)
            w.write_response(parent_seq=s3, kind="http", status=200, body=b"r3", step=3)
        child = os.path.join(self.tmp, "post_child.wal")
        a = NativeLiveForkAddon(p, at=1, child_wal=child, trigger_url_substring="/trigger")
        trig = FakeFlow(TRIG)
        a.request(trig)  # rewritten to recorded POST; key injected before native forwarding
        self.assertEqual(trig.request.method, "POST")
        idem = trig.request.headers.get("Idempotency-Key")
        self.assertTrue(idem)
        trig.response = FakeResponse(201, b"live1")
        a.response(trig)
        f2 = FakeFlow(L2)
        a.request(f2)
        self.assertNotIn("Idempotency-Key", f2.request.headers)  # safe GET untouched
        f2.response = FakeResponse(200, b"live2")
        a.response(f2)
        a.done()
        raw = [json.loads(l) for l in Path(child).read_text(encoding="utf-8").splitlines() if l.strip()]
        post_req = next(r for r in raw if r.get("request", {}).get("method") == "POST")
        self.assertEqual(post_req["request"]["headers"].get("Idempotency-Key"), idem)  # recorded as forwarded
        self.assertEqual(a.errors, [])

    def test_recorded_error_in_prefix_connection_reset(self) -> None:
        # source with recorded error in prefix before N
        p = os.path.join(self.tmp, "err.wal")
        with WalWriter(p, run_id="r") as w:
            s1 = w.write_request(kind="http", method="GET", url=TRIG, body=None, step=1)
            w.write_response(parent_seq=s1, kind="http", status=200, body=b"a", step=1,
                             error={"type": "timeout", "message": "boom"})
            s2 = w.write_request(kind="http", method="GET", url=L1, body=None, step=2)
            w.write_response(parent_seq=s2, kind="http", status=200, body=b"b", step=2)
        a = NativeLiveForkAddon(p, at=2, child_wal=os.path.join(self.tmp, "c.wal"))
        before = Path(p).read_bytes()
        flow = FakeFlow(TRIG)
        with self.assertRaises(ConnectionReset):
            a.request(flow)
        self.assertEqual(Path(p).read_bytes(), before)   # original unchanged
        self.assertFalse(os.path.lexists(os.path.join(self.tmp, "c.wal")))  # partial child cleaned
        self.assertTrue(flow.killed)                     # mitmproxy forwarding prevented; no fake success
        self.assertIsNone(flow.response)                 # no synthetic success response

    def test_trigger_filter(self) -> None:
        a = self._addon()
        f = FakeFlow(L1)
        a.request(f)
        self.assertFalse(a._started)   # filtered; no scaffold; no rewrite

    def test_existing_child_wal_not_overwritten(self) -> None:
        with open(self.child, "wb") as fh:
            fh.write(b"PREEXISTING")
        a = self._addon()
        a.request(FakeFlow(TRIG))
        a.done()
        with open(self.child, "rb") as fh:
            self.assertEqual(fh.read(), b"PREEXISTING")
        self.assertTrue(a.errors)                     # no-overwrite failure recorded

    def test_begin_failure_kills_flow_and_cleans_child(self) -> None:
        from unittest import mock
        import cassetteagent.native_live_fork_mitm as n
        a = self._addon()
        flow = FakeFlow(TRIG)
        with mock.patch.object(n, "_calls_after_boundary", side_effect=RuntimeError("boom")):
            a.request(flow)
        self.assertTrue(flow.killed)                  # never silently forwards after fork setup failure
        self.assertFalse(os.path.lexists(self.child))
        self.assertTrue(a.errors)


    # TF-10: deterministic live assign_step; no prefix/live collision; failed flow doesn't corrupt; child replays ordered.
    def test_tf10_assign_step_sequential_and_failure(self) -> None:
        p = os.path.join(self.tmp, "s.wal"); src_child = self.child
        with WalWriter(p, run_id="r") as w:
            s1 = w.write_request(kind="http", method="GET", url=TRIG, body=None, step=1)
            w.write_response(parent_seq=s1, kind="http", status=200, body=b"a", step=1)
            s2 = w.write_request(kind="http", method="GET", url=L1, body=None, step=2)
            w.write_response(parent_seq=s2, kind="http", status=200, body=b"1", step=2)
            s3 = w.write_request(kind="http", method="GET", url=L2, body=None, step=3)
            w.write_response(parent_seq=s3, kind="http", status=200, body=b"2", step=3)
        before = Path(p).read_bytes()
        a = NativeLiveForkAddon(p, at=1, child_wal=src_child, trigger_url_substring="/trigger")
        def live(url, *, status=200, body=b"x", error=None):
            f = FakeFlow(url, error=error)
            a.request(f)
            if error is None:
                f.response = FakeResponse(status, body)
                a.response(f)
            else:
                a.error(f)
        a.request(FakeFlow(TRIG))
        live(L1)                                                    # N+1
        live(L2)                                                    # N+2
        live(L1, error="boom")                                       # failed/interrupted flow
        live(L2, body=b"y")                                         # retry after failure
        a.done()
        raw = [json.loads(l) for l in Path(src_child).read_text(encoding="utf-8").splitlines() if l.strip()]
        reqs = [r for r in raw if r["phase"] == "request"]
        steps = [r["step"] for r in reqs]
        # deterministic; Step N (==at==1) then live N+1,N+2,... ; no collision; seq ordered
        self.assertEqual(steps, sorted(steps))
        self.assertEqual(len(steps), len(set(steps)))
        self.assertEqual(steps, [1, 2, 3, 4, 5, 6])  # Step N then every live flow (incl. failed/retry)
        # request/response pairs keep ordered seq + parent linkage
        seqs = [r["seq"] for r in raw]
        self.assertEqual(seqs, sorted(seqs))
        self.assertEqual(seqs, list(range(len(seqs))))
        # original unchanged
        self.assertEqual(Path(p).read_bytes(), before)
        # child replays in expected order
        from cassetteagent.wal import read_records, pair_calls
        calls = pair_calls(list(read_records(src_child)))
        self.assertEqual([c.request.step for c in calls], sorted(c.request.step for c in calls))
        self.assertEqual([c.request.seq for c in calls], sorted(c.request.seq for c in calls))

    def test_binary_step_n_body_preserved_in_child_wal(self) -> None:
        import base64
        from cassetteagent.wal import read_records
        p = os.path.join(self.tmp, "bin.wal"); raw = b"\xff\x00\xfeBINARY"
        with WalWriter(p, run_id="r") as w:
            s = w.write_request(kind="http", method="POST", url=TRIG, body=raw, step=1)
            w.write_response(parent_seq=s, kind="http", status=200, body=b"ok", step=1)
        child = os.path.join(self.tmp, "bin-child.wal")
        a = NativeLiveForkAddon(p, at=1, child_wal=child, trigger_url_substring="/trigger")
        a.request(FakeFlow(TRIG)); a.done()
        req = next(r for r in read_records(child) if r.phase == "request")
        self.assertEqual(req.request.body_encoding, "base64")
        self.assertEqual(base64.b64decode(req.request.body), raw)

    def test_native_and_injected_upstream_forwarding_consistent(self) -> None:
        from cassetteagent.live_fork import LiveResponse, live_fork
        src = os.path.join(self.tmp, "cons.wal")
        with WalWriter(src, run_id="r") as w:
            s1 = w.write_request(kind="http", method="POST", url=TRIG, body=b"b1", step=1)
            w.write_response(parent_seq=s1, kind="http", status=200, body=b"r1", step=1)
            s2 = w.write_request(kind="http", method="POST", url=L1, body=b"b2", step=2)
            w.write_response(parent_seq=s2, kind="http", status=200, body=b"r2", step=2)
            s3 = w.write_request(kind="http", method="POST", url=L2, body=b"b3", step=3)
            w.write_response(parent_seq=s3, kind="http", status=200, body=b"r3", step=3)
        seen: list[tuple[str, str, bytes]] = []
        def upstream(method, url, headers, body):
            seen.append((method, url, body))
            return LiveResponse(200, {}, b"ok")
        live_fork(src, at=1, upstream=upstream, child_wal=os.path.join(self.tmp, "live.wal"))
        a = NativeLiveForkAddon(src, at=1, child_wal=os.path.join(self.tmp, "native.wal"),
                                trigger_url_substring="/trigger")
        f1 = FakeFlow(TRIG); a.request(f1)
        native_seen = [(f1.request.method, f1.request.url, f1.request.content)]
        f2 = FakeFlow(L2)
        f2.request.method = "POST"; f2.request.content = b"b3"
        a.request(f2)
        native_seen.append((f2.request.method, f2.request.url, f2.request.content))
        f2.response = FakeResponse(200, b"x")
        a.response(f2); a.done()
        self.assertEqual(seen, native_seen)      # same N+1.. requests on both forwarding paths


if __name__ == "__main__":
    unittest.main()

# --- real mitmdump + local fake upstream integration (skipped if mitmdump unavailable) ---
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import http.server

MITMDUMP = os.environ.get("MITMDUMP") or shutil.which("mitmdump")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@unittest.skipUnless(MITMDUMP, "mitmdump not available")
class RealMitmdumpRuntimeTests(unittest.TestCase):
    def test_native_mitmdump_forwards_and_records_child(self) -> None:
        tmp = tempfile.mkdtemp(); src = os.path.join(tmp, "s.wal")
        child = os.path.join(tmp, "child.wal")
        log_path = os.path.join(tmp, "mitmdump.log")
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        port = _free_port()
        proxy_port = _free_port()

        hits = {"n": 0}
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits["n"] += 1; body = b"ok"
                self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
            def log_message(self, *a): pass
        srv = http.server.HTTPServer(("127.0.0.1", port), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        # recorded N+1/N+2 point at local fake upstream; trigger recorded at N points at /trigger on same server
        with WalWriter(src, run_id="r") as w:
            s1 = w.write_request(kind="http", method="GET", url=f"http://127.0.0.1:{port}/trigger", body=None, step=1)
            w.write_response(parent_seq=s1, kind="http", status=200, body=b"a", step=1)
            s2 = w.write_request(kind="http", method="GET", url=f"http://127.0.0.1:{port}/live1", body=None, step=2)
            w.write_response(parent_seq=s2, kind="http", status=200, body=b"r2", step=2)
            s3 = w.write_request(kind="http", method="GET", url=f"http://127.0.0.1:{port}/live2", body=None, step=3)
            w.write_response(parent_seq=s3, kind="http", status=200, body=b"r3", step=3)
        with open(src, "rb") as fh:
            before = fh.read()

        entry = os.path.join(tmp, "entry.py")
        with open(entry, "w") as fh:
            fh.write(
                "from cassetteagent.native_live_fork_mitm import NativeLiveForkAddon\n"
                "class _Diag(NativeLiveForkAddon):\n"
                "    def done(self):\n"
                "        super().done(); print('ADDON_DONE_ERRORS', self.errors, flush=True)\n"
                f"addons = [_Diag({src!r}, at=1, child_wal={child!r}, trigger_url_substring='/trigger')]\n"
            )
        env = dict(os.environ, PYTHONPATH=repo + os.pathsep + os.environ.get("PYTHONPATH", ""))
        with open(log_path, "wb") as log:
            proc = subprocess.Popen([MITMDUMP, "-s", entry, "--listen-host", "127.0.0.1", "--listen-port", str(proxy_port)],
                                    stdout=log, stderr=log, env=env,
                                    creationflags=(getattr(subprocess, "CREATE_NEW_CONSOLE", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)))

        def logtail() -> str:
            try:
                with open(log_path, "rb") as fh:
                    return fh.read()[-2000:].decode("utf-8", "replace")
            except OSError:
                return ""

        try:
            deadline = time.time() + 30
            ready = False
            while time.time() < deadline:
                if proc.poll() is not None:
                    break
                try:
                    with socket.create_connection(("127.0.0.1", proxy_port), timeout=0.5):
                        ready = True
                        break
                except OSError:
                    time.sleep(0.2)
            self.assertTrue(ready, f"mitmdump did not become ready:\n{logtail()}")
            import urllib.request
            def via_proxy(url):
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": f"http://127.0.0.1:{proxy_port}"}))
                try:
                    return opener.open(url, timeout=15).status
                except Exception:
                    return 0
            s_trig = via_proxy(f"http://127.0.0.1:{port}/trigger")
            s2 = via_proxy(f"http://127.0.0.1:{port}/live2")
            time.sleep(0.5)          # let the response hook flush before shutdown
        finally:
            try:
                if os.name == "nt":
                    # Windows terminate() is a hard kill that skips mitmproxy's
                    # graceful shutdown (addon done() finalizes the child WAL);
                    # SIGINT (Ctrl+C) in its own process group is the graceful path.
                    proc.send_signal(signal.SIGINT)
                else:
                    proc.terminate()
            except Exception:
                pass
            try: proc.wait(timeout=10)
            except Exception: proc.kill()
            srv.shutdown()
            srv.server_close()

        self.assertEqual(s_trig, 200, logtail())
        self.assertEqual(s2, 200, logtail())
        self.assertTrue(os.path.exists(child), logtail())
        self.assertEqual(Path(src).read_bytes(), before)   # original WAL byte-identical
        raw = [json.loads(l) for l in Path(child).read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertGreaterEqual(len(raw), 4)               # step N + at least 2 live request/response pairs
        self.assertIn("forked_from", raw[0])
        self.assertGreaterEqual(hits["n"], 2)              # native upstream hits
