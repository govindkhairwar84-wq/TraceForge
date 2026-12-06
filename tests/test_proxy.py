"""Tests for cassetteagent.proxy — mitmproxy addon recording HTTP exchanges into a WAL.

Synthetic mitmproxy-style flows; no mitmproxy install required; no external API calls.
"""
from __future__ import annotations

import base64
import json
import os
import tempfile
import unittest
from dataclasses import dataclass, field
from typing import Any

from cassetteagent.proxy import (
    DEFAULT_REDACTED_VALUE,
    CassetteAgentRecorder,
    addons,
    classify_kind,
    load,
    redact_headers,
)
from cassetteagent.wal import load_calls, read_records, sha256_hex

ALLOWED = "api.anthropic.com"
URL = "https://api.anthropic.com/v1/messages"
BODY = b'{"messages":[]}'


# --------------------------------------------------------------------------- #
# synthetic mitmproxy-style flows
# --------------------------------------------------------------------------- #

@dataclass
class FakeRequest:
    method: str = "POST"
    url: str = URL
    pretty_url: str = URL
    host: str = ALLOWED
    headers: dict = field(default_factory=dict)
    raw_content: bytes | None = None
    content: bytes | None = None


@dataclass
class FakeResponse:
    status_code: int = 200
    headers: dict = field(default_factory=dict)
    raw_content: bytes | None = None
    content: bytes | None = None


@dataclass
class FakeFlow:
    id: str
    request: Any
    response: Any = None
    error: Any = None


def make_flow(
    *,
    event_id: str = "flow-1",
    method: str = "POST",
    url: str = URL,
    host: str = ALLOWED,
    req_headers: dict | None = None,
    req_body: bytes | None = BODY,
    resp_headers: dict | None = None,
    resp_body: bytes | None = b'{"ok":true}',
    status: int = 200,
    with_response: bool = True,
    error: Any = None,
) -> FakeFlow:
    req = FakeRequest(
        method=method, url=url, pretty_url=url, host=host,
        headers=dict(req_headers or {"content-type": "application/json"}),
        raw_content=req_body, content=req_body,
    )
    resp = None
    if with_response:
        resp = FakeResponse(
            status_code=status,
            headers=dict(resp_headers or {"content-type": "application/json"}),
            raw_content=resp_body, content=resp_body,
        )
    return FakeFlow(id=event_id, request=req, response=resp, error=error)


# --------------------------------------------------------------------------- #

class TmpCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "run.wal")
        self._recorders: list[CassetteAgentRecorder] = []

    def tearDown(self) -> None:
        for rec in self._recorders:
            try:
                rec.done()  # close WAL file handle
            except Exception:
                pass
        self._tmp.cleanup()

    def recorder(self, **kw) -> CassetteAgentRecorder:
        kw.setdefault("allowed_hosts", [ALLOWED])
        rec = CassetteAgentRecorder(self.path, run_id="test", **kw)
        self._recorders.append(rec)
        return rec

    def raw_text(self) -> str:
        with open(self.path, encoding="utf-8") as fh:
            return fh.read()

    def lines(self) -> list[dict]:
        if not os.path.exists(self.path):
            return []
        return [json.loads(s) for s in self.raw_text().splitlines() if s.strip()]


# --------------------------------------------------------------------------- #
# request-first + response-later + event id
# --------------------------------------------------------------------------- #

