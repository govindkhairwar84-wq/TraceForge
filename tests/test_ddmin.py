"""Tests for cassetteagent.ddmin — classic delta debugging. Synthetic; no network; no mitmproxy."""
from __future__ import annotations

import unittest

from cassetteagent.ddmin import ddmin


def steps50() -> list[int]:
    return list(range(50))


class DdminTests(unittest.TestCase):
    # 1. 50 steps, failure iff steps 7 AND 31 both present -> exactly [7, 31]
    def test_failure_requires_two_steps_result_7_31(self) -> None:
        result, calls = ddmin(steps50(), lambda s: (7 in s) and (31 in s))
        self.assertEqual(result, [7, 31])
        self.assertGreater(calls, 0)

    # 2. 50 steps, failure iff step 12 present -> [12]
    def test_single_culprit_result_12(self) -> None:
        result, calls = ddmin(steps50(), lambda s: 12 in s)
        self.assertEqual(result, [12])

    # 3. test(full) returns False -> ValueError
    def test_full_not_failing_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            ddmin(steps50(), lambda s: False)
        with self.assertRaises(ValueError):
            ddmin([1, 2, 3], lambda s: len(s) < 3)  # full len 3 -> False

    # 4. order preserved (original relative order)
    def test_order_preserved(self) -> None:
        steps = ["a", "b", "c", "d", "e", "f", "g", "h"]
        # failure iff 'd' and 'a' both present; result must keep original order [a, d] not [d, a]
        result, _ = ddmin(steps, lambda s: ("a" in s) and ("d" in s))
        self.assertEqual(result, ["a", "d"])
        self.assertEqual(result, sorted(result, key=steps.index))
        # single culprit order trivially preserved
        r2, _ = ddmin(steps, lambda s: "g" in s)
        self.assertEqual(r2, ["g"])

    # 5. calls < 200 for 50 steps
    def test_calls_under_200_for_50_steps(self) -> None:
        _, calls = ddmin(steps50(), lambda s: (7 in s) and (31 in s))
        self.assertLess(calls, 200)
        _, calls2 = ddmin(steps50(), lambda s: 12 in s)
        self.assertLess(calls2, 200)

    # 6. empty steps + test(True) -> result []
    def test_empty_steps_result_empty(self) -> None:
        result, calls = ddmin([], lambda s: True)
        self.assertEqual(result, [])
        self.assertGreaterEqual(calls, 1)  # precondition check on full (empty) input

    # 7. singleton + test(always True) -> returns [5]
    def test_singleton_always_failing_result_singleton(self) -> None:
        result, _ = ddmin([5], lambda s: True)
        # our ddmin stops at len<2 (classic); a single element is never reduced to test([]),
        # so a failing singleton returns [5], not []. (asserting what our code does)
        self.assertEqual(result, [5])

    # 8. 1-minimality: 50 steps, failure iff 7 & 31; removing any one element -> test False
    def test_one_minimality_removing_any_element_breaks(self) -> None:
        result, _ = ddmin(steps50(), lambda s: (7 in s) and (31 in s))
        self.assertEqual(result, [7, 31])
        self.assertTrue((7 in result) and (31 in result))
        for i in range(len(result)):
            reduced = result[:i] + result[i + 1:]
            self.assertFalse((7 in reduced) and (31 in reduced), f"removing {result[i]} still fails: {reduced}")


if __name__ == "__main__":
    unittest.main()
