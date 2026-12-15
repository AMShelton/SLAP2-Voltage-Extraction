"""Line gains: a superpixel that reads differently on different lines of the scan cycle."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from test_trace_variance import HEADER_WORDS, LINE_IDS, MEAN, N_X, N_Y, DataFile, Reader

trace_module = pytest.importorskip("voltex.trace")
TraceStream = trace_module.TraceStream

WINDOW, EXPECTED_WINDOW = 2, 601
# Superpixel 20 is read on lines 0, 2 and 3; it reads 20 % lower on line 3. Superpixel 22 is read
# on lines 0 and 4; higher on line 0, lower on line 4.
GAIN = {(20, 3): 0.8, (22, 0): 1.1, (22, 4): 0.9}


def recording(tmp_path: Path, cycles: int, gain: dict[tuple[int, int], float]) -> tuple[Reader, np.ndarray]:
    starts, position = [], HEADER_WORDS
    for ids in LINE_IDS:
        starts.append(position + 1)
        position += len(ids)
    cycle_words = position - HEADER_WORDS
    means = np.asarray([MEAN[i] * gain.get((i, line), 1.0) for line, ids in enumerate(LINE_IDS) for i in ids])
    values = np.concatenate(
        [np.zeros(HEADER_WORDS), np.random.default_rng(5).poisson(means, (cycles, cycle_words)).ravel()]
    ).astype("<i2")
    path = tmp_path / "gain-CYCLE-000000.dat"
    values.tofile(path)
    replacement = np.asarray([[0, 1, 2, 5, 6, 7], [20, 20, 21, 21, 22, 22]], dtype=np.uint32)
    reader = Reader(
        header={
            "dmdPixelsPerRow": N_X,
            "dmdPixelsPerColumn": N_Y,
            "bytesPerCycle": 2 * cycle_words,
            "firstCycleOffsetBytes": 2 * HEADER_WORDS,
            "linesPerCycle": len(LINE_IDS),
        },
        hDataFiles=[DataFile(str(path), [replacement])],
        lineSuperPixelIDs=[np.asarray(ids, dtype=np.uint32) for ids in LINE_IDS],
        lineFastZIdxs=np.ones(len(LINE_IDS), dtype=int),
        lineDataStartIdxs=np.asarray(starts),
    )
    masks = np.zeros((N_Y, N_X, 2), dtype=bool)
    masks[0, [0, 1], 0] = True  # superpixel 20
    masks[1, [2, 3], 1] = True  # superpixel 22
    return reader, masks


def by_line(stream: TraceStream) -> np.ndarray:
    """Mean of every ROI's trace on every line of the cycle, away from the ends: (lines, rois)."""
    trace = np.concatenate([block for _, block in stream])
    lines = stream.lines_per_cycle
    return trace.reshape(-1, lines, trace.shape[1])[200:-200].mean(axis=0)


def swing(profile: np.ndarray) -> np.ndarray:
    return (profile.max(axis=0) - profile.min(axis=0)) / profile.mean(axis=0)


def test_gains_are_recovered_and_the_cycle_pattern_goes(tmp_path: Path) -> None:
    reader, masks = recording(tmp_path, 4000, GAIN)

    legacy = TraceStream(reader, masks, 0, 0, WINDOW, EXPECTED_WINDOW)
    fitted = TraceStream(reader, masks, 0, 0, WINDOW, EXPECTED_WINDOW, line_gain=True)

    assert legacy.line_gain_cycles == 0 and fitted.line_gain_cycles == 4000
    gains = fitted.line_gains()
    np.testing.assert_allclose(gains[0, [0, 2, 3]], np.asarray([1, 1, 0.8]) / (2.8 / 3), rtol=0.01)
    np.testing.assert_allclose(gains[1, [0, 4]], [1.1, 0.9], rtol=0.01)
    assert np.isnan(gains[0, [1, 4, 5]]).all() and np.isnan(gains[1, [1, 2, 3, 5]]).all()

    before, after = by_line(legacy), by_line(fitted)
    assert (swing(before) > 0.05).all()  # the low and high lines show in the legacy trace
    assert (swing(after) < 0.01).all()
    # The level is the superpixel's mean sample over its lines, as before.
    np.testing.assert_allclose(after.mean(axis=0), [300 * 2.8 / 3, 500], rtol=0.005)
    np.testing.assert_allclose(before.mean(axis=0), after.mean(axis=0), rtol=0.02)


def test_equal_readings_are_left_alone(tmp_path: Path) -> None:
    reader, masks = recording(tmp_path, 4000, {})

    legacy = np.concatenate([block for _, block in TraceStream(reader, masks, 0, 0, WINDOW, EXPECTED_WINDOW)])
    fitted = np.concatenate(
        [block for _, block in TraceStream(reader, masks, 0, 0, WINDOW, EXPECTED_WINDOW, line_gain=True)]
    )

    np.testing.assert_allclose(fitted, legacy, rtol=0.01)


def test_gains_come_from_stretches_spread_over_the_recording(tmp_path: Path) -> None:
    reader, masks = recording(tmp_path, 4000, GAIN)

    stream = TraceStream(reader, masks, 0, 0, WINDOW, EXPECTED_WINDOW, line_gain=True, gain_cycles=2000)

    assert stream.line_gain_cycles == 2000
    np.testing.assert_allclose(stream.line_gains()[1, [0, 4]], [1.1, 0.9], rtol=0.02)


def test_a_short_recording_keeps_unit_gains(tmp_path: Path) -> None:
    reader, masks = recording(tmp_path, 600, GAIN)

    legacy = TraceStream(reader, masks, 0, 0, WINDOW, EXPECTED_WINDOW)
    asked = TraceStream(reader, masks, 0, 0, WINDOW, EXPECTED_WINDOW, line_gain=True)

    assert asked.line_gain_cycles == 0
    np.testing.assert_array_equal(np.concatenate([b for _, b in asked]), np.concatenate([b for _, b in legacy]))
    np.testing.assert_array_equal(asked.line_gains()[0, [0, 2, 3]], [1, 1, 1])
