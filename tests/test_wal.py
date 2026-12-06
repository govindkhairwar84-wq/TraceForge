"""Tests for agentcassette.wal — versioned append-only JSONL WAL, request-first / response-later."""
from __future__ import annotations

import json
import os
import tempfile
import unittest

from agentcassette.wal import (
    REQUEST_PHASE,
    RESPONSE_PHASE,
    WAL_VERSION,
    WalResponse,
    WalSchemaError,
    WalWriter,
    encode_body,
    load_calls,
    match_key,
    pair_calls,
    read_records,
    record_from_dict,
    sha256_hex,
)

URL = "https://api.anthropic.com/v1/messages"
BODY = b'{"messages":[]}'


class TmpCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "run.wal")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def lines(self) -> list[dict]:
        with open(self.path, encoding="utf-8") as fh:
            return [json.loads(s) for s in fh.read().splitlines() if s.strip()]


class RequestFirstResponseLaterTests(TmpCase):
    def test_request_written_before_response_appended(self) -> None:
        w = WalWriter(self.path, run_id="r")
        seq = w.write_request(kind="llm", method="POST", url=URL, body=BODY)
        # request line is flushed BEFORE any response exists
        after_request = self.lines()
        self.assertEqual(len(after_request), 1)
        self.assertEqual(after_request[0]["phase"], REQUEST_PHASE)
        self.assertEqual(after_request[0]["seq"], 0)
        self.assertEqual(seq, 0)
        w.write_response(parent_seq=seq, kind="llm", status=200, body=b'{"ok":true}', duration_ms=12.5)
        w.close()

        lines = self.lines()
        self.assertEqual(len(lines), 2)
        first, second = lines
        # ordering: request first, response later
        self.assertEqual(first["phase"], REQUEST_PHASE)
        self.assertEqual(second["phase"], RESPONSE_PHASE)
        self.assertEqual(second["parent_seq"], first["seq"])
        self.assertEqual(second["seq"], first["seq"] + 1)
        # versioned
        self.assertEqual(first["v"], WAL_VERSION)
        self.assertEqual(second["v"], WAL_VERSION)
        # response payload
        self.assertEqual(second["response"]["status"], 200)
        self.assertEqual(second["response"]["body"], '{"ok":true}')
        self.assertEqual(second["duration_ms"], 12.5)
        self.assertIsNone(second["error"])

    def test_request_fields_and_body_hash(self) -> None:
        with WalWriter(self.path, run_id="r") as w:
            w.write_request(kind="llm", method="POST", url=URL,
                            headers={"content-type": "application/json"}, body=BODY, step=3)
        rec = self.lines()[0]
        req = rec["request"]
        self.assertEqual(req["method"], "POST")
        self.assertEqual(req["url"], URL)
        self.assertEqual(req["headers"], {"content-type": "application/json"})
        self.assertEqual(req["body"], '{"messages":[]}')
        self.assertEqual(req["body_encoding"], "utf-8")
        self.assertEqual(req["body_sha256"], sha256_hex(BODY))
        self.assertEqual(rec["step"], 3)
        self.assertEqual(rec["kind"], "llm")

    def test_binary_body_is_base64_with_raw_sha(self) -> None:
        raw = b"\xff\x00\xfe\x10"
        with WalWriter(self.path, run_id="r") as w:
            w.write_request(kind="http", method="POST", url="https://x/y", body=raw)
        req = self.lines()[0]["request"]
        self.assertEqual(req["body_encoding"], "base64")
        self.assertEqual(req["body_sha256"], sha256_hex(raw))
        import base64
        self.assertEqual(base64.b64decode(req["body"]), raw)

    def test_error_response_allows_null_response(self) -> None:
        with WalWriter(self.path, run_id="r") as w:
            seq = w.write_request(kind="http", method="GET", url="https://x")
            w.write_response(parent_seq=seq, kind="http", response=None,
                             error={"type": "timeout", "message": "read timed out"}, duration_ms=5000.0)
        resp = self.lines()[1]
        self.assertIsNone(resp["response"])
        self.assertEqual(resp["error"], {"type": "timeout", "message": "read timed out"})

    def test_writer_rejects_schema_invalid_step_status_duration(self) -> None:
        with WalWriter(self.path, run_id="r") as w:
            with self.assertRaises(WalSchemaError):
                w.write_request(kind="http", method="GET", url="https://x", step=True)  # bool is not a step
            seq = w.write_request(kind="http", method="GET", url="https://x")
            with self.assertRaises(WalSchemaError):
                w.write_response(parent_seq=seq, kind="http", status="200")             # not an int
            with self.assertRaises(WalSchemaError):
                w.write_response(parent_seq=seq, kind="http", duration_ms=True)         # bool is not a duration
            with self.assertRaises(WalSchemaError):
                w.write_response(parent_seq=seq, kind="http", response=WalResponse(body_encoding="rot13"))
            w.write_response(parent_seq=seq, kind="http", status=200, duration_ms=1.5, step=0)

    def test_response_seq_must_be_greater_than_parent_seq(self) -> None:
        with WalWriter(self.path, run_id="r") as w:
            seq = w.write_request(kind="http", method="GET", url="https://x")
            with self.assertRaises(WalSchemaError):
                w.write_response(parent_seq=seq + 1, kind="http", status=200)  # not an earlier request
            w.write_response(parent_seq=seq, kind="http", status=200)

    def test_reader_rejects_response_seq_not_after_parent(self) -> None:
        with WalWriter(self.path, run_id="r") as w:
            w.write_request(kind="http", method="GET", url="https://x")
        line = {"v": 1, "seq": 0, "ts": "t", "run_id": "r", "kind": "http",
                "phase": "response", "parent_seq": 0, "response": None,
                "duration_ms": None, "error": None, "step": None}
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")
        with self.assertRaises(WalSchemaError):
            list(read_records(self.path))

    def test_explicit_response_object_headers_are_redacted(self) -> None:
        with WalWriter(self.path, run_id="r", sensitive_headers={"authorization"}) as w:
            seq = w.write_request(kind="http", method="GET", url="https://x")
            w.write_response(parent_seq=seq, kind="http",
                             response=WalResponse(status=200, headers={"authorization": "secret-token"}, body="ok"))
        resp = self.lines()[1]["response"]
        self.assertEqual(resp["headers"]["authorization"], "[REDACTED]")
        self.assertNotIn("secret-token", json.dumps(self.lines()))

    def test_append_only_recovers_seq_on_reopen(self) -> None:
        with WalWriter(self.path, run_id="r") as w:
            w.write_request(kind="http", method="GET", url="https://x")
        with WalWriter(self.path, run_id="r2") as w:
            seq = w.write_request(kind="http", method="GET", url="https://y")
        self.assertEqual(seq, 1)  # continues, does not rewrite
        lines = self.lines()
        self.assertEqual(len(lines), 2)
        self.assertEqual([l["seq"] for l in lines], [0, 1])

    def test_append_tolerates_partial_trailing_line_on_recover(self) -> None:
        with WalWriter(self.path, run_id="r") as w:
            w.write_request(kind="http", method="GET", url="https://x")
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write('{"v":1,"seq":99,"phase":"req')  # crash mid-write, no newline
        with WalWriter(self.path, run_id="r") as w:
            seq = w.write_request(kind="http", method="GET", url="https://z")
        self.assertEqual(seq, 1)  # partial line ignored for seq recovery

    def test_append_after_partial_trailing_line_is_readable(self) -> None:
        with WalWriter(self.path, run_id="r") as w:
            w.write_request(kind="http", method="GET", url="https://x")
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write('{"v":1,"seq":99,"phase":"req')  # crash mid-write, no newline
        with WalWriter(self.path, run_id="r") as w:
            seq = w.write_request(kind="http", method="GET", url="https://z")
        self.assertEqual(seq, 1)
        calls = load_calls(self.path)                 # the appended record must be readable
        self.assertEqual([c.request.seq for c in calls], [0, 1])
        self.assertEqual([c.request.request.url for c in calls], ["https://x", "https://z"])

    def test_reopen_preserves_complete_record_missing_final_newline(self) -> None:
        with WalWriter(self.path, run_id="r") as w:
            w.write_request(kind="http", method="GET", url="https://x")
        with open(self.path, "rb") as fh:
            data = fh.read()
        self.assertTrue(data.endswith(b"\n"))
        with open(self.path, "wb") as fh:
            fh.write(data[:-1])                       # complete JSON record, newline lost
        with WalWriter(self.path, run_id="r2") as w:
            seq = w.write_request(kind="http", method="GET", url="https://y")
        self.assertEqual(seq, 1)                     # first record preserved and counted
        calls = load_calls(self.path)
        self.assertEqual([c.request.request.url for c in calls], ["https://x", "https://y"])

    def test_reader_ignores_partial_trailing_line(self) -> None:
        with WalWriter(self.path, run_id="r") as w:
            w.write_request(kind="http", method="GET", url="https://x")
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write('{"v":1,"seq":99')               # crash mid-write, no newline
        recs = list(read_records(self.path))
        self.assertEqual([r.seq for r in recs], [0])

    def test_reader_still_rejects_complete_corrupt_line(self) -> None:
        with WalWriter(self.path, run_id="r") as w:
            w.write_request(kind="http", method="GET", url="https://x")
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write("not-json\n")                    # complete corrupt line: not tolerated
        with self.assertRaises(WalSchemaError):
            list(read_records(self.path))


