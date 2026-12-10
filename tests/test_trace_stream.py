"""TraceStream (one pass, all ROIs, blocks of cycles) against the per-ROI Trace kernel."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest

trace_module = pytest.importorskip("slap2_voltage_extraction.trace")
Trace = trace_module.Trace
TraceStream = trace_module.TraceStream

N_X, N_Y = 4, 3  # dmdPixelsPerRow, dmdPixelsPerColumn
N_PIXELS = N_X * N_Y
HEADER_WORDS = 4
LINE_IDS = [[20, 22], [21], [20], [20, 21], [22], []]
LINE_PLANE = [1, 1, 2, 1, 1, 0]  # one-based plane of each line, 0 for none
FILE_CYCLES = (5, 1, 4)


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


@pytest.fixture
def recording(tmp_path: Path) -> tuple[Reader, np.ndarray]:
    """Three files of one recording: six lines per cycle, two line-header words per line."""

    starts, position = [], HEADER_WORDS
    for ids in LINE_IDS:
        starts.append(position + 2 + 1)  # one-based int16 position of the line's first sample
        position += 2 + len(ids)
    cycle_words = position - HEADER_WORDS
    rng = np.random.default_rng(7)
    # pixel -> superpixel: 20 = {0, 1}, 21 = {2, 5}, 22 = {6, 7}
    replacement = np.asarray([[0, 1, 2, 5, 6, 7], [20, 20, 21, 21, 22, 22]], dtype=np.uint32)
    files = []
    for index, cycles in enumerate(FILE_CYCLES):
        values = rng.integers(0, 4000, HEADER_WORDS + cycles * cycle_words).astype("<i2")
        values[5::11] = np.iinfo(np.int16).min
        path = tmp_path / f"recording-CYCLE-{index:06d}.dat"
        values.tofile(path)
        files.append(DataFile(str(path), [replacement]))
    reader = Reader(
        header={
            "dmdPixelsPerRow": N_X,
            "dmdPixelsPerColumn": N_Y,
            "bytesPerCycle": 2 * cycle_words,
            "firstCycleOffsetBytes": 2 * HEADER_WORDS,
            "linesPerCycle": len(LINE_IDS),
        },
        hDataFiles=files,
        lineSuperPixelIDs=[np.asarray(ids, dtype=np.uint32) for ids in LINE_IDS],
        lineFastZIdxs=np.asarray(LINE_PLANE),
        lineDataStartIdxs=np.asarray(starts),
    )
    masks = np.zeros((N_Y, N_X, 2), dtype=bool)
    masks[0, [0, 1, 2], 0] = True  # pixels 0, 1, 2: superpixel 20 whole, half of 21
    masks[1, [2, 3], 1] = True  # pixels 6, 7: superpixel 22
    return reader, masks


def per_roi(reader: Reader, masks: np.ndarray, window: int, expected_window: int) -> np.ndarray:
    columns = []
    for index in range(masks.shape[2]):
        trace = Trace(reader, 0, 0)
        trace.set_pixel_idxs(masks[:, :, index], masks[:, :, index])
        columns.append(trace.process(window, expected_window)[0])
    return np.stack(columns, axis=1)


@pytest.mark.parametrize("block_cycles", [1, 2, 3, 100])
@pytest.mark.parametrize(("window", "expected_window"), [(1, 1), (1, 4), (2, 7), (3, 12), (16, 5000)])
@pytest.mark.parametrize("workers", [1, 2])
def test_stream_equals_per_roi_kernel(
    recording: tuple[Reader, np.ndarray],
    block_cycles: int,
    window: int,
    expected_window: int,
    workers: int,
) -> None:
    reader, masks = recording
    reference = per_roi(reader, masks, window, expected_window)

    stream = TraceStream(
        reader,
        masks,
        0,
        0,
        window,
        expected_window,
        workers=workers,
        block_bytes=block_cycles * int(reader.header["bytesPerCycle"]),
    )
    blocks = list(stream)

    assert stream.total_lines == sum(FILE_CYCLES) * len(LINE_IDS) == reference.shape[0]
    assert [first for first, _ in blocks] == list(
        np.cumsum([0] + [block.shape[0] for _, block in blocks[:-1]])
    )
    result = np.concatenate([block for _, block in blocks], axis=0)
    assert result.dtype == np.float32
    assert np.count_nonzero(reference) > 0
    np.testing.assert_allclose(result, reference, rtol=2e-5, atol=1e-3)


def test_stream_of_roi_without_superpixels_is_zero(recording: tuple[Reader, np.ndarray]) -> None:
    reader, masks = recording
    masks = np.concatenate((masks, np.zeros((N_Y, N_X, 1), dtype=bool)), axis=2)
    masks[2, 3, 2] = True  # pixel 11 belongs to no superpixel

    result = np.concatenate([block for _, block in TraceStream(reader, masks, 0, 0, 2, 7)], axis=0)

    assert result.shape == (sum(FILE_CYCLES) * len(LINE_IDS), 3)
    assert np.count_nonzero(result[:, 2]) == 0
    assert np.count_nonzero(result[:, 0]) > 0
