"""C2.6 Real Proxy Integration (minimal; no C1/C3 change; no redesign).

`LiveForkAddon` is a real mitmproxy addon that triggers `live_fork` once inside an actual
mitmproxy runtime, while a `CassetteAgentRecorder` can record C1 WAL. No original-WAL write;
no C3 touch; no external upstream here (caller injects `upstream`, e.g. a local fake upstream).
"""
from __future__ import annotations

import os
from typing import Any, Iterable

from .fork import BOUNDARY_COMPLETE_ORDINAL
from .live_fork import LiveForkResult, LiveResponse, Upstream, live_fork
from .workspace import WorkspaceSnapshot

__all__ = ["LiveForkAddon", "LiveResponse"]


class LiveForkAddon:
    """mitmproxy addon. On first matching `request`, run `live_fork` once. Never breaks proxy."""

    def __init__(
        self,
        source_wal: str,
        *,
        at: int,
        upstream: Upstream,
        child_wal: str,
        edit: dict[str, Any] | None = None,
        ignore_fields: Iterable[str] = (),
        normalizers: Iterable[dict[str, Any]] = (),
        boundary: str = BOUNDARY_COMPLETE_ORDINAL,
        workspace_snapshot: WorkspaceSnapshot | str | None = None,
        workspace_target: str | None = None,
        restore_workspace: bool = True,
        kind: str = "http",
        trigger_url_substring: str | None = None,
    ):
        self.source_wal = source_wal
        self.at = at
        self.upstream = upstream
        self.child_wal = child_wal
        self.edit = edit
        self.ignore_fields = ignore_fields
        self.normalizers = normalizers
        self.boundary = boundary
        self.workspace_snapshot = workspace_snapshot
        self.workspace_target = workspace_target
        self.restore_workspace = restore_workspace
        self.kind = kind
        self.trigger_url_substring = trigger_url_substring
        self._done = False
        self.result: LiveForkResult | None = None
        self.errors: list[tuple[str, str]] = []

    @property
    def is_done(self) -> bool:
        return self._done

    def request(self, flow: Any) -> None:
        if self._done:
            return
        try:
            url = str(getattr(getattr(flow, "request", None), "url", "") or "")
            if self.trigger_url_substring is not None and self.trigger_url_substring not in url:
                return
            self.result = live_fork(
                self.source_wal,
                at=self.at,
                upstream=self.upstream,
                child_wal=self.child_wal,
                edit=self.edit,
                ignore_fields=self.ignore_fields,
                normalizers=self.normalizers,
                boundary=self.boundary,
                workspace_snapshot=self.workspace_snapshot,
                workspace_target=self.workspace_target,
                restore_workspace=self.restore_workspace,
                kind=self.kind,
            )
            self._done = True
        except Exception as e:  # recording/fork must never crash the proxy
            self.errors.append(("live_fork", repr(e)))


def make_addons(
    source_wal: str,
    *,
    at: int,
    upstream: Upstream,
    child_wal: str,
    recorder_wal: str | None = None,
    allow_all_hosts: bool = True,
    **kwargs: Any,
) -> list[Any]:
    """Order: LiveForkAddon first; optional real C1 CassetteAgentRecorder. No C3 touch."""
    addons: list[Any] = [LiveForkAddon(source_wal, at=at, upstream=upstream, child_wal=child_wal, **kwargs)]
    if recorder_wal is not None:
        from .proxy import CassetteAgentRecorder
        addons.append(CassetteAgentRecorder(recorder_wal, allow_all_hosts=allow_all_hosts))
    return addons