class PairingTests(TmpCase):
    def test_pair_calls_request_first(self) -> None:
        with WalWriter(self.path, run_id="r") as w:
            a = w.write_request(kind="llm", method="POST", url=URL, body=BODY, step=0)
            w.write_response(parent_seq=a, kind="llm", status=200, body=b"{}", duration_ms=1.0)
            b = w.write_request(kind="tool", method="POST", url="https://tool/run", body=b"{}", step=1)
            w.write_response(parent_seq=b, kind="tool", status=200, body=b"ok", duration_ms=2.0)
        calls = load_calls(self.path)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].request.seq, 0)
        self.assertIsNotNone(calls[0].response)
        assert calls[0].response is not None
        self.assertEqual(calls[0].response.parent_seq, 0)
        self.assertEqual(calls[1].request.kind, "tool")
        # ordering preserved: request before its response in the raw stream
        raw = list(read_records(self.path))
        self.assertEqual([r.phase for r in raw], ["request", "response", "request", "response"])

    def test_request_without_response_pairs_none(self) -> None:
        with WalWriter(self.path, run_id="r") as w:
            w.write_request(kind="http", method="GET", url="https://x")
        calls = load_calls(self.path)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(calls[0].response)

    def test_response_must_match_request_kind_and_run(self) -> None:
        with WalWriter(self.path, run_id="r") as w:
            seq = w.write_request(kind="http", method="GET", url="https://x")
            w.write_response(parent_seq=seq, kind="llm", status=200)   # wrong kind
        with self.assertRaises(WalSchemaError):
            load_calls(self.path)

    def test_orphan_response_raises(self) -> None:
        line = {"v": 1, "seq": 0, "ts": "t", "run_id": "r", "kind": "http",
                "phase": "response", "parent_seq": 7, "response": None, "duration_ms": None, "error": None, "step": None}
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")
        with self.assertRaises(WalSchemaError):
            load_calls(self.path)

    def test_duplicate_seq_raises(self) -> None:
        req = {"v": 1, "seq": 0, "ts": "t", "run_id": "r", "kind": "http", "phase": "request",
               "step": None, "request": {"method": "GET", "url": "https://x", "headers": {}, "body": None,
                                         "body_encoding": "utf-8", "body_sha256": None}}
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(req) + "\n" + json.dumps(req) + "\n")
        with self.assertRaises(WalSchemaError):
            load_calls(self.path)

    def test_duplicate_response_raises(self) -> None:
        with WalWriter(self.path, run_id="r") as w:
            seq = w.write_request(kind="http", method="GET", url="https://x")
            w.write_response(parent_seq=seq, kind="http", status=200)
            w.write_response(parent_seq=seq, kind="http", status=200)
        with self.assertRaises(WalSchemaError):
            load_calls(self.path)


