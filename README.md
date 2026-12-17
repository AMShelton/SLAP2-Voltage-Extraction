# VOLTex

VOLTex (formerly SLAP2 Voltage Extraction) is a Python package for extracting integration-ROI voltage signals from SLAP2 recordings. It reads a GIAnT-compatible `trial_table.h5`, extracts native-rate fluorescence, computes baseline fluorescence (`f0`) and polarity-corrected voltage `dff`, and writes a GIAnT-style `source_extraction/experiment_summary.h5`.

The old import name, `slap2_voltage_extraction`, still works and gives a deprecation warning.

Image motion correction is outside this package's scope. Optional motion censoring uses recorded online offsets to mark samples acquired while correction was off target and sets their `f0` and `dff` values to NaN.

## Installation

Python 3.13 and 3.14 are supported.

With uv:

```bash
uv sync --group dev
```

With pip:

```bash
python -m pip install .
```

Motion censoring from the raster ROIs needs them registered. VOLTex does that itself: GIAnT's `MultiRoiRegistration` is part of the package (`voltex/_giant`, copied from GIAnT-Python), which is why PyTorch is installed with it. A registration made by the GIAnT pipeline elsewhere is read just the same.

The low-level SLAP2 binary reader is provided by the `slap2-utils` dependency. Public functions also accept injected reader factories for testing and specialized deployments.

## Python API

```python
from voltex import process_voltage, voltage

summary = voltage("/path/to/trial_table.h5", params)

summary, trial_table, params = process_voltage(
    "/path/to/slap2/session",
    "/path/to/output",
)
```

With motion censoring on (`asap7_params()`, `asap8_params()`), `process_voltage` registers the raster ROIs first when the session has no registration. To do that step alone, or to use a registration made by the GIAnT pipeline:

```python
from voltex.registration import register_raster_rois

registration = register_raster_rois("/path/to/output")          # writes output/raster_registration/
summary = voltage("/path/to/output", params)                     # finds it
# a GIAnT registration made elsewhere, for example by its Code Ocean capsule:
summary = voltage("/path/to/output", {**params, "motion_raster_registration": "/path/to/giant/results"})
```

The headless workflow processes all discovered acquisition files by default.
Pass `use_all_files=False` only when integrating a separate interactive epoch-selection frontend.

The same workflow is available from the command line:

```bash
slap2-voltage /path/to/slap2/session \
    --save-directory /path/to/output \
    --indicator-name custom-indicator \
    --polarity -1
```

Use `--polarity 1` or `--polarity -1` for an unknown indicator. The command
rejects a value that disagrees with a recognized `ASAP7` or `ASAP8` prefix.

When `indicator_name` is empty, `process_voltage` optionally infers an ASAP7 or
ASAP8 indicator from `intended_measurement` fields in `acquisition.json` at the
session directory or its parent. Inference follows `ch_idx`, the raw file's
saved-channel ordering, and the per-path acquisition channels. Explicit
parameters take precedence. An AIND metadata file is not required when
`indicator_name` or `polarity` is provided explicitly.

`intended_measurement` may be a string or a list. Polarity is inferred from a
case-insensitive prefix dictionary: indicators beginning with `ASAP7` map to
`-1`, while indicators beginning with `ASAP8` map to `1`. Unknown indicators
require an explicit `polarity` parameter of `1` or `-1`. An explicit polarity
that disagrees with a known indicator raises an error. The resolved integer is
written to `/polarity` and `/params/polarity` in `experiment_summary.h5`. The
current output has one polarity per run; it does not support assigning different
indicators or polarities to individual ROIs on the same channel.
`indicator_direction` and `sign_convention` are not accepted or written;
`polarity` is the only sign contract.

The package root exposes:

- `voltage`
- `process_voltage`
- `build_trial_table_slap2`
- `preview_motion_censor`
- `FORMAT_VERSION`

Supporting functionality is organized under `voltex.io`, `motion`, `parameters`, `presets`, `source_extraction`, and `trace`.

## Data conventions

Python internals use snake_case, zero-based indices, half-open ranges, one-dimensional time-series vectors, and C-order arrays.

Existing interchange formats retain their established compatibility contracts:

- `trial_table.h5` stores `first_line` and `last_line` as one-based inclusive values.
- HDF5 field names, dtypes, dimensions, axis orientations, and `row_major=0` remain unchanged.
- Serialized ROI identifiers remain one-based where required by existing consumers.
- Domain exceptions expose stable identifiers through `Slap2VoltageError.code`.

For example, convert a stored line range to a Python slice with:

```python
line_slice = slice(first_line - 1, last_line)
```

Several implementation details intentionally preserve the pipeline's MATLAB lineage where changing them would alter established results or interchange behavior: temporal bins, smoothing widths, and trial boundaries use half-up or half-away-from-zero rounding instead of Python's ties-to-even `round`; centered moving windows are forced to odd, data-bounded lengths; legacy motion readers, raw sample offsets, trial bounds, and serialized ROI identifiers retain one-based conventions at their boundaries; trace matrices are flattened in column-major acquisition order; transposed ROI masks and ScanImage TIFF axes are normalized to their established orientation; the raw-data `int16` minimum sentinel maps to zero; finite numeric motion flags retain zero/nonzero logical coercion; and HDF5 files retain `row_major=0`. Inline comments mark each of these lineage-dependent behaviors so they are not mistaken for accidental Python irregularities.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for package structure and compatibility boundaries.

## Testing

Run the complete unit and contract suite with:

```bash
uv run pytest
```

Tests use deterministic synthetic readers and files. Real-reader thread safety, performance, memory use, and representative full-session behavior belong in integration testing.

## Validation

The utilities under `validation/` inspect output structure, axis conventions, numerical consistency, and parity with established benchmark files without loading complete recordings into memory.

Reusable scientific QC metrics and plots live under `voltex.qc`. Run them on a completed output folder with:

```bash
slap2-voltage-qc /path/to/source_extraction/experiment_summary.h5 --output /path/to/qc
```

See [docs/QC.md](docs/QC.md) for metric definitions, artifacts, and interpretation guidance.
