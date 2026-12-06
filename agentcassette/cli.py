"""Minimal AgentCassette command line: ``agentcassette``.

Subcommands are intentionally limited to version, record, inspect, report,
replay-check, shrink and export. No WAL/proxy/replay behavior is changed here;
this module only orchestrates the existing entry points.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from typing import Sequence

from . import __version__
from .dashboard import render_trace_html, render_trace_markdown
from .replay import ReplayMiss, Replayer
from .shrink import shrink_calls, write_calls
from .shrink_export import export_regression
from .trace_clean import split_incomplete
from .wal import WalSchemaError, load_calls


def _add_version(p: argparse.ArgumentParser) -> None:
    p.add_argument("--version", action="version", version=f"agentcassette {__version__}")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="agentcassette", description="AgentCassette command line")
    _add_version(p)
    sub = p.add_subparsers(dest="command", required=True)

    rec = sub.add_parser("record", help="run mitmdump with the AgentCassette recorder")
    _add_version(rec)
    rec.add_argument("--wal", required=True, help="output WAL path")
    rec.add_argument("--hosts", required=True, help="comma-separated allowed hosts")
    rec.add_argument("--port", type=int, default=8080, help="mitmproxy listen port (default 8080)")

    ins = sub.add_parser("inspect", help="summarize a WAL without bodies/header values")
    _add_version(ins)
    ins.add_argument("path", help="WAL path")

    rep = sub.add_parser("report", help="render a WAL trace report")
    _add_version(rep)
    rep.add_argument("path", help="WAL path")
    rep.add_argument("--out", required=True, help="output file (.html for HTML, otherwise Markdown)")

    rc = sub.add_parser("replay-check", help="match one recorded request and print status/sha/size only")
    _add_version(rc)
    rc.add_argument("path", help="WAL path")
    rc.add_argument("--method", required=True, help="HTTP method")
    rc.add_argument("--url", required=True, help="request URL")
    rc.add_argument("--body-file", help="optional request body file")

    sh = sub.add_parser("shrink", help="ddmin a WAL using a failing command")
    _add_version(sh)
    sh.add_argument("path", help="input WAL path")
    sh.add_argument("--out", required=True, help="output WAL path")
    sh.add_argument("--cmd", required=True,
                    help="command; a temporary WAL path is appended, non-zero exit means still failing")

    ex = sub.add_parser("export", help="export a regression WAL without request bodies")
    _add_version(ex)
    ex.add_argument("path", help="input WAL path")
    ex.add_argument("--out", required=True, help="output WAL path")
    return p


def _record(args: argparse.Namespace) -> int:
    mitmdump = shutil.which("mitmdump")
    if not mitmdump:
        print("agentcassette record: mitmdump not found in PATH", file=sys.stderr)
        return 2
    hosts = ",".join(h.strip() for h in args.hosts.split(",") if h.strip())
    if not hosts:
        print("agentcassette record: --hosts must contain at least one host", file=sys.stderr)
        return 2
    entry = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mitm_entry.py")
    env = dict(os.environ)
    env["AGENTCASSETTE_WAL"] = args.wal
    env["AGENTCASSETTE_ALLOWED_HOSTS"] = hosts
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


def _replay_check(args: argparse.Namespace) -> int:
    body = None
    if args.body_file:
        with open(args.body_file, "rb") as fh:
            body = fh.read()
    rp = Replayer.from_wal(args.path)
    try:
        out = rp.replay(args.method, args.url, body)
    except ReplayMiss as exc:
        print(f"agentcassette replay-check: {exc}", file=sys.stderr)
        return 2
    raw = out.body_bytes()
    print(f"status: {out.status}")
    print(f"body_sha256: {hashlib.sha256(raw).hexdigest() if raw is not None else 'none'}")
    print(f"size: {len(raw) if raw is not None else 0}")
    return 0


def _shrink(args: argparse.Namespace) -> int:
    calls = load_calls(args.path)
    if not calls:
        print("agentcassette shrink: no calls to shrink", file=sys.stderr)
        return 2
    cmd = shlex.split(args.cmd)
    if not cmd:
        print("agentcassette shrink: --cmd is empty", file=sys.stderr)
        return 2
    tmpdir = tempfile.mkdtemp(prefix="agentcassette-shrink-")
    try:
        def still_failing(subset: list) -> bool:
            fd, tmp = tempfile.mkstemp(suffix=".wal", dir=tmpdir)
            os.close(fd)
            try:
                write_calls(subset, tmp)          # rejects incomplete calls; never fabricates completion
                return subprocess.run(cmd + [tmp], check=False).returncode != 0
            finally:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

        try:
            shrunk, ddmin_calls = shrink_calls(calls, still_failing)
        except ValueError as exc:
            print(f"agentcassette shrink: {exc}", file=sys.stderr)
            return 2
        write_calls(shrunk, args.out)
        print(f"shrunk: {len(calls)} -> {len(shrunk)} (ddmin calls: {ddmin_calls})")
        return 0
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _export(args: argparse.Namespace) -> int:
    calls = load_calls(args.path)
    complete, _dropped = split_incomplete(calls)
    if not complete:
        print("agentcassette export: no complete calls to export", file=sys.stderr)
        return 2
    # No failure oracle is supplied on the CLI, so keep every complete call; export_regression
    # still applies its incomplete-call policy, schema-v1 writer, redaction and body stripping.
    meta = export_regression(complete, lambda subset: len(subset) == len(complete), args.out,
                             include_request_bodies=False)
    print(f"possible_secret: {str(bool(meta.get('possible_secret'))).lower()}")
    print(f"exported: {meta.get('shrunk')} calls -> {args.out}")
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
        if args.command == "replay-check":
            return _replay_check(args)
        if args.command == "shrink":
            return _shrink(args)
        if args.command == "export":
            return _export(args)
    except (OSError, WalSchemaError, ValueError) as exc:
        print(f"agentcassette {args.command}: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
