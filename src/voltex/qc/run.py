"""Generate portable CSV metrics and figures from voltage extraction output."""

from __future__ import annotations

import csv
from dataclasses import asdict
from pathlib import Path
import shutil
from typing import Any

from .analysis import QCConfig, analyze_voltage_summary
from .io import VoltageSummary, find_voltage_summary
from .plots import plot_candidate_summary, plot_concordance, plot_global_summary, plot_trial_summary


TABLES = (
    "paths",
    "roi_metrics",
    "trial_metrics",
    "spike_candidates",
    "step_candidates",
    "roi_concordance",
)

TABLE_FIELDS = {
    "paths": ["path", "sample_rate_hz", "n_rois", "n_trials", "n_samples", "motion_censored_fraction"],
    "roi_metrics": ["path", "roi", "source_roi_index", "roi_pixel_count", "n_samples", "raw_finite_fraction", "derived_finite_fraction", "derived_nan_without_motion_fraction", "motion_samples_with_finite_derived_fraction", "raw_median", "raw_drift_fraction", "f0_median", "f0_drift_fraction", "dff_noise_sigma", "dff_robust_std", "raw_repeated_extreme_fraction"],
    "trial_metrics": ["path", "roi", "trial", "epoch", "n_samples", "duration_s", "valid_fraction", "motion_censored_fraction", "raw_median", "raw_drift_fraction", "f0_median", "f0_drift_fraction", "dff_noise_sigma", "dff_robust_std", "spike_candidate_count", "spike_candidate_rate_hz", "step_candidate_count"],
    "spike_candidates": ["path", "roi", "trial", "epoch", "sample_in_path", "time_in_path_s", "sample_in_trial", "time_in_trial_s", "amplitude", "prominence", "snr", "width_ms", "near_motion"],
    "step_candidates": ["path", "roi", "trial", "epoch", "sample_in_path", "time_in_path_s", "sample_in_trial", "time_in_trial_s", "change", "magnitude", "snr", "direction", "window_ms", "near_motion"],
    "roi_concordance": ["path", "roi_a", "roi_b", "n_samples", "pearson_r"],
}


def _write_csv(path: Path, rows: list[dict[str, Any]], fields: list[str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = fields or list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", newline="", encoding="utf-8") as stream:
        if not fields:
            return
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def generate_qc(
    input_path: str | Path,
    output_dir: str | Path | None = None,
    *,
    config: QCConfig | None = None,
    max_trials: int | None = None,
) -> dict[str, Any]:
    """Generate metrics and plots for one output folder or VoltageSummary file."""

    source = find_voltage_summary(input_path)
    destination = Path(output_dir).expanduser().resolve() if output_dir else source.parent / "qc"
    destination.mkdir(parents=True, exist_ok=True)
    for managed_directory in ("metrics", "trials", "events"):
        shutil.rmtree(destination / managed_directory, ignore_errors=True)
    for managed_file in ("global_summary.png", "roi_concordance.png"):
        (destination / managed_file).unlink(missing_ok=True)
    options = config or QCConfig()
    analysis = analyze_voltage_summary(source, options)
    artifacts: list[str] = []
    metrics_dir = destination / "metrics"
    for table in TABLES:
        path = metrics_dir / f"{table}.csv"
        _write_csv(path, analysis[table], TABLE_FIELDS[table])
        artifacts.append(str(path))
    config_rows = [{"parameter": key, "value": value} for key, value in asdict(options).items()]
    config_path = metrics_dir / "qc_parameters.csv"
    _write_csv(config_path, config_rows)
    artifacts.append(str(config_path))

    with VoltageSummary(source) as summary:
        global_path = plot_global_summary(summary, analysis, destination / "global_summary.png")
        artifacts.append(str(global_path))
        for path_name in summary.paths:
            trial_count = len(summary.trial_slices(path_name))
            if max_trials is not None:
                trial_count = min(trial_count, max(0, int(max_trials)))
            for trial in range(trial_count):
                trial_path = plot_trial_summary(
                    summary,
                    analysis,
                    path_name,
                    trial,
                    destination / "trials" / f"{path_name}_trial_{trial + 1:03d}_summary.png",
                )
                artifacts.append(str(trial_path))
        spike_plot = plot_candidate_summary(
            summary,
            analysis["spike_candidates"],
            destination / "events" / "spike_candidates.png",
            title="Strongest positive-going excursion candidates",
            window_s=0.01,
        )
        step_plot = plot_candidate_summary(
            summary,
            analysis["step_candidates"],
            destination / "events" / "step_candidates.png",
            title="Strongest sustained step candidates",
            window_s=0.25,
        )
        concordance_plot = plot_concordance(analysis, destination / "roi_concordance.png")
        artifacts.extend(str(item) for item in (spike_plot, step_plot, concordance_plot) if item is not None)
    return {
        "source": str(source),
        "output_dir": str(destination),
        "artifacts": artifacts,
        "analysis": analysis,
    }


__all__ = ["generate_qc"]