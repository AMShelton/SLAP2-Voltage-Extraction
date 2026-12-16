# Voltage QC

`slap2_voltage_extraction.qc` provides reusable scientific metrics and plots for a completed `experiment_summary.h5`. It does not create capsule-specific `qc_json`, assign pass/fail status, or modify extracted traces.

## Usage

```bash
slap2-voltage-qc /path/to/output/folder --output /path/to/qc
python -m slap2_voltage_extraction.qc /path/to/source_extraction/experiment_summary.h5
```

Python callers can use `generate_qc`, `analyze_voltage_summary`, `detect_spikes`, `detect_steps`, and `robust_noise_sigma` directly. `QCConfig` exposes candidate thresholds and time windows.

The input reader accepts both the repository's ROI-major temporal arrays and GIAnT-style time-major arrays. It reads HDF5 lazily by ROI and never changes the source file.

## Artifacts

- `global_summary.png`: ROI masks, full-session polarity-corrected traces with motion spans, and candidate counts.
- `trials/PathN_trial_NNN_summary.png`: normalized raw fluorescence relative to F0, polarity-corrected `dff`, candidate markers, and motion censoring.
- `events/spike_candidates.png`: strongest positive-going excursion waveforms.
- `events/step_candidates.png`: strongest sustained level-change waveforms.
- `roi_concordance.png`: exploratory all-ROI correlation matrices when a path has multiple ROIs.
- `metrics/paths.csv`: path dimensions, rates, and motion burden.
- `metrics/roi_metrics.csv`: validity, brightness, drift, noise, variability, and repeated-extreme metrics.
- `metrics/trial_metrics.csv`: the same signal metrics plus candidate counts per trial and ROI.
- `metrics/spike_candidates.csv`: path- and trial-relative sample/time coordinates, amplitude, prominence, SNR, width, trial identity, and motion proximity.
- `metrics/step_candidates.csv`: path- and trial-relative sample/time coordinates, magnitude, direction, SNR, trial identity, and motion proximity.
- `metrics/roi_concordance.csv`: pairwise Pearson correlation for exploratory ROI comparison.
- `metrics/qc_parameters.csv`: the exact settings used to generate the artifacts.

## Definitions

`dff` is already polarity-corrected by extraction, so positive excursions correspond to positive membrane-voltage deflections for both brightening and quenched indicators.

Spike candidates are positive peaks in a trace after subtracting a local median baseline. By default, the baseline window is 20 ms and both peak height and prominence must exceed six robust residual standard deviations. These are review candidates, not classified action potentials.

Step candidates compare adjacent 50 ms windows. Their scale is estimated from the complete distribution of window contrasts, and the default threshold is eight robust standard deviations. The median level change must independently exceed the same threshold.

`dff_noise_sigma` estimates high-frequency point noise from the MAD of adjacent finite differences. `dff_robust_std` describes total robust trace variation. `raw_drift_fraction` and `f0_drift_fraction` compare the first and last 10% of finite values, normalized by the overall median.

`near_motion` means a candidate falls within the configured motion-edge window, 25 ms by default. Derived NaNs are reported both inside and outside the stored motion mask so censoring integrity can be checked directly.

Event tables use `sample_in_path` and `time_in_path_s` for coordinates in the concatenated imaging path. `sample_in_trial` and `time_in_trial_s` restart at zero for each trial.

QC validates temporal array dimensions against ROI metadata and summed trial lengths before analysis. Trial epochs and motion masks must align with the trial table; malformed or ambiguous layouts fail instead of being inferred.

## Interpretation

The tables are descriptive. No detected spikes can mean a quiet neuron, an insensitive recording, or a poor trace. Candidate events require waveform review. Sudden steps can reflect motion-correction failure or membrane instability, while slower fluorescence drift can also reflect bleaching or illumination changes.

Same-neuron agreement requires an external annotation mapping ROIs to cells. The unannotated all-ROI correlation table is exploratory and must not be used to infer cell identity.