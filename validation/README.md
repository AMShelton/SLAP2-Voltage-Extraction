# Voltage output validation

This directory contains tools for validating generated `source_extraction/experiment_summary.h5` files without loading complete recordings into memory.

The validator can:

- inspect HDF5 structure, dtypes, shapes, chunks, and compression;
- compare output organization with the established GIAnT contract;
- verify ROI, trial, epoch, and sample accounting;
- check internal `raw_f`, `f0`, and `dff` consistency;
- verify the required root `polarity` is `1` or `-1`;
- compare against existing benchmark traces and summaries;
- optionally compare F0 against `vip-slap2-analysis`;
- export compact native-rate snippets for external inspection.

## Usage

```bash
python validation/validate_voltage_output.py \
  --voltage /path/to/source_extraction/experiment_summary.h5 \
  --outdir /path/to/validation
```

Optional legacy benchmark inputs may use v7.3 MAT/HDF5 encoding. Those readers exist solely for compatibility with established validation datasets.

Run `--help` for all available comparison and export options.

## Comparison with a MATLAB run

`compare_with_matlab.py` runs the pipeline on a whole session with the parameters stored in a MATLAB-written `experiment_summary.h5` and compares every sample of `raw_f`, `f0` and `dff`, and the static fields, with that file. The Python summary is written to a folder you name, not next to the data.

```bash
python validation/compare_with_matlab.py \
  /path/to/trial_table.h5 \
  /path/to/source_extraction/experiment_summary.h5 \
  /path/to/scratch
```

Add the folder that holds the `.dat` files as a fourth argument when the session was moved after its trial table was built; the table stores the old path. The same folder can be given to `voltage` as the `data_dir` parameter.
