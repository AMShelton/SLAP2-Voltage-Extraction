"""Single-pass extraction of all integration-ROI traces of a recording.

:class:`Trace` and :class:`TracePixel` compute one ROI at a time over the
whole recording, reading each superpixel's samples separately. This module
computes the same estimator for every ROI while reading each data file once,
in blocks of cycles, so memory stays bounded and the files are read
sequentially.

For an ROI with superpixels ``p``, visited on fixed lines of every cycle::

    trace(t) = sum_p share_p * (k * x_p)(t)
               / (sum_p m_p(t) * (k * s_p)(t) + eps) * sum_p m_p(t)

``k`` is the temporal kernel, ``x_p`` the superpixel's samples on the lines
where it is visited (zero elsewhere), ``s_p`` the indicator of those lines,
``m_p`` the mean of its samples in a centered window of
``expected_window_width_lines``, and ``share_p`` the fraction of the
superpixel's pixels that the ROI selects. This is the computation of
:meth:`TracePixel.process`; results agree to single-precision rounding.

Line gains (``line_gain=True``). The formula above takes every visit of a
superpixel to have the same expected sample. In real recordings a superpixel
reads systematically differently on different lines of the cycle (by several
percent; lowest on a line that is not followed by another read of it), which
puts the scan cycle and its harmonics into the trace. With line gains the
model is ``E[x_p on line j] = m_p(t) * g_pj``: ``g_pj`` is fixed for the
recording, estimated as the mean sample of superpixel ``p`` on line ``j`` over
its mean sample on all its lines, from cycles spread over the recording. In
the formula ``s_p`` becomes ``g_pj`` on the visited lines, in the kernel term
and in the window mean alike; samples are not rescaled. For samples whose
variance is proportional to their mean this ratio of weighted sums is the
maximum-likelihood estimate of the common time course, and nothing is
filtered: kernel, sampling rate and bandwidth are unchanged.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from .trace import Trace
from .trace_pixel import _kernel

_EPS = float(np.finfo(np.float32).eps)
_SENTINEL = np.iinfo(np.int16).min
_BLOCK_BYTES = 64 * 1024 * 1024
_GAIN_CYCLES = 20_000  # cycles used to estimate the line gains of a recording
_GAIN_MIN_CYCLES = 1_000  # below this a gain would be noisier than the effect it corrects
_GAIN_CHUNKS = 20  # the cycles are taken in this many stretches spread over the recording


def _centered(values: np.ndarray, kernel: np.ndarray, first: int, stop: int) -> np.ndarray:
    """Samples ``[first, stop)`` of ``values`` convolved with a centered odd kernel, zero beyond the ends."""

    reach = (kernel.size - 1) // 2
    return np.convolve(values, kernel, mode="full")[reach + first : reach + stop]


@dataclass
class _RoiPlan:
    """Where one ROI's samples lie in a cycle, and its fixed kernel terms."""

    slots: np.ndarray  # positions in the stream's slot table
    superpixel: np.ndarray  # row of each slot's superpixel
    line: np.ndarray  # line of each slot within a cycle
    share: np.ndarray  # (n_superpixels,) selected / total pixels
    visits: np.ndarray  # (n_superpixels, lines_per_cycle) weight of each visit (1, or its line gain)
    visits_before: np.ndarray  # (n_superpixels, lines_per_cycle + 1) cumulative visits
    occupancy: np.ndarray  # (n_superpixels, lines_per_cycle) kernel sum over visits
    occupancy2: np.ndarray  # (n_superpixels, lines_per_cycle) squared-kernel sum over visits
    window_count: np.ndarray  # (n_superpixels, lines_per_cycle) visits in the expected window


