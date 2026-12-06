"""Conservative match normalization (C2 design support; additive; match_key unchanged).

Crucial safety: `ignore_fields` DEFAULT khaali/conservative. Over-aggressive normalizer must NOT
hide real semantic changes. 

- default config + change only `timestamp` -> different match key -> would be `Divergence`
- explicit `ignore_fields=["timestamp"]` + timestamp-only change -> same key -> replay
- semantic change (`model`/`messages`/`tools`/`prompt`...) -> `Divergence` regardless
"""
from __future__ import annotations

import unittest

from cassetteagent.replay import match_key_normalized, normalize_for_match
from cassetteagent.wal import match_key, sha256_hex

URL = "https://api.anthropic.com/v1/messages"
METHOD = "POST"


def body(ts: str, **over):
    b = {"model": "claude", "messages": [{"role": "user", "content": "hi"}], "timestamp": ts, "request_id": "r1"}
    b.update(over)
    return b


class ConservativeDefaultTests(unittest.TestCase):
    # --- DEFAULT khaali: nothing normalized; timestamp change -> different key -> Divergence ---
    def test_default_empty_ignore_timestamp_change_divergence(self) -> None:
        a = match_key_normalized(METHOD, URL, body("2026-12-01T00:00:00Z"))       # default ignore_fields=()
        b = match_key_normalized(METHOD, URL, body("2026-12-02T11:22:33Z"))       # only timestamp differs
        self.assertNotEqual(a, b, "default config: timestamp change -> different key -> Divergence")

    def test_default_matches_match_key_semantics(self) -> None:
        # no ignore + no normalizers -> canonical JSON, both sides same; match_key (C1) untouched
        import json
        raw = json.dumps(body("2026-12-01T00:00:00Z"), sort_keys=True, separators=(",", ":"))
        n = match_key_normalized(METHOD, URL, body("2026-12-01T00:00:00Z"))
        self.assertEqual(n, match_key(METHOD, URL, sha256_hex(raw.encode("utf-8"))))

    # --- explicit ignore_fields: timestamp-only change -> same key -> replay ---
    def test_explicit_ignore_fields_timestamp_only_replays(self) -> None:
        a = match_key_normalized(METHOD, URL, body("2026-12-01T00:00:00Z"), ignore_fields=["timestamp"])
        b = match_key_normalized(METHOD, URL, body("2099-01-01T00:00:00Z"), ignore_fields=["timestamp"])
        self.assertEqual(a, b, "explicit ignore timestamp -> same key -> prefix replays")

    def test_request_id_ignored_only_if_explicit(self) -> None:
        a = match_key_normalized(METHOD, URL, body("t", request_id="x"), ignore_fields=["request_id"])
        b = match_key_normalized(METHOD, URL, body("t", request_id="y"), ignore_fields=["request_id"])
        self.assertEqual(a, b)
        # but default doesn't ignore request_id
        self.assertNotEqual(match_key_normalized(METHOD, URL, body("t", request_id="x")),
                            match_key_normalized(METHOD, URL, body("t", request_id="y")))

    # --- semantic change -> Divergence regardless of cosmetic ignore ---
    def test_semantic_change_divergence_even_with_ignore_fields(self) -> None:
        ig = ["timestamp", "request_id"]
        base = match_key_normalized(METHOD, URL, body("t"), ignore_fields=ig)
        self.assertNotEqual(base, match_key_normalized(METHOD, URL, body("t", model="gpt"), ignore_fields=ig))
        self.assertNotEqual(base, match_key_normalized(METHOD, URL, body("t", temperature=0.9), ignore_fields=ig))
        self.assertNotEqual(base, match_key_normalized(METHOD, URL, body("t", stream=True), ignore_fields=ig))
        self.assertNotEqual(base, match_key_normalized(METHOD, URL, body("t", messages=[{"role": "user", "content": "bye"}]), ignore_fields=ig))
        self.assertNotEqual(base, match_key_normalized(METHOD, URL, body("t", tools=[{"name": "x"}]), ignore_fields=ig))

    def test_never_auto_ignore_semantic_fields(self) -> None:
        # even if user lists it, NEVER_IGNORE protects semantic field... it's explicit list though;
        # default never ignores; explicit semantic ignore is user choice but we keep field. test default:
        self.assertNotEqual(match_key_normalized(METHOD, URL, body("t", model="a")),
                            match_key_normalized(METHOD, URL, body("t", model="b")))

    # --- opt-in safe normalizers ---
    def test_opt_in_uuid_and_iso8601_normalizers(self) -> None:
        import uuid
        u1, u2 = str(uuid.uuid4()), str(uuid.uuid4())
        a = match_key_normalized(METHOD, URL, body("2026-12-01T00:00:00Z", request_id=u1),
                                 ignore_fields=["timestamp"], normalizers=[{"kind": "uuid->X"}, {"kind": "iso8601->X"}])
        b = match_key_normalized(METHOD, URL, body("2026-12-02T09:09:09Z", request_id=u2),
                                 ignore_fields=["timestamp"], normalizers=[{"kind": "uuid->X"}, {"kind": "iso8601->X"}])
        self.assertEqual(a, b)

    def test_normalizers_not_applied_by_default(self) -> None:
        import uuid
        u1, u2 = str(uuid.uuid4()), str(uuid.uuid4())
        self.assertNotEqual(match_key_normalized(METHOD, URL, {"id": u1}), match_key_normalized(METHOD, URL, {"id": u2}))

    # --- conservative on non-JSON / semantic inside content ---
    def test_semantic_change_inside_content_not_ignored(self) -> None:
        a = match_key_normalized(METHOD, URL, {"messages": [{"role": "user", "content": "hi timestamp"}]})
        b = match_key_normalized(METHOD, URL, {"messages": [{"role": "user", "content": "hi timestamp"}], "timestamp": "x"})
        self.assertNotEqual(a, b, "added timestamp field changes key unless explicitly ignored")


class NormalizeForMatchTests(unittest.TestCase):
    def test_canonical_json_sorted_keys(self) -> None:
        self.assertEqual(normalize_for_match({"b": 1, "a": 2}), normalize_for_match({"a": 2, "b": 1}))

    def test_non_json_returned_as_is(self) -> None:
        self.assertEqual(normalize_for_match("not json{"), "not json{")
        self.assertIsNone(normalize_for_match(None))




class NoBodyConsistencyTests(unittest.TestCase):
    """TF-11: GET no-body equivalent keys across match_key_normalized (match_key unchanged)."""

    def test_get_no_body_none_vs_empty_key_match(self) -> None:
        self.assertEqual(
            match_key_normalized("GET", "https://x", None),
            match_key_normalized("GET", "https://x", b""),
        )
        # match_key (C1) itself unchanged: no-body None/'' -> trailing empty, NOT sha256-of-empty
        self.assertEqual(match_key("GET", "https://x", None), "GET https://x ")
        self.assertEqual(match_key("GET", "https://x", ""), "GET https://x ")

if __name__ == "__main__":
    unittest.main()
