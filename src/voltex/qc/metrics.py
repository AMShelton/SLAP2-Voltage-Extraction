"""Pure numerical QC functions for polarity-corrected voltage traces."""

from __future__ import annotations

from collections.abc import Iterable

import numpy as np
from scipy.ndimage import median_filter
from scipy.signal import find_peaks, peak_widths


def _trace(values: Iterable[float] | np.ndarray) -> np.ndarray:
    trace = np.asarray(values, dtype=np.float64)
    if trace.ndim != 1:
        raise ValueError("trace must be one-dimensional")
    return trace


def _positive_rate(sample_rate_hz: float) -> float:
    rate = float(sample_rate_hz)
    if not np.isfinite(rate) or rate <= 0:
        raise ValueError("sample_rate_hz must be positive and finite")
    return rate


def _positive_parameter(value: float, name: str) -> float:
    result = float(value)
    if not np.isfinite(result) or result <= 0:
        raise ValueError(f"{name} must be positive and finite")
    return result


def _finite_segments(finite: np.ndarray) -> list[tuple[int, int]]:
    padded = np.pad(finite.astype(np.int8), (1, 1))
    edges = np.flatnonzero(np.diff(padded))
    return [(int(start), int(stop)) for start, stop in edges.reshape(-1, 2)]


def robust_noise_sigma(values: Iterable[float] | np.ndarray) -> float:
    """Estimate point noise from adjacent finite differences using MAD."""

    trace = _trace(values)
    adjacent = np.isfinite(trace[:-1]) & np.isfinite(trace[1:])
    differences = np.diff(trace)[adjacent]
    if differences.size == 0:
        return float("nan")
    center = np.median(differences)
    mad = np.median(np.abs(differences - center))
    return float(1.4826 * mad / np.sqrt(2.0))


def _robust_scale(values: np.ndarray) -> float:
    finite = values[np.isfinite(values)]
    if finite.size == 0:
        return float("nan")
    center = np.median(finite)
    return float(1.4826 * np.median(np.abs(finite - center)))


def detect_spikes(
    values: Iterable[float] | np.ndarray,
    sample_rate_hz: float,
    *,
    threshold_sigma: float = 6.0,
    min_distance_s: float = 0.001,
    baseline_window_s: float = 0.02,
) -> list[dict[str, float | int]]:
    """Find positive excursions in polarity-corrected dF/F."""

    trace = _trace(values)
    rate = _positive_rate(sample_rate_hz)
    threshold_sigma = _positive_parameter(threshold_sigma, "threshold_sigma")
    min_distance_s = _positive_parameter(min_distance_s, "min_distance_s")
    baseline_window_s = _positive_parameter(baseline_window_s, "baseline_window_s")
    distance = max(1, int(np.ceil(min_distance_s * rate)))
    baseline_window = max(3, int(np.ceil(baseline_window_s * rate)))
    if baseline_window % 2 == 0:
        baseline_window += 1
    candidates: list[dict[str, float | int]] = []
    for start, stop in _finite_segments(np.isfinite(trace)):
        segment = trace[start:stop]
        if segment.size < 3:
            continue
        window = min(baseline_window, segment.size if segment.size % 2 else segment.size - 1)
        if window < 3:
            continue
        baseline = median_filter(segment, size=window, mode="nearest")
        residual = segment - baseline
        noise = _robust_scale(residual)
        if not np.isfinite(noise) or noise <= 0:
            continue
        prominence = threshold_sigma * noise
        peaks, properties = find_peaks(
            residual,
            height=prominence,
            prominence=prominence,
            distance=distance,
        )
        if peaks.size == 0:
            continue
        widths = peak_widths(residual, peaks, rel_height=0.5)[0]
        for index, peak in enumerate(peaks):
            peak_prominence = float(properties["prominences"][index])
            sample = start + int(peak)
            candidates.append(
                {
                    "sample": sample,
                    "time_s": sample / rate,
                    "amplitude": float(residual[peak]),
                    "prominence": peak_prominence,
                    "snr": peak_prominence / noise,
                    "width_ms": float(1000.0 * widths[index] / rate),
                }
            )
    return candidates


def detect_steps(
    values: Iterable[float] | np.ndarray,
    sample_rate_hz: float,
    *,
    threshold_sigma: float = 8.0,
    window_s: float = 0.05,
    min_separation_s: float = 0.25,
) -> list[dict[str, float | int | str]]:
    """Find persistent changes between adjacent pre/post windows."""

    trace = _trace(values)
    rate = _positive_rate(sample_rate_hz)
    threshold_sigma = _positive_parameter(threshold_sigma, "threshold_sigma")
    window_s = _positive_parameter(window_s, "window_s")
    min_separation_s = _positive_parameter(min_separation_s, "min_separation_s")
    window = max(2, int(np.ceil(window_s * rate)))
    separation = max(1, int(np.ceil(min_separation_s * rate)))
    candidates: list[dict[str, float | int | str]] = []
    for start, stop in _finite_segments(np.isfinite(trace)):
        segment = trace[start:stop]
        if segment.size < 2 * window + 1:
            continue
        cumulative = np.concatenate(([0.0], np.cumsum(segment)))
        positions = np.arange(window, segment.size - window + 1)
        before = (cumulative[positions] - cumulative[positions - window]) / window
        after = (cumulative[positions + window] - cumulative[positions]) / window
        contrast = after - before
        contrast_noise = _robust_scale(contrast)
        if not np.isfinite(contrast_noise) or contrast_noise <= 0:
            continue
        threshold = threshold_sigma * contrast_noise
        peaks, _ = find_peaks(np.abs(contrast), height=threshold, distance=separation)
        for peak in peaks:
            local = int(positions[peak])
            before_median = float(np.median(segment[local - window : local]))
            after_median = float(np.median(segment[local : local + window]))
            change = after_median - before_median
            if abs(change) < threshold:
                continue
            sample = start + local
            candidates.append(
                {
                    "sample": sample,
                    "time_s": sample / rate,
                    "change": change,
                    "magnitude": abs(change),
                    "snr": abs(change) / contrast_noise,
                    "direction": "up" if change > 0 else "down",
                    "window_ms": 1000.0 * window / rate,
                }
            )
    return candidates


__all__ = ["detect_spikes", "detect_steps", "robust_noise_sigma"]