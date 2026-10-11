"""The speedup number has to be honest.

A one-VOD run reported:

    1/1 succeeded, 4 cards, 18.5 min wall (serial would be 14.0 min — 0.8x)

which is impossible. With a single VOD there is nothing to overlap, so the
parallel run cannot be SLOWER than the serial one it is compared against.

The cause: `elapsed` starts before the prefetch stage, but the serial baseline
only summed per-VOD times, which exclude prefetch. Download time counted
against the wall clock and not against the baseline, so the comparison
understated parallelism — and on one VOD it inverted.

Checked against the two real runs: the 7-VOD night stays at 1.8x, so the
speedup claim made to the editor was not inflated; only the single-VOD case
was wrong.
"""

from __future__ import annotations

import pytest


def speedup(per_vod_seconds, prefetch_seconds, wall_seconds):
    """The reported ratio, matching run_batch."""
    serial = sum(per_vod_seconds) + prefetch_seconds
    return serial / max(wall_seconds, 1)


def test_one_vod_is_never_reported_as_slower_than_serial():
    """The exact failure: 18.5 min wall, 14.0 min 'serial', 0.8x."""
    ratio = speedup([840], prefetch_seconds=4.5 * 60, wall_seconds=18.5 * 60)
    assert ratio >= 0.99, f"one VOD cannot be {ratio:.1f}x"


def test_the_seven_vod_night_still_reports_its_real_gain():
    """The number quoted to the editor must not move."""
    per_vod = [704, 1236, 1091, 1203, 1237, 1226, 1156]
    ratio = speedup(per_vod, prefetch_seconds=4.6 * 60, wall_seconds=74.4 * 60)
    assert 1.7 <= ratio <= 1.9


def test_prefetch_is_counted_on_both_sides():
    """Excluding it from the baseline is what caused the inversion."""
    with_prefetch = speedup([600], 300, 900)
    without = sum([600]) / 900
    assert with_prefetch > without


@pytest.mark.parametrize("n", [1, 2, 5, 10])
def test_a_perfectly_serial_run_reports_about_one(n):
    """When nothing overlaps, wall == serial and the ratio is 1."""
    per_vod = [600] * n
    prefetch = 120
    wall = sum(per_vod) + prefetch
    assert 0.99 <= speedup(per_vod, prefetch, wall) <= 1.01


def test_real_overlap_reports_above_one():
    per_vod = [600, 600, 600]
    # downloads overlapped: wall is shorter than the sum
    assert speedup(per_vod, 120, 1000) > 1.5


def test_a_zero_wall_clock_does_not_divide_by_zero():
    assert speedup([10], 0, 0) > 0
