import tempfile, os
from cassetteagent import WalWriter, load_calls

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

def inspect_wal(path):
    calls = load_calls(path)
    lines = [f"File: {os.path.basename(path)}", f"entries: {len(calls)}"]
    ok = sum(1 for c in calls if c.response is not None)
    lines.append(f"complete: {ok}")
    lines.append(f"incomplete: {len(calls) - ok}")
    lines.append("")
    for i, c in enumerate(calls, 1):
        req = c.request.request
        status = c.response.response.status if c.response else "pending"
        lines.append(f"#{i} {req.method} {req.url} -> {status}")
    return "\n".join(lines)
