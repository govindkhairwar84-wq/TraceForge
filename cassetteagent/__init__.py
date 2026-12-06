"""cassetteagent — AI agent debugging/observability built on a versioned append-only JSONL WAL."""

from __future__ import annotations

from .wal import (
    KINDS,
    PHASES,
    REQUEST_PHASE,
    RESPONSE_PHASE,
    WAL_VERSION,
    WalCall,
    WalError,
    WalRequest,
    WalRequestRecord,
    WalResponse,
    WalResponseRecord,
    WalSchemaError,
    WalWriter,
    encode_body,
    load_calls,
    match_key,
    pair_calls,
    read_records,
    record_from_dict,
    sha256_hex,
)
from .replay import ReplayedResponse, ReplayMiss, Replayer, RecordedError

__version__ = "0.1.2"

__all__ = [
    "KINDS",
    "PHASES",
    "REQUEST_PHASE",
    "RESPONSE_PHASE",
    "WAL_VERSION",
    "WalCall",
    "WalError",
    "WalRequest",
    "WalRequestRecord",
    "WalResponse",
    "WalResponseRecord",
    "WalSchemaError",
    "WalWriter",
    "encode_body",
    "load_calls",
    "match_key",
    "pair_calls",
    "read_records",
    "record_from_dict",
    "sha256_hex",
    "Replayer",
    "ReplayMiss",
    "RecordedError",
    "ReplayedResponse",
    "__version__",
]
