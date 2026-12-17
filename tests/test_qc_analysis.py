from __future__ import annotations

from pathlib import Path

import h5py
import numpy as np
import pytest

from slap2_voltage_extraction.qc import QCConfig, VoltageSummary, analyze_voltage_summary
from slap2_voltage_extraction.qc.io import find_voltage_summary


def write_summary(path: Path, *, time_major: bool = False) -> Path:
    rate = 1_000.0
    samples = 4_000
    rng = np.random.default_rng(23)
    raw = np.stack(
        [rng.normal(100.0, 0.1, samples), rng.normal(80.0, 0.1, samples)]
    )
    f0 = np.stack([np.full(samples, 100.0), np.full(samples, 80.0)])
    dff = (raw - f0) / f0
    dff[0, 500] += 0.08
    dff[1, 2_500:] += 0.05
    motion = np.zeros(samples, dtype=np.uint8)
    motion[1_000:1_020] = 1
    f0[:, 1_000:1_020] = np.nan
    dff[:, 1_000:1_020] = np.nan
    temporal = lambda values: values.T[:, None, :] if time_major else values[:, None, :]
    profiles = np.zeros((2, 1, 4, 5), dtype=np.float32)
    profiles[0, 0, 1, 1] = 1
    profiles[1, 0, 2, 3] = 1
    with h5py.File(path, "w") as handle:
        handle.create_dataset("format_version", data="0.2.5")
        handle.create_dataset("params/indicatorName", data="ASAP7")
        handle.create_dataset("Path1/sample_rate_hz", data=rate)
        handle.create_dataset("Path1/frame_info/trial_num_frames", data=[[2_000], [2_000]])
        handle.create_dataset("Path1/frame_info/trial_epoch", data=[[1], [1]])
        handle.create_dataset("Path1/frame_info/motion_censor", data=motion[:, None])
        handle.create_dataset("Path1/sources/spatial/source_roi_index", data=[[2], [5]])
        handle.create_dataset("Path1/sources/spatial/roi_pixel_count", data=[[1], [1]])
        handle.create_dataset("Path1/sources/spatial/profiles", data=profiles)
        handle.create_dataset("Path1/sources/temporal/raw_f", data=temporal(raw))
        handle.create_dataset("Path1/sources/temporal/f0", data=temporal(f0))
        handle.create_dataset("Path1/sources/temporal/dff", data=temporal(dff))
    return path


def test_finds_default_summary_beside_trial_table(tmp_path: Path) -> None:
    (tmp_path / "trial_table.h5").touch()
    extraction_dir = tmp_path / "source_extraction"
    extraction_dir.mkdir()
    expected = write_summary(extraction_dir / "experiment_summary.h5")

    assert find_voltage_summary(tmp_path) == expected


def test_voltage_summary_normalizes_both_temporal_layouts(tmp_path: Path) -> None:
    for time_major in (False, True):
        path = write_summary(tmp_path / f"summary_{time_major}.h5", time_major=time_major)
        with VoltageSummary(path) as summary:
            assert summary.paths == ["Path1"]
            assert summary.n_rois("Path1") == 2
            assert summary.trace("Path1", "dff", 0).shape == (4_000,)
            assert summary.profiles("Path1").shape == (2, 4, 5)


def test_analyze_voltage_summary_builds_scientific_qc_tables(tmp_path: Path) -> None:
    path = write_summary(tmp_path / "VoltageSummary.h5")

    result = analyze_voltage_summary(path)

    assert result["summary"] == [
        {
            "source": str(path.resolve()),
            "voltage_summary": "VoltageSummary.h5",
            "format_version": "0.2.5",
        }
    ]
    path_metrics = result["paths"][0]
    assert path_metrics["n_rois"] == 2
    assert path_metrics["duration_s"] == 4.0
    assert path_metrics["motion_censor_present"] is True
    assert path_metrics["fraction_nan_dff"] == pytest.approx(0.005)
    with h5py.File(path, "r") as handle:
        dff = np.asarray(handle["Path1/sources/temporal/dff"][()])
    assert np.isclose(path_metrics["dff_median"], np.nanmedian(dff))
    assert np.isclose(
        path_metrics["dff_std_median_across_rois"],
        np.nanmedian(np.nanstd(dff[:, 0, :], axis=1)),
    )
    assert np.isclose(path_metrics["f0_median"], 90.0)
    assert len(result["roi_metrics"]) == 2
    assert len(result["trial_metrics"]) == 4
    assert len(result["roi_concordance"]) == 1
    assert len(result["window_metrics"]) == 1
    assert result["selected_windows"][0]["category"] == "typical"
    assert result["selected_windows"][0]["duration_s"] == 4.0
    assert any(row["roi"] == 1 and row["trial"] == 1 for row in result["spike_candidates"])
    assert any(row["roi"] == 2 and row["trial"] == 2 for row in result["step_candidates"])
    assert all(row["near_motion"] is False for row in result["spike_candidates"])
    assert result["roi_metrics"][0]["derived_nan_without_motion_fraction"] == 0.0
    assert result["roi_metrics"][0]["motion_samples_with_finite_derived_fraction"] == 0.0
    assert np.isfinite(result["roi_metrics"][0]["raw_drift_fraction"])

    second_trial_step = next(
        row for row in result["step_candidates"]
        if row["roi"] == 2 and row["trial"] == 2
    )
    assert second_trial_step["sample_in_path"] == 2_500
    assert second_trial_step["sample_in_trial"] == 500
    assert second_trial_step["time_in_path_s"] == 2.5
    assert second_trial_step["time_in_trial_s"] == 0.5
    assert "sample" not in second_trial_step
    assert "time_s" not in second_trial_step


def test_voltage_summary_rejects_mismatched_motion_length(tmp_path: Path) -> None:
    path = write_summary(tmp_path / "VoltageSummary.h5")
    with h5py.File(path, "a") as handle:
        del handle["Path1/frame_info/motion_censor"]
        handle.create_dataset(
            "Path1/frame_info/motion_censor",
            data=np.zeros((3_999, 1), dtype=np.uint8),
        )

    with VoltageSummary(path) as summary:
        with pytest.raises(ValueError, match="motion_censor.*4000.*3999"):
            summary.motion_censor("Path1")


def test_voltage_summary_rejects_ambiguous_temporal_layout(tmp_path: Path) -> None:
    path = tmp_path / "VoltageSummary.h5"
    with h5py.File(path, "w") as handle:
        handle.create_dataset("Path1/sample_rate_hz", data=1_000.0)
        handle.create_dataset("Path1/frame_info/trial_num_frames", data=[[2]])
        handle.create_dataset("Path1/sources/spatial/source_roi_index", data=[[1], [2]])
        handle.create_dataset("Path1/sources/temporal/dff", data=np.zeros((2, 1, 2)))

    with VoltageSummary(path) as summary:
        with pytest.raises(ValueError, match="Ambiguous temporal axes"):
            summary.trace("Path1", "dff", 0)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("spike_threshold_sigma", 0.0),
        ("spike_min_distance_s", -0.001),
        ("step_window_s", float("nan")),
        ("motion_edge_s", -1.0),
        ("window_duration_s", 0.0),
        ("window_stride_s", -1.0),
        ("concordance_max_samples", 1),
        ("windows_per_category", 0),
    ],
)
def test_qc_config_rejects_invalid_values(name: str, value: float) -> None:
    with pytest.raises(ValueError, match=name):
        QCConfig(**{name: value})