class RecordingTests(TmpCase):
    def test_request_appended_immediately_before_response(self) -> None:
        rec = self.recorder()
        flow = make_flow(with_response=False)
        rec.request(flow)
        lines = self.lines()
        self.assertEqual(len(lines), 1)  # request line present immediately
        self.assertEqual(lines[0]["phase"], "request")
        self.assertEqual(lines[0]["event_id"], "flow-1")
        # no response line yet
        rec.response(make_flow(event_id="flow-1"))
        lines = self.lines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[1]["phase"], "response")

    def test_flow_without_id_keeps_stable_event_id_across_hooks(self) -> None:
        rec = self.recorder()
        flow = make_flow(event_id="", with_response=False)   # no flow.id: fallback id must persist
        rec.request(flow)
        flow.response = FakeResponse(status_code=200, headers={}, content=b"ok", raw_content=b"ok")
        rec.response(flow)
        req, resp = self.lines()
        self.assertEqual(req["event_id"], resp["event_id"])
        self.assertEqual(resp["parent_seq"], req["seq"])

    def test_response_matches_request_same_event_id_and_parent_seq(self) -> None:
        rec = self.recorder()
        rec.request(make_flow(event_id="evt-42", with_response=False))
        rec.response(make_flow(event_id="evt-42"))
        req, resp = self.lines()
        self.assertEqual(req["event_id"], "evt-42")
        self.assertEqual(resp["event_id"], "evt-42")  # same event id
        self.assertEqual(resp["parent_seq"], req["seq"])  # WAL matching linkage
        self.assertEqual(resp["kind"], req["kind"])

    def test_records_method_url_headers_body_status_duration(self) -> None:
        rec = self.recorder()
        rec.request(make_flow(
            method="POST", url=URL, req_headers={"content-type": "application/json", "x-request-id": "abc"},
            req_body=BODY, with_response=False,
        ))
        rec.response(make_flow(
            resp_headers={"content-type": "application/json", "x-trace": "z"}, resp_body=b'{"ok":true}', status=201,
        ))
        req, resp = self.lines()
        self.assertEqual(req["request"]["method"], "POST")
        self.assertEqual(req["request"]["url"], URL)
        self.assertEqual(req["request"]["headers"]["content-type"], "application/json")
        self.assertEqual(req["request"]["headers"]["x-request-id"], "abc")
        self.assertEqual(req["request"]["body"], '{"messages":[]}')
        self.assertEqual(req["request"]["body_sha256"], sha256_hex(BODY))
        self.assertEqual(resp["response"]["status"], 201)
        self.assertEqual(resp["response"]["headers"]["x-trace"], "z")
        self.assertEqual(resp["response"]["body"], '{"ok":true}')
        self.assertIsNotNone(resp["duration_ms"])
        self.assertIsInstance(resp["duration_ms"], (int, float))

    def test_duration_measured(self) -> None:
        rec = self.recorder()
        rec.request(make_flow(event_id="d", with_response=False))
        # simulate elapsed time
        rec._pending["d"].started_monotonic -= 0.05
        rec.response(make_flow(event_id="d"))
        resp = self.lines()[1]
        self.assertGreaterEqual(resp["duration_ms"], 40.0)

    def test_kind_llm_vs_http(self) -> None:
        rec = self.recorder(allowed_hosts=[ALLOWED, "example.com"])
        rec.request(make_flow(event_id="l", url=URL, host=ALLOWED, with_response=False))
        # non-LLM host/path on an allowed host -> http
        rec.request(make_flow(event_id="h", url="https://example.com/api", host="example.com", with_response=False))
        kinds = {l["event_id"]: l["kind"] for l in self.lines() if l["phase"] == "request"}
        self.assertEqual(kinds["l"], "llm")
        self.assertEqual(kinds["h"], "http")
        self.assertEqual(classify_kind(URL), "llm")
        self.assertEqual(classify_kind("https://example.com"), "http")

    def test_output_is_schema_valid_wal_via_existing_apis(self) -> None:
        rec = self.recorder()
        rec.request(make_flow(with_response=False))
        rec.response(make_flow())
        recs = list(read_records(self.path))  # strict validation in wal.py
        self.assertEqual([r.phase for r in recs], ["request", "response"])
        calls = load_calls(self.path)  # request-first pairing in wal.py
        self.assertEqual(len(calls), 1)
        self.assertIsNotNone(calls[0].response)
        self.assertEqual(calls[0].request.request.method, "POST")


# --------------------------------------------------------------------------- #
# binary bodies (existing WAL encoding helpers)
# --------------------------------------------------------------------------- #

