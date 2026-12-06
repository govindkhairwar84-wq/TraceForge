"""C5 Team Dashboard (minimal, offline, no external services; no new WAL).

- `render_trace_html(calls)` / `render_trace_markdown(calls)` trace viewer. redact sensitive headers.
- `render_pr_comment(meta_or_calls)` GitHub PR bot comment text (no network; returns string).
- no B2B subscription/DB; no C1 modify.
"""
from __future__ import annotations

import html
from typing import Any, Iterable

from .proxy import redact_headers
from .wal import WalCall, load_calls


def _row(call: WalCall) -> dict[str, Any]:
    req = call.request
    rec = call.response
    inner = rec.response if rec else None
    return {
        "seq": req.seq,
        "kind": req.kind,
        "event_id": req.event_id,
        "step": req.step,
        "method": req.request.method,
        "url": req.request.url,
        "status": inner.status if inner else None,
        "error": (rec.error.type if rec and rec.error else None),
        "duration_ms": rec.duration_ms if rec else None,
        "body_complete": rec.body_complete if rec else None,
        "truncated": rec.truncated if rec else None,
        "incomplete": rec is None or (rec.body_complete is False) or (rec.truncated is True),
        "req_headers": redact_headers(req.request.headers),
    }


def render_trace_markdown(calls: Iterable[WalCall]) -> str:
    rows = [_row(c) for c in calls]
    out = ["| seq | kind | method | url | status | err | ms | complete |", "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        out.append(f"| {r['seq']} | {r['kind']} | {r['method']} | {r['url']} | {r['status']} | {r['error'] or ''} | {r['duration_ms']} | {'no' if r['incomplete'] else 'yes'} |")
    return "\n".join(out)


def render_trace_html(calls: Iterable[WalCall]) -> str:
    rows = [_row(c) for c in calls]
    trs = "".join(
        f"<tr><td>{r['seq']}</td><td>{html.escape(str(r['kind']))}</td><td>{html.escape(str(r['method']))}</td>"
        f"<td>{html.escape(str(r['url']))}</td><td>{html.escape(str(r['status']))}</td><td>{html.escape(str(r['error'] or ''))}</td>"
        f"<td>{html.escape(str(r['duration_ms']))}</td><td>{'no' if r['incomplete'] else 'yes'}</td></tr>"
        for r in rows
    )
    return f"<html><body><table border=1><tr><th>seq</th><th>kind</th><th>method</th><th>url</th><th>status</th><th>err</th><th>ms</th><th>complete</th></tr>{trs}</table></body></html>"


def render_pr_comment(calls_or_meta: Any) -> str:
    """GitHub PR bot comment. No network. `calls_or_meta` list or shrink meta dict."""
    if isinstance(calls_or_meta, dict):
        m = calls_or_meta
        return (f"### AgentCassette regression\n\noriginal={m.get('original')} shrunk={m.get('shrunk')} "
                f"dropped_incomplete={m.get('dropped_incomplete')}\nwal=`{m.get('out_wal')}`\n"
                f"_no zero-duplicate-side-effects; recorded errors replayed as connection-reset_")
    calls = list(calls_or_meta)
    return "### AgentCassette trace\n\n" + render_trace_markdown(calls)


def load_dashboard(wal_path: str) -> dict[str, Any]:
    """Load WAL -> render views. Returns {calls, html, markdown}."""
    calls = load_calls(wal_path)
    return {"calls": calls, "html": render_trace_html(calls), "markdown": render_trace_markdown(calls)}
