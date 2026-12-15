"""Variance factor of TraceStream samples (kernel moments, after GIAnT-Python #89)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest

trace_module = pytest.importorskip("voltex.trace")
TraceStream = trace_module.TraceStream

N_X, N_Y = 4, 3
HEADER_WORDS = 4
LINE_IDS = [[20, 22], [21], [20], [20, 21], [22], []]
MEAN = {20: 300.0, 21: 800.0, 22: 500.0}  # photons per sample of each superpixel
WINDOW, EXPECTED_WINDOW = 2, 601


@dataclass
class DataFile:
    filename: str
    zPixelReplacementMaps: list[np.ndarray]


@dataclass
class Reader:
    header: dict[str, int]
    hDataFiles: list[DataFile]
    lineSuperPixelIDs: list[np.ndarray]
    lineFastZIdxs: np.ndarray
    lineDataStartIdxs: np.ndarray


def poisson_recording(tmp_path: Path, cycles: int) -> tuple[Reader, np.ndarray]:
    """One file of Poisson samples with a fixed mean per superpixel; no header words per line."""
    starts, position = [], HEADER_WORDS
    for ids in LINE_IDS:
        starts.append(position + 1)
        position += len(ids)
    cycle_words = position - HEADER_WORDS
    rng = np.random.default_rng(11)
    means = np.asarray([MEAN[i] for ids in LINE_IDS for i in ids])
    values = np.concatenate(
        [np.zeros(HEADER_WORDS), rng.poisson(means, (cycles, cycle_words)).ravel()]
    ).astype("<i2")
    path = tmp_path / "poisson-CYCLE-000000.dat"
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
    masks[0, [0, 1, 2], 0] = True  # superpixel 20 whole and half of 21
    masks[1, [2, 3], 1] = True  # superpixel 22 alone
    return reader, masks


def collect(stream: TraceStream) -> tuple[np.ndarray, np.ndarray | None]:
    traces, factors = [], []
    for _, block, factor in stream.blocks():
        traces.append(block)
        factors.append(factor)
    return np.concatenate(traces), (None if factors[0] is None else np.concatenate(factors))


def test_factor_of_one_superpixel_is_f2_over_f1_squared(tmp_path: Path) -> None:
    reader, masks = poisson_recording(tmp_path, 60)
    _, factor = collect(TraceStream(reader, masks, 0, 0, WINDOW, EXPECTED_WINDOW, variance=True))

    lines_per_cycle = len(LINE_IDS)
    visits = np.tile([22 in ids for ids in LINE_IDS], 60).astype(float)
    offsets = np.arange(-4 * WINDOW, 4 * WINDOW + 1)
    kernel = np.exp(-np.abs(offsets) / WINDOW)
    middle = np.arange(20 * lines_per_cycle, 40 * lines_per_cycle)
    f1 = np.asarray([(kernel * visits[t + offsets]).sum() for t in middle])
    f2 = np.asarray([(kernel**2 * visits[t + offsets]).sum() for t in middle])

    np.testing.assert_allclose(factor[middle, 1], f2 / f1**2, rtol=1e-5)


def test_factor_predicts_the_variance_of_poisson_samples(tmp_path: Path) -> None:
    cycles, lines_per_cycle = 6000, len(LINE_IDS)
    reader, masks = poisson_recording(tmp_path, cycles)
    traces, factor = collect(TraceStream(reader, masks, 0, 0, WINDOW, EXPECTED_WINDOW, variance=True))

    interior = slice(200 * lines_per_cycle, (cycles - 200) * lines_per_cycle)
    by_phase = traces[interior].reshape(-1, lines_per_cycle, 2).astype(np.float64)
    predicted = factor[interior].reshape(-1, lines_per_cycle, 2).mean(axis=0) * by_phase.mean(axis=0)
    measured = by_phase.var(axis=0)

    # Poisson samples: variance equals the mean, so Var[trace] = trace * factor at every scan phase.
    np.testing.assert_allclose(measured, predicted, rtol=0.12)
    # The phases differ in variance by more than the tolerance, so the agreement is not trivial.
    assert (predicted.max(axis=0) / predicted.min(axis=0)).min() > 1.3


@pytest.mark.parametrize("block_cycles", [1, 3, 1000])
def test_factor_does_not_depend_on_blocks_and_leaves_traces_alone(tmp_path: Path, block_cycles: int) -> None:
    reader, masks = poisson_recording(tmp_path, 40)
    block_bytes = block_cycles * reader.header["bytesPerCycle"]
    plain, none = collect(TraceStream(reader, masks, 0, 0, WINDOW, EXPECTED_WINDOW, block_bytes=block_bytes))
    traces, factor = collect(
        TraceStream(reader, masks, 0, 0, WINDOW, EXPECTED_WINDOW, block_bytes=block_bytes, variance=True)
    )
    _, reference = collect(TraceStream(reader, masks, 0, 0, WINDOW, EXPECTED_WINDOW, variance=True))

    assert none is None
    np.testing.assert_array_equal(traces, plain)
    np.testing.assert_allclose(factor, reference, rtol=1e-5)
    assert factor.shape == traces.shape and factor.dtype == np.float32
    assert np.all(factor > 0)