class BinaryBodyTests(TmpCase):
    def test_binary_request_body_preserved_base64(self) -> None:
        raw = b"\xff\x00\xfe\x10\x80"
        rec = self.recorder()
        rec.request(make_flow(req_body=raw, with_response=False))
        req = self.lines()[0]["request"]
        self.assertEqual(req["body_encoding"], "base64")
        self.assertEqual(req["body_sha256"], sha256_hex(raw))
        self.assertEqual(base64.b64decode(req["body"]), raw)  # lossless round-trip

    def test_binary_response_body_preserved_base64(self) -> None:
        raw = b"\x00\x01\x02\xffPNG"
        rec = self.recorder()
        rec.request(make_flow(with_response=False))
        rec.response(make_flow(resp_body=raw))
        resp = self.lines()[1]["response"]
        self.assertEqual(resp["body_encoding"], "base64")
        self.assertEqual(resp["body_sha256"], sha256_hex(raw))
        self.assertEqual(base64.b64decode(resp["body"]), raw)

    def test_utf8_body_stored_as_text(self) -> None:
        rec = self.recorder()
        rec.request(make_flow(req_body='{"héllo":"wörld"}'.encode("utf-8"), with_response=False))
        req = self.lines()[0]["request"]
        self.assertEqual(req["body_encoding"], "utf-8")
        self.assertEqual(req["body"], '{"héllo":"wörld"}')

    def test_empty_and_missing_body(self) -> None:
        rec = self.recorder()
        rec.request(make_flow(req_body=None, method="GET", with_response=False))
        req = self.lines()[0]["request"]
        self.assertIsNone(req["body"])
        self.assertIsNone(req["body_sha256"])


# --------------------------------------------------------------------------- #
# sensitive header redaction
# --------------------------------------------------------------------------- #

class RedactionTests(TmpCase):
    def test_sensitive_headers_redacted_request_and_response(self) -> None:
        secret = "Bearer supersecret-token-123"
        api_key = "FAKE-CREDENTIAL-NOT-REAL"  # synthetic test value, not a real key
        cookie = "session=topsecret; other=1"
        rec = self.recorder()
        rec.request(make_flow(
            req_headers={
                "Authorization": secret,
                "X-API-Key": api_key,
                "Cookie": cookie,
                "content-type": "application/json",
            },
            with_response=False,
        ))
        rec.response(make_flow(resp_headers={"Set-Cookie": "sid=abc123; HttpOnly", "content-type": "application/json"}))
        blob = self.raw_text()
        # secrets never recorded
        self.assertNotIn(secret, blob)
        self.assertNotIn(api_key, blob)
        self.assertNotIn("topsecret", blob)
        self.assertNotIn("abc123", blob)
        self.assertNotIn("supersecret", blob)
        req, resp = self.lines()
        self.assertEqual(req["request"]["headers"]["Authorization"], DEFAULT_REDACTED_VALUE)
        self.assertEqual(req["request"]["headers"]["X-API-Key"], DEFAULT_REDACTED_VALUE)
        self.assertEqual(req["request"]["headers"]["Cookie"], DEFAULT_REDACTED_VALUE)
        self.assertEqual(resp["response"]["headers"]["Set-Cookie"], DEFAULT_REDACTED_VALUE)
        # non-sensitive preserved + original header names kept
        self.assertEqual(req["request"]["headers"]["content-type"], "application/json")

    def test_redaction_is_case_insensitive(self) -> None:
        rec = self.recorder()
        rec.request(make_flow(req_headers={"aUtHoRiZaTiOn": "Bearer x", "COOKIE": "a=b"}, with_response=False))
        headers = self.lines()[0]["request"]["headers"]
        self.assertEqual(headers["aUtHoRiZaTiOn"], DEFAULT_REDACTED_VALUE)
        self.assertEqual(headers["COOKIE"], DEFAULT_REDACTED_VALUE)

    def test_api_key_variants_redacted(self) -> None:
        for name in ("Api-Key", "X-API-KEY", "apikey", "X-Goog-Api-Key", "OpenAI-API-Key",
                     "Anthropic-API-Key", "X-Auth-Token", "X-Secret", "X-Session-Token"):
            out = redact_headers({name: "secret-value", "ok": "keep"})
            self.assertEqual(dict(out)[name], DEFAULT_REDACTED_VALUE, name)
            self.assertEqual(dict(out)["ok"], "keep")

    def test_redaction_is_configurable(self) -> None:
        rec = self.recorder(sensitive_headers={"x-custom-secret"}, redacted_value="XXX")
        rec.request(make_flow(req_headers={"X-Custom-Secret": "hide", "Authorization": "Bearer keep?", "x": "1"}, with_response=False))
        headers = self.lines()[0]["request"]["headers"]
        self.assertEqual(headers["X-Custom-Secret"], "XXX")
        # explicit sensitive_headers replaces defaults; but substring rules still apply...
        self.assertEqual(headers["x"], "1")

    def test_custom_redacted_value(self) -> None:
        out = redact_headers({"Authorization": "secret"}, redacted_value="***")
        self.assertEqual(dict(out)["Authorization"], "***")

    def test_authorization_never_in_wal(self) -> None:
        secret = "Bearer leak-check-9f8e7d"
        rec = self.recorder()
        rec.request(make_flow(req_headers={"Authorization": secret}, with_response=False))
        rec.response(make_flow())
        self.assertNotIn(secret, self.raw_text())