class TraceStream:
    """Traces of several ROIs, computed block by block in one pass over the files.

    Iterating yields ``(first_line, traces)``: the zero-based line of the
    block's first sample and a ``(n_lines, n_rois)`` float32 array. Blocks are
    consecutive and cover the recording.

    With ``variance=True``, :meth:`blocks` also gives the variance factor of every
    sample (see ``_roi_block``); iteration is unchanged.

    With ``line_gain=True`` every visit counts with its line gain (see the module
    docstring); ``line_gain_cycles`` says how many cycles the gains come from, 0 when
    the recording is too short to estimate them, and :meth:`line_gains` gives them.

    With ``header_lines`` (zero-based lines of a cycle), ``x_offset_pix``,
    ``y_offset_pix`` and ``z_offset_um`` hold the online motion offsets in
    those lines' headers, ``(cycles, lines)``, once the stream has been read.
    """

    def __init__(
        self,
        multi_data_files: object,
        masks: np.ndarray,
        z_idx: int,
        ch_idx: int,
        window_width_lines: int,
        expected_window_width_lines: int,
        *,
        workers: int = 1,
        block_bytes: int = _BLOCK_BYTES,
        header_lines: Sequence[int] | None = None,
        variance: bool = False,
        line_gain: bool = False,
        gain_cycles: int = _GAIN_CYCLES,
    ) -> None:
        header = multi_data_files.header  # type: ignore[attr-defined]
        self.lines_per_cycle = int(header["linesPerCycle"])
        self._first_bytes = int(header["firstCycleOffsetBytes"])
        self._cycle_words = int(header["bytesPerCycle"]) // 2
        self._files = [
            Path(str(item.filename))
            for item in multi_data_files.hDataFiles  # type: ignore[attr-defined]
        ]
        # MATLAB lineage: only complete cycles of a file are read.
        self._file_cycles = np.asarray(
            [
                max(0, (path.stat().st_size - self._first_bytes) // (2 * self._cycle_words))
                for path in self._files
            ],
            dtype=np.int64,
        )
        self.num_cycles = int(self._file_cycles.sum())
        self.total_lines = self.num_cycles * self.lines_per_cycle
        self.n_rois = int(masks.shape[2])
        self._workers = max(1, int(workers))

        # Online motion offsets of the given lines of every cycle, decoded from the blocks as
        # they are read. Line header (bytes): 20-21 xOffset_pix (int16), 22-23 yOffset_pix
        # (int16), 32-35 zOffset_um (float32, in headers of 40 bytes or more).
        self._header_words: np.ndarray | None = None
        if header_lines is not None:
            starts = np.asarray(
                multi_data_files.lineHeaderIdxs,  # type: ignore[attr-defined]
                dtype=np.int64,
            )
            # Reader contract: lineHeaderIdxs is the one-based int16 position in the first cycle.
            self._header_words = (
                starts[np.asarray(header_lines, dtype=np.int64)] - 1 - self._first_bytes // 2
            )
            self._header_has_z = int(header["lineHeaderSizeBytes"]) >= 40
            shape = (self.num_cycles, self._header_words.size)
            self.x_offset_pix = np.zeros(shape, dtype=np.float64)
            self.y_offset_pix = np.zeros(shape, dtype=np.float64)
            self.z_offset_um = np.zeros(shape, dtype=np.float64)

        self._kernel = _kernel(int(window_width_lines)).astype(np.float64)
        self._kernel2 = self._kernel**2
        self._variance = bool(variance)
        self._reach = (self._kernel.size - 1) // 2
        width = int(expected_window_width_lines)
        # MATLAB lineage: conv(x, ones(width, 1), 'same') reaches floor(width / 2) lines ahead.
        self._ahead = width // 2
        self._behind = width - 1 - self._ahead
        halo_lines = max(self._reach, self._ahead + 1, self._behind)
        self._halo = -(-halo_lines // self.lines_per_cycle)
        self._block_cycles = max(1, int(block_bytes) // (2 * self._cycle_words))

        words: list[np.ndarray] = []
        self._plans: list[_RoiPlan] = []
        offset = 0
        for index in range(self.n_rois):
            trace = Trace(multi_data_files, z_idx, ch_idx)
            trace.set_pixel_idxs(masks[:, :, index], masks[:, :, index])
            plan, roi_words = self._plan(trace, offset)
            self._plans.append(plan)
            words.append(roi_words)
            offset += roi_words.size
        self._words = np.concatenate(words) if words else np.empty(0, dtype=np.int64)
        # Cycles the line gains were estimated from; 0 when every visit counts as 1.
        self.line_gain_cycles = 0
        self._slot_mean = np.zeros(self._words.size, dtype=np.float64)
        if line_gain:
            self._fit_line_gains(int(gain_cycles))

    def _plan(self, trace: Trace, offset: int) -> tuple[_RoiPlan, np.ndarray]:
        pixels = trace.trace_pixels
        lines_per_cycle = self.lines_per_cycle
        superpixel = np.concatenate(
            [np.full(pixel.line_idxs.size, row, dtype=np.int64) for row, pixel in enumerate(pixels)]
            or [np.empty(0, dtype=np.int64)]
        )
        line = np.concatenate(
            [pixel.line_idxs.astype(np.int64) for pixel in pixels] or [np.empty(0, dtype=np.int64)]
        )
        # MATLAB lineage: byte_offsets retain the reader's one-based int16 position.
        words = np.concatenate(
            [(pixel.byte_offsets.astype(np.int64) - 2) // 2 for pixel in pixels]
            or [np.empty(0, dtype=np.int64)]
        )
        visits = np.zeros((len(pixels), lines_per_cycle), dtype=np.float64)
        visits[superpixel, line] = 1
        visits_before, occupancy, occupancy2, window_count = self._tables(visits)
        share = np.asarray(
            [float(pixel.super_pixel_num_pixels_selected / pixel.super_pixel_num_pixels) for pixel in pixels],
            dtype=np.float64,
        )
        plan = _RoiPlan(
            slots=offset + np.arange(words.size, dtype=np.int64),
            superpixel=superpixel,
            line=line,
            share=share,
            visits=visits,
            visits_before=visits_before,
            occupancy=occupancy,
            occupancy2=occupancy2,
            window_count=window_count,
        )
        return plan, words

    def _tables(self, visits: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Cumulative weights, kernel sums (plain and squared) and window sums of a visit table."""

        lines_per_cycle = self.lines_per_cycle
        count = visits.shape[0]
        visits_before = np.concatenate((np.zeros((count, 1)), np.cumsum(visits, axis=1)), axis=1)
        # Kernel sum and window count for lines far from both ends of the recording.
        cycles = 2 * (-(-self._reach // lines_per_cycle)) + 3
        tiled = np.tile(visits, (1, cycles))
        middle = (cycles // 2) * lines_per_cycle

        def kernel_sum(kernel: np.ndarray) -> np.ndarray:
            if not count:
                return np.zeros((0, lines_per_cycle))
            return np.stack([_centered(row, kernel, middle, middle + lines_per_cycle) for row in tiled])

        shift = (-(-self._behind // lines_per_cycle) + 1) * lines_per_cycle
        phase = np.arange(lines_per_cycle, dtype=np.int64) + shift
        window_count = self._visits_before(visits_before, phase + self._ahead + 1) - self._visits_before(
            visits_before, phase - self._behind
        )
        return visits_before, kernel_sum(self._kernel), kernel_sum(self._kernel2), window_count

    def _fit_line_gains(self, gain_cycles: int) -> None:
        """Give every visit its line gain: the slot's mean sample over its superpixel's mean sample."""

        if self.num_cycles < _GAIN_MIN_CYCLES or not self._words.size:
            return
        wanted = max(int(gain_cycles), _GAIN_MIN_CYCLES)
        if wanted >= self.num_cycles:
            stretches = [
                (first, min(self.num_cycles, first + self._block_cycles))
                for first in range(0, self.num_cycles, self._block_cycles)
            ]
        else:
            length = max(1, wanted // _GAIN_CHUNKS)
            starts = np.linspace(0, self.num_cycles - length, _GAIN_CHUNKS).astype(np.int64)
            stretches = [(int(first), int(first) + length) for first in starts]
        total = np.zeros(self._words.size, dtype=np.float64)
        used = 0
        for first, stop in stretches:
            total += self._read(first, stop).sum(axis=1, dtype=np.float64)
            used += stop - first
        self._slot_mean = total / used
        self.line_gain_cycles = used
        for index, plan in enumerate(self._plans):
            count = plan.share.size
            if not count:
                continue
            mean = self._slot_mean[plan.slots]
            level = np.bincount(plan.superpixel, mean, count) / np.bincount(plan.superpixel, minlength=count)
            gain = np.where(level[plan.superpixel] > 0, mean / np.maximum(level[plan.superpixel], _EPS), 1.0)
            visits = np.zeros_like(plan.visits)
            visits[plan.superpixel, plan.line] = gain
            visits_before, occupancy, occupancy2, window_count = self._tables(visits)
            self._plans[index] = replace(
                plan,
                visits=visits,
                visits_before=visits_before,
                occupancy=occupancy,
                occupancy2=occupancy2,
                window_count=window_count,
            )

    def line_gains(self) -> np.ndarray:
        """Gain of every ROI on every line of the cycle, ``(n_rois, lines_per_cycle)``.

        The mean sample of the ROI's superpixels read on that line over their mean sample on all
        their lines (the per-superpixel gains pooled by brightness). NaN where the ROI is not read;
        all ones where it is when the gains were not estimated.
        """
        gains = np.full((self.n_rois, self.lines_per_cycle), np.nan)
        for index, plan in enumerate(self._plans):
            count = plan.share.size
            if not count:
                continue
            read = np.bincount(plan.line, minlength=self.lines_per_cycle) > 0
            if not self.line_gain_cycles:
                gains[index, read] = 1.0
                continue
            mean = self._slot_mean[plan.slots]
            level = np.bincount(plan.superpixel, mean, count) / np.bincount(plan.superpixel, minlength=count)
            on_line = np.bincount(plan.line, mean, self.lines_per_cycle)
            expected = np.bincount(plan.line, level[plan.superpixel], self.lines_per_cycle)
            gains[index, read] = on_line[read] / np.maximum(expected[read], _EPS)
        return gains

    def _visits_before(self, visits_before: np.ndarray, position: np.ndarray) -> np.ndarray:
        """Visits of each superpixel on lines before ``position`` (lines numbered from zero)."""

        per_cycle = visits_before[:, -1:]
        return per_cycle * (position // self.lines_per_cycle)[None, :] + visits_before[
            :, position % self.lines_per_cycle
        ]

    def _read(self, first_cycle: int, stop_cycle: int) -> np.ndarray:
        """Samples of every slot for cycles ``[first_cycle, stop_cycle)``: ``(slots, cycles)``."""

        out = np.empty((self._words.size, stop_cycle - first_cycle), dtype=np.float32)
        ends = np.cumsum(self._file_cycles)
        starts = ends - self._file_cycles
        for path, start, end in zip(self._files, starts, ends, strict=True):
            lo, hi = max(first_cycle, int(start)), min(stop_cycle, int(end))
            if lo >= hi:
                continue
            block = np.fromfile(
                path,
                dtype="<i2",
                count=(hi - lo) * self._cycle_words,
                offset=self._first_bytes + (lo - int(start)) * 2 * self._cycle_words,
            ).reshape(hi - lo, self._cycle_words)
            if self._header_words is not None:
                cycles = slice(lo, hi)
                self.x_offset_pix[cycles] = block[:, self._header_words + 10]
                self.y_offset_pix[cycles] = block[:, self._header_words + 11]
                if self._header_has_z:
                    low = block[:, self._header_words + 16].astype(np.uint16).astype(np.uint32)
                    high = block[:, self._header_words + 17].astype(np.uint16).astype(np.uint32)
                    self.z_offset_um[cycles] = (low | (high << 16)).view(np.float32)
            values = block[:, self._words]
            # MATLAB lineage: int16 minimum is the acquisition sentinel and maps to zero.
            values[values == _SENTINEL] = 0
            out[:, lo - first_cycle : hi - first_cycle] = values.T
        return out

    def _roi_block(
        self,
        plan: _RoiPlan,
        samples: np.ndarray,
        loaded: tuple[int, int],
        core: tuple[int, int],
        variance: bool = False,
    ) -> np.ndarray | tuple[np.ndarray, np.ndarray]:
        """Trace of one ROI over the core cycles; with ``variance`` also its variance factor."""
        lines_per_cycle = self.lines_per_cycle
        n_superpixels = plan.share.size
        cycles = loaded[1] - loaded[0]
        n_core = (core[1] - core[0]) * lines_per_cycle
        if not n_superpixels:
            empty = np.zeros(n_core, dtype=np.float32)
            return (empty, np.full(n_core, np.inf, dtype=np.float32)) if variance else empty
        dense = np.zeros((n_superpixels, cycles, lines_per_cycle), dtype=np.float32)
        dense[plan.superpixel, :, plan.line] = samples[plan.slots]
        dense = dense.reshape(n_superpixels, cycles * lines_per_cycle)
        first = (core[0] - loaded[0]) * lines_per_cycle
        stop = first + n_core

        weighted = _centered(plan.share @ dense, self._kernel, first, stop)
        cumulative = np.zeros((n_superpixels, dense.shape[1] + 1), dtype=np.float64)
        np.cumsum(dense, axis=1, dtype=np.float64, out=cumulative[:, 1:])

        origin = loaded[0] * lines_per_cycle
        line = origin + np.arange(first, stop, dtype=np.int64)
        interior = line[0] >= max(self._behind, self._reach) and line[-1] + max(
            self._ahead + 1, self._reach
        ) <= self.total_lines - 1
        if interior:
            window_sum = (
                cumulative[:, first + self._ahead + 1 : stop + self._ahead + 1]
                - cumulative[:, first - self._behind : stop - self._behind]
            )
            shape = (n_superpixels, core[1] - core[0], lines_per_cycle)
            expected = (window_sum.reshape(shape) / (plan.window_count[:, None, :] + _EPS)).reshape(
                n_superpixels, n_core
            )
            sum_expected_weighted = (
                (expected.reshape(shape) * plan.occupancy[:, None, :]).sum(axis=0).reshape(n_core)
            )
            occupancy = occupancy2 = None
        else:
            upper = np.minimum(line + self._ahead + 1, self.total_lines)
            lower = np.maximum(line - self._behind, 0)
            window_sum = cumulative[:, upper - origin] - cumulative[:, lower - origin]
            count = self._visits_before(plan.visits_before, upper) - self._visits_before(
                plan.visits_before, lower
            )
            expected = window_sum / (count + _EPS)
            occupancy = np.stack(
                [_centered(np.tile(row, cycles), self._kernel, first, stop) for row in plan.visits]
            )
            sum_expected_weighted = (expected * occupancy).sum(axis=0)
            occupancy2 = (
                np.stack(
                    [_centered(np.tile(row, cycles), self._kernel2, first, stop) for row in plan.visits]
                )
                if variance
                else None
            )
        sum_expected = expected.sum(axis=0)
        trace = np.asarray(
            weighted / (sum_expected_weighted + _EPS) * sum_expected, dtype=np.float32
        )
        if not variance:
            return trace
        # Variance factor, after GIAnT-Python #89: the trace is sum_p share_p * (kernel * x_p), scaled by
        # sum_expected / sum_expected_weighted. For samples whose variance is proportional to their mean,
        # Var[trace] = g * trace * factor with
        #   factor = sum_expected * sum_p share_p^2 e_p F2_p / (sum_p e_p F1_p * sum_p share_p e_p F1_p),
        # F1_p and F2_p the sums of the kernel and of its square over the visits of superpixel p. With one
        # superpixel this is F2 / F1^2, the reciprocal of the effective number of samples.
        share = plan.share[:, None]
        if occupancy is None:
            shape = (n_superpixels, core[1] - core[0], lines_per_cycle)
            cube = expected.reshape(shape)
            numerator = (cube * (share**2)[:, :, None] * plan.occupancy2[:, None, :]).sum(axis=0).reshape(n_core)
            signal = (cube * share[:, :, None] * plan.occupancy[:, None, :]).sum(axis=0).reshape(n_core)
        else:
            numerator = (expected * share**2 * occupancy2).sum(axis=0)
            signal = (expected * share * occupancy).sum(axis=0)
        denominator = sum_expected_weighted * signal
        with np.errstate(divide="ignore", invalid="ignore"):
            factor = np.where(denominator > 0, sum_expected * numerator / denominator, np.inf)
        return trace, np.asarray(factor, dtype=np.float32)

    def __iter__(self) -> Iterator[tuple[int, np.ndarray]]:
        for first_line, traces, _ in self.blocks():
            yield first_line, traces

    def blocks(self) -> Iterator[tuple[int, np.ndarray, np.ndarray | None]]:
        """Like iteration, with the variance factor of each sample as a third item.

        The third item is ``None`` unless the stream was made with ``variance=True``.
        """
        variance = self._variance
        loaded_first = 0
        loaded: np.ndarray | None = None
        executor = ThreadPoolExecutor(self._workers) if self._workers > 1 and self.n_rois > 1 else None
        try:
            for core_first in range(0, self.num_cycles, self._block_cycles):
                core_stop = min(self.num_cycles, core_first + self._block_cycles)
                first = max(0, core_first - self._halo)
                stop = min(self.num_cycles, core_stop + self._halo)
                if loaded is None:
                    loaded = self._read(first, stop)
                else:
                    kept = loaded[:, first - loaded_first :]
                    loaded = np.concatenate(
                        (kept, self._read(loaded_first + loaded.shape[1], stop)), axis=1
                    )
                loaded_first = first
                arguments = (loaded, (first, stop), (core_first, core_stop), variance)
                if executor is None:
                    columns: Sequence = [self._roi_block(plan, *arguments) for plan in self._plans]
                else:
                    columns = list(
                        executor.map(lambda plan: self._roi_block(plan, *arguments), self._plans)
                    )
                empty = np.zeros(((core_stop - core_first) * self.lines_per_cycle, 0), np.float32)
                if variance:
                    block = np.stack([c[0] for c in columns], axis=1) if columns else empty
                    factor = np.stack([c[1] for c in columns], axis=1) if columns else empty
                else:
                    block = np.stack(columns, axis=1) if columns else empty
                    factor = None
                yield core_first * self.lines_per_cycle, block, factor
        finally:
            if executor is not None:
                executor.shutdown(wait=True)


__all__ = ["TraceStream"]
