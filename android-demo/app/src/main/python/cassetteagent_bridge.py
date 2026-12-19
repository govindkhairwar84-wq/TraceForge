import tempfile, os
from cassetteagent import WalWriter, load_calls
from cassetteagent.dashboard import render_trace_markdown

def inspect_demo():
    fd, path = tempfile.mkstemp(suffix=".wal")
    os.close(fd)
    try:
        with WalWriter(path, run_id="android-demo") as wal:
            s = wal.write_request(kind="llm", method="POST",
                url="https://api.example.com/v1/chat",
                body=b'{"messages":[{"role":"user","content":"hi from Android"}]}',
                headers={"Authorization": "Bearer SECRET-DEMO-KEY"})
            wal.write_response(parent_seq=s, kind="llm", status=200,
                body=b'{"answer":"hello from TraceForge on Android"}', duration_ms=42.0)
        calls = load_calls(path)
        lines = ["TraceForge on Android OK", f"entries: {len(calls)}"]
        for c in calls:
            req = c.request.request
            status = c.response.response.status if c.response else "pending"
            lines.append(f"- {req.method} {req.url} -> {status}")
        with open(path, "rb") as fh:
            raw = fh.read().decode("utf-8", "ignore")
        lines.append("secret leaked?" + (" YES" if "SECRET-DEMO-KEY" in raw else " NO (redacted)"))
        return "\n".join(lines)
    finally:
        try: os.unlink(path)
        except OSError: pass

def _body_info(body, encoding):
    if body is None:
        return "-"
    raw = body.encode("utf-8", "ignore") if isinstance(body, str) else bytes(body)
    text = ""
    if encoding in ("utf-8", "utf8", "text", ""):
        try:
            text = body.decode("utf-8", "ignore") if isinstance(body, (bytes, bytearray)) else str(body)
        except Exception:
            text = ""
    preview = text.replace("\n", " ")[:120]
    return f"{len(raw)}B text={preview!r}" if preview else f"{len(raw)}B"

def inspect_wal(path, selected=-1):
    calls = load_calls(path)
    lines = [f"File: {os.path.basename(path)}", f"entries: {len(calls)}"]
    ok = sum(1 for c in calls if c.response is not None)
    lines.append(f"complete: {ok}")
    lines.append(f"incomplete: {len(calls) - ok}")
    lines.append("")
    for i, c in enumerate(calls, 1):
        req_rec = c.request
        req = req_rec.request
        status = c.response.response.status if c.response and c.response.response else "pending"
        marker = ">>" if (selected >= 1 and i == selected) else "  "
        lines.append(f"{marker}#{i} {req.method} {req.url} -> {status}")
        if selected >= 1 and i == selected:
            lines.append(f"    seq: {req_rec.seq}  run: {req_rec.run_id}  kind: {req_rec.kind}")
            lines.append(f"    ts: {req_rec.ts}" + (f"  step: {req_rec.step}" if req_rec.step is not None else ""))
            hdrs = req.headers or {}
            lines.append(f"    req headers: {len(hdrs)}")
            for k in list(hdrs.keys())[:8]:
                lines.append(f"      {k}: {hdrs[k]}")
            lines.append(f"    req body: {_body_info(req.body, req.body_encoding)}")
            if req.body_sha256:
                lines.append(f"    req sha256: {req.body_sha256[:16]}...")
            if c.response is not None:
                resp_rec = c.response
                resp = resp_rec.response
                lines.append(f"    duration_ms: {resp_rec.duration_ms}")
                if resp is not None:
                    lines.append(f"    resp status: {resp.status}")
                    lines.append(f"    resp body: {_body_info(resp.body, resp.body_encoding)}")
                if resp_rec.error is not None:
                    lines.append(f"    error: {resp_rec.error.type}: {resp_rec.error.message}")
            else:
                lines.append("    response: pending (incomplete)")
    if selected < 1:
        lines.append("")
        lines.append("Tap an entry number to see details.")
    return "\n".join(lines)

def inspect_wal_search(path, query):
    """Filter entries by case-insensitive substring match on URL."""
    calls = load_calls(path)
    q = (query or "").strip().lower()
    lines = [f"Search: {query!r}"]
    hits = 0
    for i, c in enumerate(calls, 1):
        req = c.request.request
        if q and q not in req.url.lower():
            continue
        status = c.response.response.status if c.response and c.response.response else "pending"
        lines.append(f"#{i} {req.method} {req.url} -> {status}")
        hits += 1
    if hits == 0:
        lines.append("(no matches)")
    return "\n".join(lines)

def list_download_wals(directory):
    """Return .wal file names in directory, newest first."""
    try:
        names = [n for n in os.listdir(directory) if n.lower().endswith(".wal")]
    except OSError:
        return []
    names.sort(key=lambda n: os.path.getmtime(os.path.join(directory, n)), reverse=True)
    return names