# --------------------------------------------------------------------------- #
# host allowlisting
# --------------------------------------------------------------------------- #

class HostAllowlistTests(TmpCase):
    def test_nothing_recorded_by_default(self) -> None:
        rec = CassetteAgentRecorder(self.path, run_id="t")  # no allowlist, no allow_all
        self._recorders.append(rec)
        rec.request(make_flow(url="https://anything.example/x", host="anything.example", with_response=False))
        rec.response(make_flow(url="https://anything.example/x", host="anything.example"))
        self.assertEqual(self.lines(), [])
        self.assertEqual(rec.pending_count(), 0)

    def test_only_allowed_hosts_recorded(self) -> None:
        rec = self.recorder(allowed_hosts=[ALLOWED])
        # unrelated host -> not recorded
        rec.request(make_flow(event_id="x", url="https://evil.example/x", host="evil.example", with_response=False))
        rec.response(make_flow(event_id="x", url="https://evil.example/x", host="evil.example"))
        self.assertEqual(self.lines(), [])
        # allowed host -> recorded
        rec.request(make_flow(event_id="a", with_response=False))
        rec.response(make_flow(event_id="a"))
        self.assertEqual(len(self.lines()), 2)

    def test_unrelated_traffic_skipped_when_allowlist_set(self) -> None:
        rec = self.recorder(allowed_hosts=["api.anthropic.com"])
        rec.request(make_flow(event_id="u", url="https://telemetry.example", host="telemetry.example", with_response=False))
        self.assertEqual(self.lines(), [])

    def test_host_matching_case_and_trailing_dot(self) -> None:
        rec = self.recorder(allowed_hosts=["API.Anthropic.com"])
        rec.request(make_flow(event_id="c", host="api.anthropic.com.", with_response=False))
        self.assertEqual(len(self.lines()), 1)

    def test_wildcard_subdomain(self) -> None:
        rec = self.recorder(allowed_hosts=["*.anthropic.com"])
        rec.request(make_flow(event_id="w", host="api.anthropic.com", with_response=False))
        rec.request(make_flow(event_id="w2", host="other.example", with_response=False))
        hosts = [l["event_id"] for l in self.lines()]
        self.assertIn("w", hosts)
        self.assertNotIn("w2", hosts)

    def test_star_allows_all(self) -> None:
        rec = self.recorder(allowed_hosts=["*"])
        rec.request(make_flow(event_id="s", host="anything.example", url="https://anything.example", with_response=False))
        self.assertEqual(len(self.lines()), 1)

    def test_allow_all_hosts_flag(self) -> None:
        rec = CassetteAgentRecorder(self.path, run_id="t", allow_all_hosts=True)
        self._recorders.append(rec)
        rec.request(make_flow(event_id="all", host="anything.example", url="https://anything.example", with_response=False))
        self.assertEqual(len(self.lines()), 1)


# --------------------------------------------------------------------------- #
# interrupted requests + proxy errors (safe handling)
# --------------------------------------------------------------------------- #

