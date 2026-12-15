# Architecture

## Package layout

Production code uses a conventional `src` layout under `src/voltex/`.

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

## Motion censoring: which signal, by indicator

`motion_censor_source` selects what censors. Two of the rules read a GIAnT registration of the raster ROIs; one reads the line headers.

| Value | Signal | Rule |
| --- | --- | --- |
| `tracking_error` | `motionDSr`/`motionDSc` of the registration: where each raster frame sits relative to its template, in pixels | a frame farther than `motion_tracking_thresh_px` (3.0) from the trial's median position is censored |
| `rec_neg_err` | `recNegErr` of the registration: how much dimmer than its template a frame is | `raster_censor.discard_frames`, a port of GIAnT's rule, with `motion_rec_neg_err_thresh` (2.0, GIAnT's default; a normalized value, not pixels) |
| `online` | x/y offsets in the line headers | `compute_motion_censor`, with `motion_thresh` (2.5, normalized) |
| `auto` (default) | `tracking_error` when the indicator dims with depolarization (ASAP7), `rec_neg_err` when it brightens (ASAP8) | |

The raster frames are stored in the coordinates of the DMD pattern, and the online correction moves that pattern. A registered frame's position is therefore the motion the online correction did not follow: the tracking error. Motion that was followed online does not appear in it and is not censored. For an indicator that dims with depolarization a dimmer frame can be signal, so that indicator is censored on position only.

The tracking error is measured from the trial's median position, because a registration template has no absolute origin. A constant offset between the pattern and the sample over a whole trial is not visible to it. The rule is per frame, with no padding; `motion_discard_initial_s` applies.

Registration: `voltex.registration.register_raster_rois` (GIAnT-Python's `MultiRoiRegistration`, see below), `giant register`, the GIAnT Code Ocean capsule or MATLAB `MultiRoiRegistration` all write the same files: one `*_ALIGNMENTDATA.h5` per trial and path, listed in `trial_table.h5` (`motion_correction/fn_adata`). `motion_raster_registration` names that trial table or its folder; empty means the trial table given to `voltage`.

Each line takes the verdict of the frame whose centre (`DSframes`) is nearest. The `rec_neg_err` rule runs per trial, as in GIAnT, with `motion_median_window_s`, `motion_pad_s`, `motion_discard_initial_s` and `motion_raster_scale_floor`. Two properties carried over from GIAnT: the median is zero-padded, so the first frames of a trial are flagged more easily, and a trial shorter than half the median window is flagged whole.

A sample has *no raster QC* when no registered trial covers its line, the alignment file is absent or unreadable, or the rule's value for its frame is NaN (for `rec_neg_err` a NaN also blanks the median windows that hold it). Such samples are written to `frame_info/motion_qc_missing` and are censored or kept according to `motion_missing_qc` (`censor` by default); they are never counted as passed. A table with no registration at all is an error. GIAnT's own `registrationFailed` flag of a trial is stored and not acted on.

Written per path: `frame_info/motion_censor`, `frame_info/motion_qc_missing`, and `frame_info/raster_qc/source_<n>/` with the frame lines, both rules' series for every frame (`motion_row`, `motion_col`, `tracking_error_px`; `rec_neg_err`, `normalized`), the verdict of the rule in use, the rule and threshold as attributes, and the alignment files. Either rule, or a different threshold, can be applied later without the raw data.

## Raster registration (`voltex.registration`)

`register_raster_rois(trial_table)` runs GIAnT's `MultiRoiRegistration` (GIAnT-Python `register_multiroi`) on a session. GIAnT-Python is a dependency of the `registration` extra, pinned to one commit in `pyproject.toml`; its code is not copied into this package. The registration that VOLTex runs is therefore the registration of the GIAnT pipeline at that commit, and its output can be exchanged with a registration made by `giant register` or by the GIAnT Code Ocean capsule.

The session's trial table is not changed. A copy in `raster_registration/` beside it points at the raw data (found even when the session was moved; `data_dir` overrides) and at that folder; GIAnT registers the copy and writes `raster_registration/motion_correction/*_ALIGNMENTDATA.h5`. `read_registration` uses a trial table's own `motion_correction` when it has one, else `raster_registration/` beside it. Trials already registered with the same settings are kept, so a run that was interrupted resumes.

`process_voltage` calls it when the censoring rule needs a registration and none is found. `voltage` itself never registers.

GIAnT-Python and VOLTex name the same reader (`slap2-utils`) from two forks; `[tool.uv] override-dependencies` installs one copy (the one VOLTex is tested against) for both.

## Line gains (`trace_line_gain`)

The MATLAB estimator takes every visit of a superpixel to have the same expected sample. In real recordings a superpixel reads differently on different lines of the scan cycle, by several percent; the lowest readings are on lines that are not followed by another read of the same superpixel. Because an ROI is read on a fixed set of lines, this puts the scan-cycle rate and its multiples into `raw_f` (a median of 4 % peak to peak in ASAP8 somatic ROIs, up to 11 %).

With `trace_line_gain = "fit"` (default) the model is `E[x_p on line j] = m_p(t) * g_pj`. `g_pj` is fixed for a recording: the mean sample of superpixel `p` on line `j` over its mean sample on all its lines, from 20,000 cycles taken in 20 stretches spread over the recording (all cycles when there are fewer). In the estimator the indicator of a visit becomes `g_pj`, in the kernel term and in the window mean alike:

    trace(t) = sum_p share_p (k * x_p)(t) / sum_p m_p(t) (k * g_p)(t) * sum_p m_p(t),   m_p(t) = window sum of x_p / window sum of g_p

The samples are not rescaled. For samples whose variance is proportional to their mean, this ratio of weighted sums is the maximum-likelihood estimate of the common time course. Kernel, sampling rate and bandwidth are unchanged, nothing is subtracted, and no parameter is fitted per time point; the gains are a property of the acquisition schedule.

A recording of fewer than 1,000 cycles keeps unit gains, because a gain estimated from so few samples is noisier than the effect. `frame_info/line_gain/source_<n>` holds the gains pooled per ROI and line and, as `cycles_used`, how many cycles they come from (0: not estimated). `trace_line_gain = "none"` gives the MATLAB estimator; `validation/compare_with_matlab.py` uses it.

The variance factor uses the same gains: `F1` and `F2` are sums of `k g` and `k^2 g` over the visits.

## Variance factor (`variance_mode`)

With `variance_mode = "kernel"` `sources/temporal/var_factor` holds, for every sample of `raw_f`, the factor `v` in `Var[raw_f] = g * raw_f * v`, where `g` is the variance of a raw sample divided by its mean. It follows GIAnT-Python #89: with `F1` and `F2` the sums of the kernel and of its square over the visits of a superpixel inside the kernel window, and `e` the expected brightness of the superpixel,

    v = sum(e) * sum(share^2 * e * F2) / (sum(e * F1) * sum(share * e * F1))

For one superpixel this is `F2 / F1^2`, the reciprocal of the effective number of samples. Because an ROI is read on a fixed set of lines of the scan cycle, `v` changes with the line of the cycle; dividing a trace's deviations by `sqrt(v)` removes that part of the scan-phase pattern of its noise. `raw_f`, `f0` and `dff` are not changed by this option, and nothing is filtered. `variance_mode = "none"` (default) leaves the dataset out.
