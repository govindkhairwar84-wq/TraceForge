"""Cross-platform Python preflight checks (counterpart of ``cassetteagent/preflight.sh``).

Checks: non-root, Python >= 3.11, mitmdump on PATH, default ports free,
NO_PROXY/no_proxy unset (empty is treated as unset, matching the shell script).
This module only checks; it installs nothing and changes nothing.
"""
from __future__ import annotations

import os
import shutil
import socket
import sys
from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence

DEFAULT_PORTS: tuple[int, ...] = (8080, 18000, 18443)


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str = ""


def is_root() -> bool:
    """True only where the platform exposes a real effective uid of 0."""
    geteuid = getattr(os, "geteuid", None)
    return bool(geteuid is not None and geteuid() == 0)


def python_version_ok(version: tuple[int, ...] | None = None) -> bool:
    v = sys.version_info if version is None else version
    return tuple(v[:2]) >= (3, 11)


def mitmdump_in_path(path: str | None = None) -> bool:
    return shutil.which("mitmdump", path=path) is not None


def port_free(port: int, host: str = "127.0.0.1") -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, int(port)))
        return True
    except OSError:
        return False
    finally:
        s.close()


def no_proxy_unset(env: Mapping[str, str] | None = None) -> bool:
    e = os.environ if env is None else env
    # preflight.sh: unset or effectively empty passes; any non-empty value fails.
    return not e.get("NO_PROXY") and not e.get("no_proxy")


def run_preflight(
    *,
    ports: Iterable[int] = DEFAULT_PORTS,
    env: Mapping[str, str] | None = None,
    check_root: bool = True,
    check_mitmdump: bool = True,
) -> list[Check]:
    """Return all checks in stable order. Does not raise on failures."""
    env = os.environ if env is None else env
    ports = tuple(ports)
    return [
        Check("not_root", (not is_root()) if check_root else True,
              "running as root" if check_root and is_root() else ""),
        Check("python3_ge_3_11", python_version_ok(), f"python {sys.version.split()[0]}"),
        Check("mitmdump_in_path", mitmdump_in_path(env.get("PATH")) if check_mitmdump else True,
              "" if check_mitmdump else "not checked"),
        Check("ports_free", all(port_free(p) for p in ports), f"ports {','.join(map(str, ports))}"),
        Check("no_proxy_unset", no_proxy_unset(env)),
    ]


def main(argv: Sequence[str] | None = None) -> int:
    checks = run_preflight()
    for c in checks:
        print(f"{c.name}: {'PASS' if c.ok else 'FAIL'}" + (f" ({c.detail})" if c.detail else ""))
    failed = [c.name for c in checks if not c.ok]
    if failed:
        print("PREFLIGHT FAIL: " + ", ".join(failed))
        return 1
    print("PREFLIGHT OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
