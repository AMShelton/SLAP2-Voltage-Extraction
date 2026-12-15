"""Run the pipeline on a whole session and compare every sample with a MATLAB summary.

    python validation/compare_with_matlab.py <trial_table.h5> <MATLAB experiment_summary.h5> <output folder>
        [<folder with the .dat files>]

The parameters are read from the MATLAB file, so the two runs are like for like. Give the fourth argument
when the session was moved after the trial table was built (it stores the old path). Nothing is written next to
the data: the Python summary goes to <output folder>/experiment_summary_python.h5, and an existing one is
not replaced. Prints the run time and, per path, whether the static fields are identical and the largest
difference in raw_f, f0 (relative) and dff (absolute), with the count of samples that are NaN in one file only.
"""

import pathlib
import sys
import time

import h5py
import numpy as np

from voltex import voltage
from voltex.parameters.set_params import set_params

CHUNK_SAMPLES = 2_000_000
PARAM_NAMES = {
    "traceWindow_lines": "trace_window_lines",
    "traceExpectedWindow_lines": "trace_expected_window_lines",
    "indicatorName": "indicator_name",
    "indicatorDirection": "indicator_direction",
    "f0Method": "f0_method",
    "f0Percentile": "f0_percentile",
    "f0Bin_s": "f0_bin_s",
    "f0Smooth_s": "f0_smooth_s",
    "precision": "precision",
    "h5ChunkSamples": "h5_chunk_samples",
    "h5Deflate": "h5_deflate",
    "motionCensorEnable": "motion_censor_enable",
    "motionPixelSize_um": "motion_pixel_size_um",
    "motionMedianWindow_s": "motion_median_window_s",
    "motionThresh": "motion_thresh",
    "motionScaleFloor_um": "motion_scale_floor_um",
    "motionAbsMax_um": "motion_abs_max_um",
    "motionPad_s": "motion_pad_s",
    "motionMergeGap_s": "motion_merge_gap_s",
    "motionDiscardInitial_s": "motion_discard_initial_s",
    "motionSamplesPerCycle": "motion_samples_per_cycle",
    "motionMaxFracCensored": "motion_max_frac_censored",
}
STATIC_FIELDS = (
    "sources/spatial/profiles",
    "sources/spatial/coords",
    "sources/spatial/source_roi_index",
    "sources/spatial/roi_pixel_count",
    "Z_depths",
    "sample_rate_hz",
    "frame_info/trial_num_frames",
    "frame_info/trial_epoch",
)


def _scalar(dataset):
    values = np.asarray(dataset[()]).ravel()
    if values.dtype == object:
        return values[0].decode() if isinstance(values[0], bytes) else str(values[0])
    return float(values[0])


def matlab_params(matlab_summary, output_dir, data_dir=""):
    """Parameters of the MATLAB run, in the Python names; MATLAB counts channels and planes from one."""
    with h5py.File(matlab_summary, "r") as f:
        stored = f["params"]
        params = {py: _scalar(stored[m]) for m, py in PARAM_NAMES.items() if m in stored}
        params["motion_censor_enable"] = bool(params.get("motion_censor_enable", 0))
        params["motion_samples_per_cycle"] = int(params.get("motion_samples_per_cycle", 1))
        params["ch_idx"] = int(_scalar(stored["chIdx"])) - 1 if "chIdx" in stored else 0
        params["z_idx"] = int(_scalar(stored["zIdx"])) - 1 if "zIdx" in stored else 0
    params.update(output_dir=str(output_dir), output_filename="experiment_summary_python.h5", overwrite=False)
    params["data_dir"] = str(data_dir)
    # MATLAB counts every visit of a superpixel as 1, and the online rule is the one it has.
    params["trace_line_gain"] = "none"
    params["motion_censor_source"] = "online"
    return set_params("Voltage", params)


def compare_path(python_group, matlab_group):
    """Print the comparison of one path; returns True when nothing differs beyond rounding."""
    static = all(np.array_equal(python_group[k][()], matlab_group[k][()]) for k in STATIC_FIELDS)
    shape = python_group["sources/temporal/raw_f"].shape
    same_shape = shape == matlab_group["sources/temporal/raw_f"].shape
    n = min(shape[0], matlab_group["sources/temporal/raw_f"].shape[0])
    print(f"  {shape[2]} ROIs, {shape[0]} samples; same shape as MATLAB: {same_shape}; "
          f"masks, indices, depth, rate and trial lengths identical: {static}")
    agree = static and same_shape
    for name in ("raw_f", "f0", "dff"):
        worst, largest, nan_mismatch = 0.0, 0.0, 0
        for start in range(0, n, CHUNK_SAMPLES):
            stop = min(start + CHUNK_SAMPLES, n)
            x = np.asarray(python_group[f"sources/temporal/{name}"][start:stop, 0, :], np.float64)
            y = np.asarray(matlab_group[f"sources/temporal/{name}"][start:stop, 0, :], np.float64)
            nan_mismatch += int((np.isnan(x) != np.isnan(y)).sum())
            both = ~(np.isnan(x) | np.isnan(y))
            if both.any():
                difference = np.abs(x[both] - y[both])
                if name != "dff":
                    difference = difference / np.maximum(np.abs(y[both]), 1e-6)
                worst = max(worst, float(difference.max()))
                largest = max(largest, float(np.abs(y[both]).max()))
        kind = "absolute" if name == "dff" else "relative"
        print(f"  {name}: worst {kind} difference {worst:.2e} (largest |MATLAB value| {largest:.3g}); "
              f"samples NaN in one file only: {nan_mismatch}")
        agree = agree and nan_mismatch == 0 and worst < 1e-4
    return agree


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) not in (3, 4):
        sys.exit(__doc__)
    trial_table, matlab_summary, output_dir = (pathlib.Path(a) for a in args[:3])
    params = matlab_params(matlab_summary, output_dir, args[3] if len(args) == 4 else "")
    shown = ("trace_window_lines", "trace_expected_window_lines", "f0_method", "f0_bin_s", "f0_smooth_s",
             "indicator_name", "indicator_direction", "motion_censor_enable", "ch_idx", "z_idx")
    print("parameters from the MATLAB file:", {k: params[k] for k in shown})

    start = time.perf_counter()
    summary = voltage(trial_table, params)
    print(f"\nPython run: {(time.perf_counter() - start) / 60:.1f} min; timing per path (s):")
    for index, timing in enumerate(summary["timing"]["path"]):
        print(f"  Path{index + 1}:", {k: round(float(v), 1) for k, v in timing.items()})

    agree = True
    with h5py.File(summary["output_path"], "r") as python_file, h5py.File(matlab_summary, "r") as matlab_file:
        for path in sorted(k for k in python_file if k.startswith("Path")):
            print(f"{path}:")
            if path not in matlab_file:
                print("  not in the MATLAB file")
                agree = False
                continue
            agree = compare_path(python_file[path], matlab_file[path]) and agree
    print("\nRESULT:", "the Python summary matches MATLAB" if agree else "DIFFERENCES FOUND (see above)")
    return 0 if agree else 1


if __name__ == "__main__":
    sys.exit(main())
