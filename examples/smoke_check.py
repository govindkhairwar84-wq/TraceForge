"""Assert core CassetteAgent smoke invariants on a recorded WAL. No external calls."""
from __future__ import annotations

import json
import sys

from cassetteagent.wal import load_calls

EXPECTED = "hello world"


def _raw_stream_chunks(wal_path: str, suffix: str = "/stream") -> int:
    """`chunks` recorded on the streaming response line (raw JSON; not needed by WalResponseRecord)."""
    req_seqs = set()
    with open(wal_path, encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            d = json.loads(s)
            if d.get("phase") == "request" and d.get("request", {}).get("url", "").endswith(suffix):
                req_seqs.add(d.get("seq"))
        fh.seek(0)
        for line in fh:
            s = line.strip()
            if not s:
                continue
            d = json.loads(s)
            if d.get("phase") == "response" and d.get("parent_seq") in req_seqs:
                return int(d.get("chunks", 0))
    return 0


def main(wal_path: str) -> None:
    # streaming leg really exercised multi-chunk path: >= 2 chunks recorded (and b"" finalize)
    assert _raw_stream_chunks(wal_path, "/stream") >= 2, "stream chunks >= 2 (multi-chunk path exercised)"

    calls = load_calls(wal_path)
    nonstream = next(c for c in calls if c.request.request.url.endswith("/nonstream"))
    stream = next(c for c in calls if c.request.request.url.endswith("/stream"))

    ns_req, ns_resp = nonstream.request, nonstream.response
    st_req, st_resp = stream.request, stream.response
    assert ns_resp is not None and st_resp is not None, "both have response lines"

    # event_id match: request seq == response parent_seq; event_id field matches (proxy adds it)
    assert ns_resp.parent_seq == ns_req.seq, "non-stream event id match"
    assert st_resp.parent_seq == st_req.seq, "stream event id match"

    # non-stream body
    assert ns_resp.response is not None and ns_resp.response.body == EXPECTED, "non-stream body"

    # streaming flags
    assert st_resp.body_complete is True, "stream body_complete"
    assert (st_resp.truncated or False) is False, "stream not truncated"
    assert st_resp.streamed is True, "stream streamed"

    # raw round-trip + (this local dummy) stream raw == non-stream text
    assert st_resp.response is not None, "stream response object"
    assert st_resp.response.body == EXPECTED, "stream raw == expected"
    assert st_resp.response.body == ns_resp.response.body, "stream raw == non-stream (local dummy)"

    print("SMOKE CHECKS OK")


if __name__ == "__main__":
    main(sys.argv[1])
