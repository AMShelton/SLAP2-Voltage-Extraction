from __future__ import annotations

import csv
from pathlib import Path

import h5py
import numpy as np

from slap2_voltage_extraction.qc import QCConfig, generate_qc


def write_summary(path: Path) -> None:
    samples = 2_000
    rng = np.random.default_rng(31)
    raw = rng.normal(100.0, 0.1, samples)
    f0 = np.full(samples, 100.0)
    dff = (raw - f0) / f0
    dff[800] += 0.08
    with h5py.File(path, "w") as handle:
        handle.create_dataset("Path1/sample_rate_hz", data=1_000.0)
        handle.create_dataset("Path1/frame_info/trial_num_frames", data=[[1_000], [1_000]])
        handle.create_dataset("Path1/frame_info/trial_epoch", data=[[1], [1]])
        handle.create_dataset("Path1/frame_info/motion_censor", data=np.zeros((samples, 1), dtype=np.uint8))
        handle.create_dataset("Path1/sources/spatial/source_roi_index", data=[[1]])
        handle.create_dataset("Path1/sources/spatial/roi_pixel_count", data=[[1]])
        profiles = np.zeros((1, 1, 5, 6), dtype=np.float32)
        profiles[0, 0, 2, 3] = 1
        handle.create_dataset("Path1/sources/spatial/profiles", data=profiles)
        handle.create_dataset("Path1/sources/temporal/raw_f", data=raw[None, None, :])
        handle.create_dataset("Path1/sources/temporal/f0", data=f0[None, None, :])
        handle.create_dataset("Path1/sources/temporal/dff", data=dff[None, None, :])


def test_generate_qc_writes_portable_metrics_and_plot_hierarchy(tmp_path: Path) -> None:
    source = tmp_path / "VoltageSummary.h5"
    output = tmp_path / "qc"
    write_summary(source)

    result = generate_qc(tmp_path, output)

    assert Path(result["source"]) == source
    assert (output / "global_summary.png").stat().st_size > 1_000
    assert (output / "trials" / "Path1_trial_001_summary.png").stat().st_size > 1_000
    assert (output / "trials" / "Path1_trial_002_summary.png").stat().st_size > 1_000
    assert (output / "events" / "spike_candidates.png").stat().st_size > 1_000
    assert (output / "metrics" / "qc_parameters.csv").is_file()
    assert (output / "metrics" / "step_candidates.csv").read_text(encoding="utf-8").startswith(
        "path,roi,trial,epoch,sample_in_path,time_in_path_s,sample_in_trial,time_in_trial_s"
    )
    with (output / "metrics" / "roi_metrics.csv").open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 1
    assert rows[0]["path"] == "Path1"

    generate_qc(
        tmp_path,
        output,
        config=QCConfig(spike_threshold_sigma=1_000.0, step_threshold_sigma=1_000.0),
    )

    assert not (output / "events" / "spike_candidates.png").exists()