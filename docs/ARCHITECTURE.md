# Architecture

## Package layout

Production code uses a conventional `src` layout under `src/slap2_voltage_extraction/`.

- `voltage.py`: main extraction engine
- `process_voltage.py`: trial-table and extraction orchestration
- `build_trial_table_slap2.py`: trial-table construction
- `preview_motion_censor.py`: motion-censor diagnostics
- `source_extraction/`: motion, baseline, and dF/F algorithms
- `trace/`: trace and pixel extraction kernels; `TraceStream` computes all ROIs of a recording in one pass over its files, `Trace`/`TracePixel` one ROI at a time (the reference the stream is tested against)
- `io/`: HDF5 and TIFF utilities
- `parameters/`: defaults, loading, and validation
- `presets/`: indicator presets
- `motion/`: online-motion reader compatibility
- `exceptions.py`: stable domain exception type

The package root exposes only the primary workflow entry points and format version. Supporting APIs remain available from their focused subpackages.

## Internal conventions

Internal code uses:

- snake_case names;
- zero-based indices;
- half-open ranges;
- one-dimensional time-series vectors;
- C-order arrays by default;
- `Path` for filesystem paths;
- injected reader factories for unit testing.

## Compatibility boundaries

Some file formats predate this package and deliberately retain conventions that differ from Python internals:

- `trial_table.h5` stores `first_line` and `last_line` as one-based inclusive values.
- HDF5 field names, dtypes, dimensions, axis orientations, and `row_major=0` are stable contracts.
- Arrays in these files are stored column-major, so h5py sees their axes reversed: a trial table of 2 paths and 97 trials is `(97, 2)` on disk, and `raw_f` with dimensions `(n_rois, 1, n_samples)` is `(n_samples, 1, n_rois)`. `load_struct_from_h5`, `save_struct_to_h5` and the datasets `voltage()` writes directly all follow this; in memory, arrays have the contract's dimensions.
- The SLAP2 reader (`slap2_utils`) numbers fast-z planes from one in `lineFastZIdxs` (0 for lines without a single plane) and lists a placeholder before the planes in `fastZs` for old-format metadata. `z_idx` is the zero-based position of the plane in `zPixelReplacementMaps`.
- DMD pixels are numbered row-major in the parse plan (`row * dmdPixelsPerRow + column`, from zero). This is the column-major numbering of a `[dmdPixelsPerRow, dmdPixelsPerColumn]` map, which is how logical pixel maps are numbered.
- Serialized ROI identifiers remain one-based where required by existing consumers.
- Stable domain error identifiers are exposed through `Slap2VoltageError.code`.

Conversions occur only at explicit reader and serialization boundaries. These contracts must not be changed as part of internal refactoring.

## External reader

The full SLAP2 binary reader is external. Normal operation imports a compatible `slap2` reader when no reader factory is supplied. The package's `trace` subpackage provides the pinned voltage trace kernel, not the complete acquisition reader.

## Testing boundaries

`tests/` contains deterministic unit and contract tests. `tests/test_real_reader.py` checks the reader conventions above against the real reader and the example recording that ships with `slap2_utils`. Thread safety, memory use, performance, and full-session behavior should be covered by a separate integration suite.
