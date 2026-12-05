"""Minimal TraceForge command line: ``tf``.

Subcommands are intentionally limited to version, record, inspect and report.
No WAL/proxy/replay behavior is changed here; this module only orchestrates the
existing entry points.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from typing import Sequence

from . import __version__
from .dashboard import render_trace_html, render_trace_markdown
from .replay import Replayer
from .wal import WalSchemaError, load_calls


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tf", description="TraceForge command line")
    p.add_argument("--version", action="version", version=f"tf {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    rec = sub.add_parser("record", help="run mitmdump with the TraceForge recorder")
    rec.add_argument("--wal", required=True, help="output WAL path")
    rec.add_argument("--hosts", required=True, help="comma-separated allowed hosts")
    rec.add_argument("--port", type=int, default=8080, help="mitmproxy listen port (default 8080)")

    ins = sub.add_parser("inspect", help="summarize a WAL without bodies/header values")
    ins.add_argument("path", help="WAL path")

    rep = sub.add_parser("report", help="render a WAL trace report")
    rep.add_argument("path", help="WAL path")
    rep.add_argument("--out", required=True, help="output file (.html for HTML, otherwise Markdown)")
    return p


def _record(args: argparse.Namespace) -> int:
    mitmdump = shutil.which("mitmdump")
    if not mitmdump:
        print("tf record: mitmdump not found in PATH", file=sys.stderr)
        return 2
    hosts = ",".join(h.strip() for h in args.hosts.split(",") if h.strip())
    if not hosts:
        print("tf record: --hosts must contain at least one host", file=sys.stderr)
        return 2
    entry = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mitm_entry.py")
    env = dict(os.environ)
    env["TRACEFORGE_WAL"] = args.wal
    env["TRACEFORGE_ALLOWED_HOSTS"] = hosts
    proc = subprocess.run([mitmdump, "-s", entry, "-p", str(args.port)], env=env, check=False)
    return int(proc.returncode)


def _inspect(args: argparse.Namespace) -> int:
    calls = load_calls(args.path)
    statuses: dict[int | None, int] = {}
    streaming = 0
    for call in calls:
        rec = call.response
        inner = rec.response if rec is not None else None
        status = inner.status if inner is not None else None
        statuses[status] = statuses.get(status, 0) + 1
        if rec is not None and (
            rec.streamed is True or rec.body_complete is not None or rec.truncated is not None
        ):
            streaming += 1
    print(f"entries: {len(calls)}")
    for status in sorted((s for s in statuses if s is not None)):
        print(f"status {status}: {statuses[status]}")
    if None in statuses:
        print(f"status none: {statuses[None]}")
    print(f"incomplete: {len(Replayer(calls).incomplete_calls())}")
    print(f"streaming: {streaming}")
    return 0


def _report(args: argparse.Namespace) -> int:
    calls = load_calls(args.path)
    out = args.out
    text = render_trace_html(calls) if out.lower().endswith((".html", ".htm")) else render_trace_markdown(calls)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(text)
        if not text.endswith("\n"):
            fh.write("\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "record":
            return _record(args)
        if args.command == "inspect":
            return _inspect(args)
        if args.command == "report":
            return _report(args)
    except (OSError, WalSchemaError, ValueError) as exc:
        print(f"tf {args.command}: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
