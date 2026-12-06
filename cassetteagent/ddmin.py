"""Classic ddmin (delta debugging). Standalone; no WAL/proxy/replay coupling; no network.

`ddmin(steps, test) -> (result, calls)`
- `steps`: list (order preserved; duplicates safe via index partitioning).
- `test(sub_steps) -> bool`: True iff the failure **still** occurs on `sub_steps`.
- returns `(smallest_sublist, test_call_count)`; `result` keeps original relative order.

Classic ddmin: start n=2; split into n chunks; try reducing to each **complement** and each **chunk**;
if any smaller version still fails, keep it and continue; else double n up to len(steps); stop when
n >= len(steps) and nothing reduces further. Raises ValueError if test(steps) is not True.
"""
from __future__ import annotations

from typing import Any, Callable, Sequence

Test = Callable[[list[Any]], bool]


def _split_indices(length: int, n: int) -> list[list[int]]:
    """Partition range(length) into `n` contiguous, order-preserving index chunks (n clamped 1..length)."""
    n = max(1, min(n, length))
    base, rem = divmod(length, n)
    chunks: list[list[int]] = []
    start = 0
    for c in range(n):
        size = base + (1 if c < rem else 0)
        chunks.append(list(range(start, start + size)))
        start += size
    return chunks


def ddmin(steps: Sequence[Any], test: Test) -> tuple[list[Any], int]:
    """Return (smallest failure-preserving sublist, number of `test` calls). See module docstring."""
    current: list[Any] = list(steps)
    calls = 0

    def run(sub: list[Any]) -> bool:
        nonlocal calls
        calls += 1
        return bool(test(list(sub)))

    # precondition: the full input must still exhibit the failure
    if not run(current):
        raise ValueError("ddmin: test(steps) must return True (failure) for the full input")

    if len(current) < 2:
        return current, calls

    n = 2
    while len(current) >= 2:
        length = len(current)
        chunks = _split_indices(length, n)
        reduced = False

        # 1) try reducing to complement of each chunk (drop a chunk)
        for idx in chunks:
            drop = set(idx)
            complement = [current[i] for i in range(length) if i not in drop]
            if len(complement) < len(current) and run(complement):
                current = complement
                n = max(2, n - 1)
                reduced = True
                break

        # 2) try reducing to each chunk itself (keep only a chunk)
        if not reduced:
            for idx in chunks:
                keep = [current[i] for i in idx]
                if len(keep) < len(current) and run(keep):
                    current = keep
                    n = max(2, n - 1)
                    reduced = True
                    break

        # 3) no reduction: increase granularity; stop when n >= len and nothing reduces
        if not reduced:
            if n >= len(current):
                break
            n = min(len(current), n * 2)

    return current, calls
