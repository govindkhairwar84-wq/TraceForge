"""C4 ddmin shrinker + CI regression export (minimal). Reuses `ddmin`, `shrink`, `trace_clean`.

- `shrink_to_failing(calls, test)` -> minimal failing sublist + calls.
- `export_regression(calls, test, out_wal, meta_path=None)`: ddmin -> `trace_clean` incomplete drop ->
  `shrink.write_calls` (schema v1; **no new format**; renumber; drops additive; redaction) -> shrunk WAL.
- **No replay integration; no network; no new WAL format.** C3 not required.
"""
from __future__ import annotations

import json
from typing import Any, Callable

from .shrink import shrink_calls, write_calls
from .trace_clean import split_incomplete
from .wal import WalCall

Test = Callable[[list[WalCall]], bool]


def shrink_to_failing(calls: list[WalCall], test: Test) -> tuple[list[WalCall], int]:
    """ddmin minimal failure-preserving sublist; incomplete removed first (not served)."""
    complete, _dropped = split_incomplete(calls)
    return shrink_calls(complete, test)


def export_regression(calls: list[WalCall], test: Test, out_wal: str, *, meta_path: str | None = None) -> dict[str, Any]:
    """Shrink then export CI regression WAL. `test` full-input must be True."""
    complete, dropped = split_incomplete(calls)
    shrunk, test_calls = shrink_calls(complete, test)
    write_calls(shrunk, out_wal)                       # existing schema v1; no new format; redaction
    meta = {"original": len(calls), "complete": len(complete), "dropped_incomplete": len(dropped),
            "shrunk": len(shrunk), "ddmin_calls": test_calls, "out_wal": out_wal}
    if meta_path:
        with open(meta_path, "w", encoding="utf-8") as fh:
            json.dump(meta, fh, indent=2, sort_keys=True)
    return meta
