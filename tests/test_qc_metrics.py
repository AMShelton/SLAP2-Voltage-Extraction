from __future__ import annotations

import numpy as np
import pytest

from slap2_voltage_extraction.qc import detect_spikes, detect_steps, robust_noise_sigma


def test_robust_noise_sigma_ignores_nonfinite_boundaries() -> None:
    rng = np.random.default_rng(42)
    trace = rng.normal(0.0, 0.002, 100_000)
    trace[40_000:41_000] = np.nan

    estimate = robust_noise_sigma(trace)

    assert estimate == pytest.approx(0.002, rel=0.03)


def test_detect_spikes_finds_positive_narrow_excursions() -> None:
    rng = np.random.default_rng(7)
    trace = rng.normal(0.0, 0.001, 20_000)
    waveform = np.asarray([0.01, 0.04, 0.09, 0.04, 0.01])
    expected = [3_000, 11_000, 17_000]
    for sample in expected:
        trace[sample - 2 : sample + 3] += waveform

    candidates = detect_spikes(trace, 10_000.0)

    observed = [int(candidate["sample"]) for candidate in candidates]
    for sample in expected:
        assert any(abs(value - sample) <= 1 for value in observed)
    assert all(float(candidate["snr"]) >= 6.0 for candidate in candidates)


def test_detect_steps_finds_sustained_changes_but_not_spikes() -> None:
    rng = np.random.default_rng(19)
    trace = rng.normal(0.0, 0.001, 30_000)
    trace[15_000:] += 0.04
    trace[5_000] += 0.1

    candidates = detect_steps(trace, 10_000.0)

    assert len(candidates) == 1
    assert abs(int(candidates[0]["sample"]) - 15_000) <= 2
    assert candidates[0]["direction"] == "up"


def test_detectors_do_not_bridge_nan_regions() -> None:
    trace = np.zeros(5_000)
    trace[2_500:] = 0.1
    trace[2_495:2_505] = np.nan

    assert detect_spikes(trace, 1_000.0) == []
    assert detect_steps(trace, 1_000.0) == []


def test_detectors_handle_all_nan_and_short_traces() -> None:
    assert np.isnan(robust_noise_sigma(np.full(20, np.nan)))
    assert detect_spikes(np.full(20, np.nan), 1_000.0) == []
    assert detect_steps(np.full(20, np.nan), 1_000.0) == []
    assert detect_spikes([0.1], 1_000.0) == []
    assert detect_steps([0.1], 1_000.0) == []


@pytest.mark.parametrize(
    ("detector", "kwargs", "parameter"),
    [
        (detect_spikes, {"threshold_sigma": 0.0}, "threshold_sigma"),
        (detect_spikes, {"min_distance_s": -0.001}, "min_distance_s"),
        (detect_spikes, {"baseline_window_s": float("nan")}, "baseline_window_s"),
        (detect_steps, {"threshold_sigma": -1.0}, "threshold_sigma"),
        (detect_steps, {"window_s": 0.0}, "window_s"),
        (detect_steps, {"min_separation_s": float("inf")}, "min_separation_s"),
    ],
)
def test_detectors_reject_invalid_settings(detector, kwargs, parameter: str) -> None:
    with pytest.raises(ValueError, match=parameter):
        detector(np.zeros(100), 1_000.0, **kwargs)