def wal_stats(path):
    """Aggregate counts for the status bar (no bodies, no header values)."""
    calls = load_calls(path)
    by_status = {}
    complete = 0
    total_ms = 0.0
    hosts = {}
    for c in calls:
        if c.response is not None:
            complete += 1
            if c.response.duration_ms is not None:
                total_ms += float(c.response.duration_ms)
            st = c.response.response.status if c.response.response else None
        else:
            st = None
        by_status[st] = by_status.get(st, 0) + 1
        try:
            from urllib.parse import urlparse
            host = urlparse(c.request.request.url).hostname or "?"
        except Exception:
            host = "?"
        hosts[host] = hosts.get(host, 0) + 1
    lines = [
        f"WAL stats: {os.path.basename(path)}",
        f"entries: {len(calls)}  complete: {complete}  incomplete: {len(calls) - complete}",
        f"total_duration_ms: {total_ms:.1f}",
        "",
        "status counts:",
    ]
    for st in sorted(by_status, key=lambda s: (s is None, s)):
        lines.append(f"  {st}: {by_status[st]}")
    lines.append("")
    lines.append("hosts:")
    for h, n in sorted(hosts.items(), key=lambda kv: -kv[1]):
        lines.append(f"  {h}: {n}")
    return "\n".join(lines)

def replay_check(path, method, url, body_text=""):
    """Match one recorded call offline; print status/sha/size only (like CLI)."""
    from cassetteagent.replay import Replayer, ReplayMiss, RecordedError
    try:
        rep = Replayer.from_wal(path)
        got = rep.replay(method, url, body_text.encode("utf-8") if body_text else None)
    except ReplayMiss as e:
        return f"MISS: {e}"
    except RecordedError as e:
        return f"RECORDED ERROR: type={getattr(e, 'key', '?')} (message hidden)"
    except Exception as e:
        return f"ERROR: {type(e).__name__}: {e}"
    body = got.body_bytes()
    size = len(body) if body is not None else 0
    import hashlib
    sha = hashlib.sha256(body).hexdigest()[:16] if body is not None else "-"
    return f"status: {got.status}\nsize: {size}B\nsha256[:16]: {sha}..."

def export_regression_wal(path, out_path):
    """Export a regression WAL: complete calls only, request bodies stripped.

    Mirrors the CLI `export` behavior (no failure oracle on-device, so
    every complete call is kept). Headers stay redacted; response
    bodies kept for replay. Returns a summary line (no secrets).
    """
    from cassetteagent.shrink_export import export_regression
    from cassetteagent.trace_clean import split_incomplete
    calls = load_calls(path)
    complete, dropped = split_incomplete(calls)
    if not complete:
        return "ERROR: no complete calls to export"
    meta = export_regression(
        complete,
        lambda subset: len(subset) == len(complete),
        out_path,
        include_request_bodies=False,
    )
    return (
        f"exported: {meta.get('shrunk')} calls -> {os.path.basename(out_path)}\n"
        f"original: {meta.get('original')}  dropped_incomplete: {meta.get('dropped_incomplete')}\n"
        f"possible_secret: {str(bool(meta.get('possible_secret'))).lower()} "
        f"(check the file before sharing it)"
    )

def export_report(path, out_path):
    """Render the WAL as a Markdown report and write it to out_path.

    Uses the library's own dashboard renderer (redacted headers,
    counts only for errors). Returns the written path.
    """
    calls = load_calls(path)
    md = render_trace_markdown(calls)
    header = "# CassetteAgent trace report\n\n"
    header += f"- file: `{os.path.basename(path)}`\n- entries: {len(calls)}\n\n"
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(header + md + "\n")
    return out_path

def export_report_copy(path, out_path):
    """Copy an existing report file to out_path (used for share intents)."""
    with open(path, "rb") as src, open(out_path, "wb") as dst:
        dst.write(src.read())
    return out_path

# --------------------------------------------------------------------------- #
# Live proxy (pure-Python, embedded). Phase 1: local HTTP(S) proxy only —
# the VpnService packet pump is the next step (docs/LIVE-RECORDING-ANDROID.md).
# --------------------------------------------------------------------------- #

_live_proxy = None

def live_proxy_status():
    if _live_proxy is not None:
        return f"live proxy: RUNNING on 127.0.0.1:{_live_proxy.port} -> {_live_proxy.recorder.wal_path if hasattr(_live_proxy.recorder, 'wal_path') else '?'}"
    return "live proxy: stopped (tap Start live proxy)"

def start_live_proxy(wal_path, confdir, allowed_hosts="example.com", port=18081):
    global _live_proxy
    stop_live_proxy()
    from cassetteagent.proxy import CassetteAgentRecorder
    from cassetteagent.pyproxy import PyProxy
    hosts = [h.strip() for h in str(allowed_hosts).split(",") if h.strip()]
    recorder = CassetteAgentRecorder(wal_path=wal_path, allowed_hosts=hosts)
    _live_proxy = PyProxy(recorder, confdir, port=int(port))
    _live_proxy.start()
    return f"live proxy started on 127.0.0.1:{port}\nWAL: {wal_path}\nhosts: {', '.join(hosts)}"

def stop_live_proxy():
    global _live_proxy
    if _live_proxy is not None:
        try:
            _live_proxy.stop()
        except Exception:
            pass
        _live_proxy = None
    return "live proxy stopped"

def live_proxy_ca(confdir):
    """Return the CA cert PEM path text (for display / install instructions)."""
    from cassetteagent.pyproxy import ensure_ca
    ca_path, _, _ = ensure_ca(confdir)
    return ca_path
