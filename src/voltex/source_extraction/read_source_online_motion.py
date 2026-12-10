from __future__ import annotations

import numpy as np

from ..motion.get_online_motion import get_online_motion


def online_motion_sample_lines(lines_per_cycle: int, samples_per_cycle: int = 1) -> np.ndarray:
    """Zero-based lines of a cycle whose headers give the online motion offsets."""

    if (
        isinstance(samples_per_cycle, (bool, np.bool_))
        or not isinstance(samples_per_cycle, (int, np.integer))
        or samples_per_cycle <= 0
    ):
        raise ValueError("samples_per_cycle must be a positive integer")
    sample_count = min(int(samples_per_cycle), int(lines_per_cycle))
    return np.unique(
        np.floor(np.arange(sample_count) * int(lines_per_cycle) / sample_count).astype(np.int64)
    )


def online_motion_record(
    x: object,
    y: object,
    z: object,
    within_cycle: np.ndarray,
    lines_per_cycle: int,
    num_cycles: int,
    line_rate_hz: float | None,
) -> dict[str, object]:
    """Describe offsets read at ``within_cycle`` lines of every cycle, cycle by cycle."""

    if (
        line_rate_hz is None
        or isinstance(line_rate_hz, (bool, np.bool_))
        or not np.isscalar(line_rate_hz)
        or not np.isreal(line_rate_hz)
        or not np.isfinite(line_rate_hz)
        or float(line_rate_hz) <= 0
    ):
        raise ValueError("line_rate_hz must be a positive finite real scalar")
    rate = float(line_rate_hz)
    lines_per_cycle = int(lines_per_cycle)
    num_cycles = int(num_cycles)
    line_ids = (
        within_cycle[:, None]
        + np.arange(num_cycles, dtype=np.int64)[None, :] * lines_per_cycle
    ).reshape(-1, order="F")
    return {
        "x": np.asarray(x).reshape(-1),
        "y": np.asarray(y).reshape(-1),
        "z": np.asarray(z).reshape(-1),
        "line_ids": line_ids,
        "fs_offsets": rate / lines_per_cycle * within_cycle.size,
        "lines_per_cycle": lines_per_cycle,
        "num_cycles": num_cycles,
        "total_lines": lines_per_cycle * num_cycles,
        "line_rate_hz": rate,
        "sample_times_s": line_ids / rate,
    }


def read_source_online_motion(
    multi_data_files: object,
    samples_per_cycle: int = 1,
    line_rate_hz: float | None = None,
) -> dict[str, object]:
    """Read uniformly sampled online motion offsets from SLAP2 line headers.

    ``multi_data_files`` must expose canonical ``slap2_utils`` line-header
    indices, cycle count, and ``getLineHeader`` access. This package owns the
    selection and formatting of motion offsets while keeping global line IDs
    zero-based internally.
    """

    header_indices = multi_data_files.lineHeaderIdxs  # type: ignore[attr-defined]
    lines_per_cycle = len(header_indices)
    num_cycles = int(multi_data_files.numCycles)  # type: ignore[attr-defined]
    within_cycle = online_motion_sample_lines(lines_per_cycle, samples_per_cycle)
    # Validate the rate before any header is read.
    online_motion_record([], [], [], within_cycle, lines_per_cycle, 0, line_rate_hz)
    line_ids = (
        within_cycle[:, None]
        + np.arange(num_cycles, dtype=np.int64)[None, :] * lines_per_cycle
    ).reshape(-1, order="F")
    x, y, z = get_online_motion(multi_data_files, line_ids)
    return online_motion_record(x, y, z, within_cycle, lines_per_cycle, num_cycles, line_rate_hz)


__all__ = ["online_motion_record", "online_motion_sample_lines", "read_source_online_motion"]
