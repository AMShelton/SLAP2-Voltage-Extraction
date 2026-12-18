"""Contract tests against the real SLAP2 reader and a real recording.

The other tests use hand-built reader doubles, which can only confirm that the
package agrees with itself. These tests read the example recording that ships
with ``slap2_utils`` (old metadata format, 28 fast-z planes, integration ROIs)
through the real reader, and check the conventions the trace kernel depends on:
the one-based plane number of each line, the numbering of mask pixels, and the
position of each superpixel's sample in a line.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

slap2_utils = pytest.importorskip("slap2_utils")
voltage_module = pytest.importorskip("slap2_voltage_extraction.voltage")
Trace = pytest.importorskip("slap2_voltage_extraction.trace").Trace

EXAMPLE = Path(slap2_utils.__file__).parent / "examples" / "3DExampleScan.dat"
pytestmark = pytest.mark.skipif(
    not EXAMPLE.is_file(), reason="slap2_utils example recording is not installed"
)
Z_IDX = 9  # a plane of the example recording with several integration ROIs
WINDOW, EXPECTED_WINDOW = 4, 301


@pytest.fixture(scope="module")
def reader() -> object:
    return slap2_utils.MultiDataFiles(str(EXAMPLE))


@pytest.fixture(scope="module")
def rois(reader: object) -> np.ndarray:
    masks, _, _ = voltage_module.discover_voltage_rois(reader, Z_IDX, 0)
    assert masks.shape[2] > 50
    return masks


def test_every_discovered_roi_is_sampled_on_its_own_plane(reader: object, rois: np.ndarray) -> None:
    plane = np.asarray(reader.lineFastZIdxs).astype(int)
    for index in range(rois.shape[2]):
        trace = Trace(reader, Z_IDX, 0)
        trace.set_pixel_idxs((), rois[:, :, index])
        lines = np.unique(np.concatenate([pixel.line_idxs for pixel in trace.trace_pixels]))
        assert lines.size > 0
        # The reader numbers planes from one; z_idx counts them from zero.
        assert np.all(plane[lines.astype(int)] == Z_IDX + 1)


def test_roi_mask_pixels_are_found_in_the_parse_plan(reader: object, rois: np.ndarray) -> None:
    """Mask pixels are numbered as the parse plan numbers DMD pixels.

    With the plan's numbering most pixels of a typical mask belong to one of
    the plane's superpixels (median 0.90 here; the masks of ROIs on other
    planes overlap the plane only in part). With rows and columns exchanged
    a mask hits the plan almost nowhere (median 0.07).
    """

    found = []
    for index in range(rois.shape[2]):
        trace = Trace(reader, Z_IDX, 0)
        trace.set_pixel_idxs((), rois[:, :, index])
        selected = sum(float(pixel.super_pixel_num_pixels_selected) for pixel in trace.trace_pixels)
        found.append(selected / np.count_nonzero(rois[:, :, index]))
    assert np.median(found) > 0.5
    assert np.max(found) == 1.0


def test_trace_equals_estimator_computed_from_reader_line_data(reader: object, rois: np.ndarray) -> None:
    """Samples located by byte offset equal those the reader returns line by line."""

    lines_per_cycle = int(reader.header["linesPerCycle"])
    cycles = int(reader.numCycles)
    plane = np.asarray(reader.lineFastZIdxs).astype(int)
    trace = Trace(reader, Z_IDX, 0)
    trace.set_pixel_idxs(rois[:, :, 0], rois[:, :, 0])
    result, _ = trace.process(WINDOW, EXPECTED_WINDOW)

    kernel = np.exp(-np.abs(np.arange(-4 * WINDOW, 4 * WINDOW + 1)) / WINDOW)
    half = EXPECTED_WINDOW // 2
    numerator = np.zeros(lines_per_cycle * cycles)
    expected_sum = np.zeros_like(numerator)
    expected_weighted = np.zeros_like(numerator)
    for pixel in trace.trace_pixels:
        data = np.zeros((lines_per_cycle, cycles))
        sampled = np.zeros((lines_per_cycle, cycles))
        for line in range(lines_per_cycle):
            ids = np.asarray(reader.lineSuperPixelIDs[line]).reshape(-1)
            position = np.flatnonzero(ids == pixel.super_pixel_id)
            if plane[line] != Z_IDX + 1 or not position.size:
                continue
            values = reader.getLineData(
                np.full(cycles, line + 1), np.arange(1, cycles + 1), [1]
            )
            data[line] = [float(np.asarray(v).reshape(-1)[position[0]]) for v in values]
            sampled[line] = 1
        data[data == np.iinfo(np.int16).min] = 0
        x, s = data.reshape(-1, order="F"), sampled.reshape(-1, order="F")
        share = float(pixel.super_pixel_num_pixels_selected / pixel.super_pixel_num_pixels)
        numerator += share * np.convolve(x, kernel, "same")
        box = np.ones(EXPECTED_WINDOW)
        mean = np.convolve(x, box, "full")[half : half + x.size] / (
            np.convolve(s, box, "full")[half : half + x.size] + np.finfo(np.float32).eps
        )
        expected_sum += mean
        expected_weighted += mean * np.convolve(s, kernel, "same")
    reference = numerator / (expected_weighted + np.finfo(np.float32).eps) * expected_sum

    assert np.count_nonzero(reference) > 0
    np.testing.assert_allclose(result, reference, rtol=2e-4, atol=1e-3)


def test_stream_equals_per_roi_kernel_on_real_recording(reader: object, rois: np.ndarray) -> None:
    """Blocks of a few cycles, so the path for lines far from both ends is used as well."""

    TraceStream = pytest.importorskip("slap2_voltage_extraction.trace").TraceStream
    masks = rois[:, :, :6]
    columns = []
    for index in range(masks.shape[2]):
        trace = Trace(reader, Z_IDX, 0)
        trace.set_pixel_idxs(masks[:, :, index], masks[:, :, index])
        columns.append(trace.process(WINDOW, EXPECTED_WINDOW)[0])
    reference = np.stack(columns, axis=1)

    stream = TraceStream(
        reader, masks, Z_IDX, 0, WINDOW, EXPECTED_WINDOW,
        block_bytes=9 * int(reader.header["bytesPerCycle"]),
    )
    result = np.concatenate([block for _, block in stream], axis=0)

    assert np.count_nonzero(reference) > 0
    np.testing.assert_allclose(result, reference, rtol=2e-5, atol=1e-3)