class SchemaValidationTests(unittest.TestCase):
    def _req(self, **over):
        base = {"v": 1, "seq": 0, "ts": "t", "run_id": "r", "kind": "http", "phase": "request",
                "step": None, "request": {"method": "GET", "url": "https://x", "headers": {}, "body": None,
                                          "body_encoding": "utf-8", "body_sha256": None}}
        base.update(over)
        return base

    def test_unknown_version_rejected(self) -> None:
        with self.assertRaises(WalSchemaError):
            record_from_dict(self._req(v=999))
        with self.assertRaises(WalSchemaError):
            record_from_dict(self._req(v=0))

    def test_unknown_kind_rejected(self) -> None:
        with self.assertRaises(WalSchemaError):
            record_from_dict(self._req(kind="nope"))

    def test_unknown_phase_rejected(self) -> None:
        with self.assertRaises(WalSchemaError):
            record_from_dict(self._req(phase="snapshot"))

    def test_missing_required_fields_rejected(self) -> None:
        for key in ("seq", "ts", "run_id", "kind", "phase"):
            d = self._req()
            d.pop(key)
            with self.assertRaises(WalSchemaError, msg=key):
                record_from_dict(d)
        d = self._req()
        d["request"].pop("url")
        with self.assertRaises(WalSchemaError):
            record_from_dict(d)
        d = self._req()
        d["request"].pop("method")
        with self.assertRaises(WalSchemaError):
            record_from_dict(d)

    def test_unknown_fields_ignored(self) -> None:
        rec = record_from_dict(self._req(extra="ok", **{"request": {**self._req()["request"], "future": 1}}))
        self.assertEqual(rec.kind, "http")

    def test_invalid_json_line_raises(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.wal")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write('{"v":1, not json}\n')
            with self.assertRaises(WalSchemaError):
                list(read_records(p))

    def test_blank_lines_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.wal")
            with WalWriter(p, run_id="r") as w:
                w.write_request(kind="http", method="GET", url="https://x")
            with open(p, "a", encoding="utf-8") as fh:
                fh.write("\n   \n")
            self.assertEqual(len(list(read_records(p))), 1)

    def test_bad_kind_in_writer_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            with WalWriter(os.path.join(d, "x.wal"), run_id="r") as w:
                with self.assertRaises(WalSchemaError):
                    w.write_request(kind="nope", method="GET", url="https://x")


class HelperTests(unittest.TestCase):
    def test_match_key(self) -> None:
        self.assertEqual(match_key("post", URL, "abc"), f"POST {URL} abc")
        self.assertEqual(match_key("GET", "https://x", None), "GET https://x ")

    def test_encode_body(self) -> None:
        self.assertEqual(encode_body(None), (None, "utf-8", None))
        text, enc, digest = encode_body("héllo")
        self.assertEqual((text, enc), ("héllo", "utf-8"))
        self.assertEqual(digest, sha256_hex("héllo".encode("utf-8")))

    def test_pair_calls_empty(self) -> None:
        self.assertEqual(pair_calls([]), [])


if __name__ == "__main__":
    unittest.main()


# --------------------------------------------------------------------------- #
# C2.1: optional event_id retained + per-run_id atomic monotonic step (assign_step)
# --------------------------------------------------------------------------- #

class C21EventIdStepTests(TmpCase):
    def _req(self, seq=0, run_id="r", **over):
        base = {"v": 1, "seq": seq, "ts": "t", "run_id": run_id, "kind": "http", "phase": "request",
                "step": None, "request": {"method": "GET", "url": "https://x", "headers": {}, "body": None,
                                          "body_encoding": "utf-8", "body_sha256": None}}
        base.update(over)
        return base

    def test_old_wal_without_event_id_or_step_still_loads(self) -> None:
        line = self._req(seq=0)
        line.pop("step")  # no step at all
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")
        recs = list(read_records(self.path))
        self.assertEqual(len(recs), 1)
        self.assertIsNone(recs[0].step)
        self.assertIsNone(recs[0].event_id)   # event_id optional; absent -> None

    def test_event_id_round_trip_request_and_response(self) -> None:
        req = self._req(seq=0, event_id="evt-123")
        resp = {"v": 1, "seq": 1, "ts": "t", "run_id": "r", "kind": "http", "phase": "response",
                "step": None, "event_id": "evt-123", "parent_seq": 0, "response": None,
                "duration_ms": None, "error": None}
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(req) + "\n" + json.dumps(resp) + "\n")
        req_rec, resp_rec = list(read_records(self.path))
        self.assertEqual(req_rec.event_id, "evt-123")
        self.assertEqual(resp_rec.event_id, "evt-123")
        # to_dict round-trip retains event_id
        self.assertEqual(record_from_dict(req_rec.to_dict()).event_id, "evt-123")
        self.assertEqual(record_from_dict(resp_rec.to_dict()).event_id, "evt-123")
        # request/response correlation intact
        calls = load_calls(self.path)
        self.assertEqual(len(calls), 1)
        assert calls[0].response is not None
        self.assertEqual(calls[0].response.parent_seq, calls[0].request.seq)

    def test_assign_step_monotonic_within_run(self) -> None:
        with WalWriter(self.path, run_id="run", assign_step=True) as w:
            for _ in range(10):
                w.write_request(kind="http", method="GET", url="https://x")
        steps = [r.step for r in read_records(self.path)]
        self.assertEqual(steps, list(range(10)))  # 0,1,2,... monotonic; no duplicate

    def test_assign_step_default_off_c1_compatible(self) -> None:
        with WalWriter(self.path, run_id="run") as w:
            w.write_request(kind="http", method="GET", url="https://x")
            w.write_request(kind="http", method="GET", url="https://y", step=3)  # explicit passthrough
        recs = list(read_records(self.path))
        self.assertIsNone(recs[0].step)   # not auto-assigned
        self.assertEqual(recs[1].step, 3)

    def test_assign_step_concurrent_requests_no_duplicate(self) -> None:
        import threading
        w = WalWriter(self.path, run_id="conc", assign_step=True)
        N = 16
        def worker():
            for _ in range(5):
                w.write_request(kind="http", method="GET", url="https://x")
        threads = [threading.Thread(target=worker) for _ in range(N)]
        for t in threads: t.start()
        for t in threads: t.join()
        w.close()
        steps = sorted(r.step for r in read_records(self.path))
        total = N * 5
        self.assertEqual(len(steps), total)
        self.assertEqual(len(set(steps)), total)                 # no duplicate step
        self.assertEqual(steps, list(range(total)))              # contiguous 0..total-1

    def test_request_response_correlation_with_assign_step(self) -> None:
        with WalWriter(self.path, run_id="run", assign_step=True) as w:
            s0 = w.write_request(kind="http", method="GET", url="https://x")
            w.write_response(parent_seq=s0, kind="http", status=200)
            s1 = w.write_request(kind="http", method="GET", url="https://y")
            w.write_response(parent_seq=s1, kind="http", status=200)
        calls = load_calls(self.path)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].request.step, 0)
        self.assertEqual(calls[1].request.step, 1)
        for c in calls:
            assert c.response is not None
            self.assertEqual(c.response.parent_seq, c.request.seq)  # correlation intact


class WalFileModeTests(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "Windows does not enforce POSIX 0600 file modes")
    def test_new_wal_created_owner_only_0600(self) -> None:
        import os, stat, tempfile
        from agentcassette.wal import WalWriter
        tmp = tempfile.mkdtemp(); p = os.path.join(tmp, "new.wal")
        with WalWriter(p, run_id="r"):
            pass
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode) & 0o777, 0o600)
