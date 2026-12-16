"""Compute reusable voltage QC tables from a completed summary."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from .io import VoltageSummary
from .metrics import detect_spikes, detect_steps, robust_noise_sigma


@dataclass(frozen=True)
class QCConfig:
    """Candidate-detection settings used to produce descriptive QC tables."""

    spike_threshold_sigma: float = 6.0
    spike_min_distance_s: float = 0.001
    spike_baseline_window_s: float = 0.02
    step_threshold_sigma: float = 8.0
    step_window_s: float = 0.05
    step_min_separation_s: float = 0.25
    motion_edge_s: float = 0.025
    concordance_max_samples: int = 100_000

    def __post_init__(self) -> None:
        for name in (
            "spike_threshold_sigma",
            "spike_min_distance_s",
            "spike_baseline_window_s",
            "step_threshold_sigma",
            "step_window_s",
            "step_min_separation_s",
            "motion_edge_s",
        ):
            value = float(getattr(self, name))
            if not np.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be positive and finite")
        if not isinstance(self.concordance_max_samples, int) or self.concordance_max_samples < 2:
            raise ValueError("concordance_max_samples must be an integer of at least 2")


def _fraction(mask: np.ndarray) -> float:
    return float(np.mean(mask)) if mask.size else float("nan")


def _finite_stat(values: np.ndarray, statistic: str) -> float:
    finite = values[np.isfinite(values)]
    if finite.size == 0:
        return float("nan")
    if statistic == "median":
        return float(np.median(finite))
    if statistic == "std":
        center = np.median(finite)
        return float(1.4826 * np.median(np.abs(finite - center)))
    raise ValueError(statistic)


def _drift_fraction(values: np.ndarray) -> float:
    finite = values[np.isfinite(values)]
    if finite.size < 20:
        return float("nan")
    width = max(10, finite.size // 10)
    first = float(np.median(finite[:width]))
    last = float(np.median(finite[-width:]))
    scale = abs(float(np.median(finite)))
    return (last - first) / scale if scale > np.finfo(float).eps else float("nan")


def _extreme_fraction(values: np.ndarray) -> float:
    finite = values[np.isfinite(values)]
    if finite.size == 0:
        return float("nan")
    return float(max(np.mean(finite == np.min(finite)), np.mean(finite == np.max(finite))))


def _near_motion(mask: np.ndarray, sample: int, radius: int) -> bool:
    start = max(0, sample - radius)
    stop = min(mask.size, sample + radius + 1)
    return bool(np.any(mask[start:stop]))


def _event_rows(
    path_name: str,
    roi: int,
    trial: int,
    epoch: int,
    trial_start: int,
    events: list[dict[str, Any]],
    motion: np.ndarray,
    motion_radius: int,
    sample_rate_hz: float,
) -> list[dict[str, Any]]:
    rows = []
    for event in events:
        sample_in_trial = int(event["sample"])
        row = dict(event)
        row.pop("sample")
        row.pop("time_s")
        sample_in_path = trial_start + sample_in_trial
        row.update(
            {
                "path": path_name,
                "roi": roi + 1,
                "trial": trial + 1,
                "epoch": epoch,
                "sample_in_path": sample_in_path,
                "time_in_path_s": sample_in_path / sample_rate_hz,
                "sample_in_trial": sample_in_trial,
                "time_in_trial_s": sample_in_trial / sample_rate_hz,
                "near_motion": _near_motion(motion, sample_in_trial, motion_radius),
            }
        )
        rows.append(row)
    return rows


def analyze_voltage_summary(
    path: str | Path,
    config: QCConfig | None = None,
) -> dict[str, Any]:
    """Return session, ROI, trial, event, and concordance QC records."""

    options = config or QCConfig()
    result: dict[str, Any] = {
        "source": str(Path(path).expanduser().resolve()),
        "config": options,
        "paths": [],
        "roi_metrics": [],
        "trial_metrics": [],
        "spike_candidates": [],
        "step_candidates": [],
        "roi_concordance": [],
    }
    with VoltageSummary(path) as summary:
        result["source"] = str(summary.path)
        for path_name in summary.paths:
            rate = summary.sample_rate_hz(path_name)
            slices = summary.trial_slices(path_name)
            epochs = summary.trial_epochs(path_name)
            motion = summary.motion_censor(path_name)
            n_rois = summary.n_rois(path_name)
            motion_radius = int(np.ceil(options.motion_edge_s * rate))
            source_indices = summary.source_roi_indices(path_name)
            pixel_counts = summary.roi_pixel_counts(path_name)
            result["paths"].append(
                {
                    "path": path_name,
                    "sample_rate_hz": rate,
                    "n_rois": n_rois,
                    "n_trials": len(slices),
                    "n_samples": int(sum(item.stop - item.start for item in slices)),
                    "motion_censored_fraction": _fraction(motion),
                }
            )
            concordance_traces = []
            for roi in range(n_rois):
                raw = summary.trace(path_name, "raw_f", roi)
                f0 = summary.trace(path_name, "f0", roi)
                dff = summary.trace(path_name, "dff", roi)
                derived_finite = np.isfinite(f0) & np.isfinite(dff)
                result["roi_metrics"].append(
                    {
                        "path": path_name,
                        "roi": roi + 1,
                        "source_roi_index": int(source_indices[roi]),
                        "roi_pixel_count": int(pixel_counts[roi]),
                        "n_samples": int(dff.size),
                        "raw_finite_fraction": _fraction(np.isfinite(raw)),
                        "derived_finite_fraction": _fraction(derived_finite),
                        "derived_nan_without_motion_fraction": _fraction(~derived_finite & ~motion),
                        "motion_samples_with_finite_derived_fraction": _fraction(derived_finite & motion),
                        "raw_median": _finite_stat(raw, "median"),
                        "raw_drift_fraction": _drift_fraction(raw),
                        "f0_median": _finite_stat(f0, "median"),
                        "f0_drift_fraction": _drift_fraction(f0),
                        "dff_noise_sigma": robust_noise_sigma(dff),
                        "dff_robust_std": _finite_stat(dff, "std"),
                        "raw_repeated_extreme_fraction": _extreme_fraction(raw),
                    }
                )
                stride = max(1, int(np.ceil(dff.size / options.concordance_max_samples)))
                concordance_traces.append(dff[::stride])
                for trial, trial_slice in enumerate(slices):
                    trial_raw = raw[trial_slice]
                    trial_f0 = f0[trial_slice]
                    trial_dff = dff[trial_slice]
                    trial_motion = motion[trial_slice]
                    spikes = detect_spikes(
                        trial_dff,
                        rate,
                        threshold_sigma=options.spike_threshold_sigma,
                        min_distance_s=options.spike_min_distance_s,
                        baseline_window_s=options.spike_baseline_window_s,
                    )
                    steps = detect_steps(
                        trial_dff,
                        rate,
                        threshold_sigma=options.step_threshold_sigma,
                        window_s=options.step_window_s,
                        min_separation_s=options.step_min_separation_s,
                    )
                    result["spike_candidates"].extend(
                        _event_rows(
                            path_name,
                            roi,
                            trial,
                            int(epochs[trial]),
                            int(trial_slice.start),
                            spikes,
                            trial_motion,
                            motion_radius,
                            rate,
                        )
                    )
                    result["step_candidates"].extend(
                        _event_rows(
                            path_name,
                            roi,
                            trial,
                            int(epochs[trial]),
                            int(trial_slice.start),
                            steps,
                            trial_motion,
                            motion_radius,
                            rate,
                        )
                    )
                    duration_s = trial_dff.size / rate
                    result["trial_metrics"].append(
                        {
                            "path": path_name,
                            "roi": roi + 1,
                            "trial": trial + 1,
                            "epoch": int(epochs[trial]),
                            "n_samples": int(trial_dff.size),
                            "duration_s": duration_s,
                            "valid_fraction": _fraction(np.isfinite(trial_dff)),
                            "motion_censored_fraction": _fraction(trial_motion),
                            "raw_median": _finite_stat(trial_raw, "median"),
                            "raw_drift_fraction": _drift_fraction(trial_raw),
                            "f0_median": _finite_stat(trial_f0, "median"),
                            "f0_drift_fraction": _drift_fraction(trial_f0),
                            "dff_noise_sigma": robust_noise_sigma(trial_dff),
                            "dff_robust_std": _finite_stat(trial_dff, "std"),
                            "spike_candidate_count": len(spikes),
                            "spike_candidate_rate_hz": len(spikes) / duration_s if duration_s else float("nan"),
                            "step_candidate_count": len(steps),
                        }
                    )
            for left in range(n_rois):
                for right in range(left + 1, n_rois):
                    left_trace = concordance_traces[left]
                    right_trace = concordance_traces[right]
                    finite = np.isfinite(left_trace) & np.isfinite(right_trace)
                    correlation = float("nan")
                    if np.count_nonzero(finite) >= 2:
                        correlation = float(np.corrcoef(left_trace[finite], right_trace[finite])[0, 1])
                    result["roi_concordance"].append(
                        {
                            "path": path_name,
                            "roi_a": left + 1,
                            "roi_b": right + 1,
                            "n_samples": int(np.count_nonzero(finite)),
                            "pearson_r": correlation,
                        }
                    )
    return result


__all__ = ["QCConfig", "analyze_voltage_summary"]