class SafetyTests(TmpCase):
    def test_interrupted_request_recorded_without_response_and_safe(self) -> None:
        rec = self.recorder()
        rec.request(make_flow(event_id="int", with_response=False))
        # no response / no error called (interrupted): request line remains, no response line, no crash
        lines = self.lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["phase"], "request")
        self.assertEqual(rec.pending_count(), 1)
        calls = load_calls(self.path)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(calls[0].response)  # incomplete; replay would treat as not replayable

    def test_error_hook_appends_recorded_error_response(self) -> None:
        rec = self.recorder()
        rec.request(make_flow(event_id="err", with_response=False))
        rec._pending["err"].started_monotonic -= 0.01
        rec.error(FakeFlow(id="err", request=make_flow().request, response=None, error="connection reset by peer"))
        req, resp = self.lines()
        self.assertEqual(resp["phase"], "response")
        self.assertEqual(resp["event_id"], "err")
        self.assertEqual(resp["parent_seq"], req["seq"])
        self.assertIsNone(resp["response"])  # recorded error, no response object
        self.assertEqual(resp["error"]["type"], "proxy_error")
        self.assertIn("connection reset", resp["error"]["message"])
        self.assertIsNotNone(resp["duration_ms"])
        self.assertEqual(rec.pending_count(), 0)

    def test_error_without_pending_is_safe_noop(self) -> None:
        rec = self.recorder()
        rec.error(FakeFlow(id="nope", request=make_flow().request, error="boom"))  # no pending
        self.assertEqual(self.lines(), [])
        self.assertEqual(rec.errors, [])

    def test_response_without_pending_is_safe_noop(self) -> None:
        rec = self.recorder()
        rec.response(make_flow(event_id="ghost"))  # response with no recorded request
        self.assertEqual(self.lines(), [])

    def test_response_hook_with_no_response_object_records_error(self) -> None:
        rec = self.recorder()
        rec.request(make_flow(event_id="nr", with_response=False))
        rec.response(FakeFlow(id="nr", request=make_flow().request, response=None))
        resp = self.lines()[1]
        self.assertIsNone(resp["response"])
        self.assertEqual(resp["error"]["type"], "no_response")
        self.assertEqual(rec.pending_count(), 0)

    def test_recording_failure_does_not_crash_proxy(self) -> None:
        class BoomRequest:
            method = "GET"
            url = URL
            host = ALLOWED
            @property
            def headers(self):  # accessing headers raises
                raise RuntimeError("boom")

        rec = self.recorder()
        rec.request(FakeFlow(id="b", request=BoomRequest()))  # must not raise
        self.assertEqual(self.lines(), [])  # nothing written
        self.assertTrue(rec.errors)  # failure surfaced, not silently swallowed

    def test_pending_cleaned_up_on_response_and_error(self) -> None:
        rec = self.recorder()
        rec.request(make_flow(event_id="p", with_response=False))
        self.assertEqual(rec.pending_count(), 1)
        rec.response(make_flow(event_id="p"))
        self.assertEqual(rec.pending_count(), 0)
        rec.request(make_flow(event_id="q", with_response=False))
        rec.error(FakeFlow(id="q", request=make_flow().request, error="x"))
        self.assertEqual(rec.pending_count(), 0)


# --------------------------------------------------------------------------- #
# mitmproxy addon API
# --------------------------------------------------------------------------- #

class AddonApiTests(TmpCase):
    def test_hooks_present(self) -> None:
        rec = self.recorder()
        for hook in ("request", "response", "error", "done", "load"):
            self.assertTrue(callable(getattr(CassetteAgentRecorder, hook, None)) or hook == "load", hook)
        self.assertTrue(callable(rec.request))
        self.assertTrue(callable(rec.response))
        self.assertTrue(callable(rec.error))

    def test_module_addons_and_load(self) -> None:
        # `addons` list + `load(loader)` per mitmproxy addon API
        self.assertIsInstance(addons, list)
        os.environ["CASSETTEAGENT_WAL"] = self.path
        os.environ["CASSETTEAGENT_ALLOWED_HOSTS"] = ALLOWED
        try:
            before = len(addons)
            load(None)  # mitmproxy calls load(loader)
            self.assertEqual(len(addons), before + 1)
            self.assertIsInstance(addons[-1], CassetteAgentRecorder)
            self.assertEqual(addons[-1].allowed_hosts, frozenset({ALLOWED}))
        finally:
            os.environ.pop("CASSETTEAGENT_WAL", None)
            os.environ.pop("CASSETTEAGENT_ALLOWED_HOSTS", None)
            addons[-1].done()

    def test_load_allow_all_env(self) -> None:
        os.environ["CASSETTEAGENT_WAL"] = self.path
        os.environ["CASSETTEAGENT_ALLOW_ALL_HOSTS"] = "1"
        try:
            load(None)
            self.assertTrue(addons[-1].allow_all_hosts)
        finally:
            os.environ.pop("CASSETTEAGENT_WAL", None)
            os.environ.pop("CASSETTEAGENT_ALLOW_ALL_HOSTS", None)
            addons[-1].done()

    def test_done_closes_wal_and_no_network_needed(self) -> None:
        rec = self.recorder()
        rec.request(make_flow(with_response=False))
        rec.response(make_flow())
        rec.done()  # flush/close; safe
        self.assertEqual(len(self.lines()), 2)


if __name__ == "__main__":
    unittest.main()
