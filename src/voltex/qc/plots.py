"""Voltage-specific QC figures built from summary data and metric tables."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from .io import VoltageSummary


COLORS = ("#006d77", "#e29578", "#4d908e", "#bc4749", "#577590", "#f4a261")


def _display_trace(values: np.ndarray, max_points: int = 20_000) -> tuple[np.ndarray, np.ndarray]:
    if values.size <= max_points:
        return np.arange(values.size), values
    edges = np.linspace(0, values.size, max_points + 1, dtype=np.int64)
    samples = np.empty(max_points, dtype=np.int64)
    displayed = np.empty(max_points, dtype=np.float64)
    center = float(np.nanmedian(values))
    for index, (start, stop) in enumerate(zip(edges[:-1], edges[1:], strict=True)):
        segment = values[start:stop]
        finite = np.flatnonzero(np.isfinite(segment))
        if finite.size == 0:
            samples[index] = start
            displayed[index] = np.nan
        else:
            chosen = int(finite[np.argmax(np.abs(segment[finite] - center))])
            samples[index] = start + chosen
            displayed[index] = segment[chosen]
    return samples, displayed


def _motion_spans(axis: plt.Axes, motion: np.ndarray, rate: float, offset: int = 0) -> None:
    padded = np.pad(motion.astype(np.int8), (1, 1))
    edges = np.flatnonzero(np.diff(padded)).reshape(-1, 2)
    for start, stop in edges:
        axis.axvspan((offset + start) / rate, (offset + stop) / rate, color="#7f8c8d", alpha=0.16, lw=0)


def _metric_rows(analysis: dict[str, Any], table: str, path_name: str) -> list[dict[str, Any]]:
    return [row for row in analysis[table] if row["path"] == path_name]


def plot_global_summary(
    summary: VoltageSummary,
    analysis: dict[str, Any],
    output: str | Path,
) -> Path:
    """Plot ROI geometry, full-session traces, motion, and event counts."""

    paths = summary.paths
    figure, axes = plt.subplots(len(paths), 3, figsize=(16, max(4.2, 4.2 * len(paths))), squeeze=False)
    for row_index, path_name in enumerate(paths):
        rate = summary.sample_rate_hz(path_name)
        n_rois = summary.n_rois(path_name)
        profiles = summary.profiles(path_name)
        motion = summary.motion_censor(path_name)
        geometry_axis, trace_axis, metric_axis = axes[row_index]
        geometry_axis.imshow(np.max(profiles, axis=0), cmap="gray", origin="lower")
        for roi, profile in enumerate(profiles):
            coordinates = np.argwhere(profile > 0)
            if coordinates.size:
                y, x = np.mean(coordinates, axis=0)
                geometry_axis.text(x, y, str(roi + 1), color=COLORS[roi % len(COLORS)], fontsize=9, weight="bold")
        geometry_axis.set_title(f"{path_name}: integration ROIs")
        geometry_axis.set_axis_off()

        roi_rows = _metric_rows(analysis, "roi_metrics", path_name)
        trace_offset = 6.0
        for roi in range(n_rois):
            dff = summary.trace(path_name, "dff", roi)
            samples, displayed = _display_trace(dff)
            scale = float(roi_rows[roi]["dff_robust_std"])
            scale = scale if np.isfinite(scale) and scale > 0 else 1.0
            center = float(np.nanmedian(dff))
            center = center if np.isfinite(center) else 0.0
            trace_axis.plot(
                samples / rate,
                (displayed - center) / scale + trace_offset * roi,
                lw=0.55,
                color=COLORS[roi % len(COLORS)],
            )
        _motion_spans(trace_axis, motion, rate)
        trace_axis.set_title("Polarity-corrected dF/F (robust-scale normalized)")
        trace_axis.set_xlabel("Session time (s)")
        trace_axis.set_ylabel("ROI, vertically offset")
        trace_axis.set_yticks(
            [trace_offset * roi for roi in range(n_rois)],
            [str(roi + 1) for roi in range(n_rois)],
        )

        spike_rows = _metric_rows(analysis, "spike_candidates", path_name)
        step_rows = _metric_rows(analysis, "step_candidates", path_name)
        spike_counts = [sum(int(item["roi"]) == roi + 1 for item in spike_rows) for roi in range(n_rois)]
        step_counts = [sum(int(item["roi"]) == roi + 1 for item in step_rows) for roi in range(n_rois)]
        positions = np.arange(1, n_rois + 1)
        metric_axis.bar(positions - 0.18, spike_counts, width=0.36, label="Positive excursions", color="#006d77")
        metric_axis.bar(positions + 0.18, step_counts, width=0.36, label="Step candidates", color="#e29578")
        metric_axis.set_title("Candidate counts")
        metric_axis.set_xlabel("ROI")
        metric_axis.set_ylabel("Count")
        metric_axis.set_xticks(positions)
        metric_axis.set_ylim(0, max(1.0, 1.1 * max(spike_counts + step_counts, default=0)))
        metric_axis.legend(frameon=False)
    figure.suptitle(f"Voltage QC: {summary.path.parent.name}", fontsize=15)
    figure.tight_layout()
    destination = Path(output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(destination, dpi=160, bbox_inches="tight")
    plt.close(figure)
    return destination


def plot_trial_summary(
    summary: VoltageSummary,
    analysis: dict[str, Any],
    path_name: str,
    trial_index: int,
    output: str | Path,
) -> Path:
    """Plot normalized fluorescence, voltage, events, and motion for one trial."""

    rate = summary.sample_rate_hz(path_name)
    trial_slice = summary.trial_slices(path_name)[trial_index]
    motion = summary.motion_censor(path_name)[trial_slice]
    n_rois = summary.n_rois(path_name)
    figure, axes = plt.subplots(3, 1, figsize=(14, 8), sharex=True, gridspec_kw={"height_ratios": [2, 2, 0.45]})
    raw_axis, dff_axis, motion_axis = axes
    for roi in range(n_rois):
        raw = summary.trace(path_name, "raw_f", roi)[trial_slice]
        f0 = summary.trace(path_name, "f0", roi)[trial_slice]
        dff = summary.trace(path_name, "dff", roi)[trial_slice]
        scale = abs(float(np.nanmedian(f0)))
        scale = scale if np.isfinite(scale) and scale > np.finfo(float).eps else 1.0
        samples, displayed_raw = _display_trace((raw - f0) / scale)
        _, displayed_f0 = _display_trace(np.zeros_like(f0))
        time = samples / rate
        offset = 0.15 * roi
        raw_axis.plot(time, displayed_raw + offset, lw=0.65, color=COLORS[roi % len(COLORS)], label=f"ROI {roi + 1}")
        raw_axis.plot(time, displayed_f0 + offset, lw=0.5, color="#222222", alpha=0.45)
        samples, displayed_dff = _display_trace(dff)
        dff_axis.plot(samples / rate, displayed_dff + offset, lw=0.65, color=COLORS[roi % len(COLORS)])
    trial_spikes = [
        row for row in analysis["spike_candidates"]
        if row["path"] == path_name and int(row["trial"]) == trial_index + 1
    ]
    trial_steps = [
        row for row in analysis["step_candidates"]
        if row["path"] == path_name and int(row["trial"]) == trial_index + 1
    ]
    for row in trial_spikes:
        dff_axis.axvline(float(row["sample_in_trial"]) / rate, color="#006d77", alpha=0.25, lw=0.7)
    for row in trial_steps:
        dff_axis.axvline(float(row["sample_in_trial"]) / rate, color="#bc4749", alpha=0.45, lw=0.8)
    for axis in (raw_axis, dff_axis):
        _motion_spans(axis, motion, rate)
    raw_axis.set_title("Raw fluorescence relative to F0; black line is F0")
    raw_axis.set_ylabel("Normalized + ROI offset")
    dff_axis.set_title("Polarity-corrected dF/F; teal=positive excursion, red=step candidate")
    dff_axis.set_ylabel("dF/F + ROI offset")
    time = np.arange(motion.size) / rate
    motion_axis.fill_between(time, 0, motion.astype(float), color="#7f8c8d", step="post")
    motion_axis.set_ylim(0, 1.05)
    motion_axis.set_yticks([0, 1], ["valid", "censored"])
    motion_axis.set_xlabel("Trial time (s)")
    figure.suptitle(f"{path_name} trial {trial_index + 1:03d}")
    figure.tight_layout()
    destination = Path(output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(destination, dpi=150, bbox_inches="tight")
    plt.close(figure)
    return destination


def plot_candidate_summary(
    summary: VoltageSummary,
    rows: list[dict[str, Any]],
    output: str | Path,
    *,
    title: str,
    window_s: float,
    max_candidates: int = 12,
) -> Path | None:
    """Plot the strongest candidate-centered voltage snippets."""

    if not rows:
        return None
    selected = sorted(rows, key=lambda row: float(row["snr"]), reverse=True)[:max_candidates]
    columns = 3
    rows_count = int(np.ceil(len(selected) / columns))
    figure, axes = plt.subplots(rows_count, columns, figsize=(13, 3.1 * rows_count), squeeze=False)
    for axis, row in zip(axes.flat, selected, strict=False):
        path_name = str(row["path"])
        rate = summary.sample_rate_hz(path_name)
        trace = summary.trace(path_name, "dff", int(row["roi"]) - 1)
        center = int(row["sample_in_path"])
        radius = max(1, int(np.ceil(window_s * rate)))
        start = max(0, center - radius)
        stop = min(trace.size, center + radius + 1)
        time_ms = 1000.0 * (np.arange(start, stop) - center) / rate
        axis.plot(time_ms, trace[start:stop], color="#006d77", lw=0.9)
        axis.axvline(0, color="#bc4749", lw=0.8)
        axis.set_title(f"{path_name} ROI {row['roi']} trial {row['trial']} | SNR {float(row['snr']):.1f}", fontsize=9)
        axis.set_xlabel("Time from candidate (ms)")
        axis.set_ylabel("dF/F")
    for axis in axes.flat[len(selected):]:
        axis.set_visible(False)
    figure.suptitle(title)
    figure.tight_layout()
    destination = Path(output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(destination, dpi=160, bbox_inches="tight")
    plt.close(figure)
    return destination


def plot_concordance(analysis: dict[str, Any], output: str | Path) -> Path | None:
    """Plot exploratory all-ROI correlation matrices by imaging path."""

    paths = analysis["paths"]
    if not any(int(item["n_rois"]) > 1 for item in paths):
        return None
    figure, axes = plt.subplots(1, len(paths), figsize=(5 * len(paths), 4.5), squeeze=False)
    for axis, path_info in zip(axes.flat, paths, strict=True):
        path_name = str(path_info["path"])
        count = int(path_info["n_rois"])
        matrix = np.eye(count)
        for row in _metric_rows(analysis, "roi_concordance", path_name):
            left = int(row["roi_a"]) - 1
            right = int(row["roi_b"]) - 1
            matrix[left, right] = matrix[right, left] = float(row["pearson_r"])
        image = axis.imshow(matrix, vmin=-1, vmax=1, cmap="coolwarm")
        axis.set_title(f"{path_name} ROI concordance")
        axis.set_xlabel("ROI")
        axis.set_ylabel("ROI")
        axis.set_xticks(range(count), range(1, count + 1))
        axis.set_yticks(range(count), range(1, count + 1))
        figure.colorbar(image, ax=axis, shrink=0.8, label="Pearson r")
    figure.tight_layout()
    destination = Path(output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(destination, dpi=160, bbox_inches="tight")
    plt.close(figure)
    return destination


__all__ = ["plot_candidate_summary", "plot_concordance", "plot_global_summary", "plot_trial_summary"]