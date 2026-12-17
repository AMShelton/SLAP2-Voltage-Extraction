"""Extract native-rate voltage signals and write the public HDF5 contract.

For compatibility with established consumers, path names are ``Path1`` based,
trial-table line bounds are one-based and inclusive, and temporal data
have dimensions ``(n_rois, 1, n_samples)`` stored column-major, which h5py
reads as ``(n_samples, 1, n_rois)``. Python implementation details use
zero-based indices and half-open slices.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
import re
import time
from typing import Any
import warnings

import h5py
import numpy as np

from .parameters.set_params import set_params
from .io import load_struct_from_h5, save_struct_to_h5
from .trace import Trace, TraceStream
from .source_extraction import (
    compute_source_motion_mask,
    compute_voltage_dff,
    compute_voltage_f0,
    online_motion_record,
    online_motion_sample_lines,
    resolve_polarity,
)
from .exceptions import Slap2VoltageError
from .source_extraction.raster_censor import raster_line_mask, read_registration

try:
    from slap2_utils import MultiDataFiles as MultiDataFiles  # type: ignore[import-not-found]
except ImportError:
    MultiDataFiles = None  # type: ignore[assignment,misc]


FORMAT_VERSION = "0.2.5"
ReaderFactory = Callable[[str | Path], object]


def _error(code: str, message: str) -> Slap2VoltageError:
    return Slap2VoltageError(code, message)


def _get(value: object, *names: str, default: Any = None) -> Any:
    for name in names:
        if isinstance(value, Mapping) and name in value:
            return value[name]
        if hasattr(value, name):
            return getattr(value, name)
    return default


def _close(value: object | None) -> None:
    if value is not None:
        closer = getattr(value, "close", None)
        if callable(closer):
            closer()


def _reader_factory(factory: ReaderFactory | None) -> ReaderFactory:
    selected = factory or MultiDataFiles
    if selected is None:
        raise _error(
            "Voltage:MissingSLAP2Reader",
            "Cannot resolve slap2_utils.MultiDataFiles. Install slap2-utils.",
        )
    return selected


def resolve_trial_table_path(input_path: str | Path) -> Path:
    path = Path(input_path)
    if path.is_dir():
        path = path / "trial_table.h5"
    if not path.is_file():
        raise _error("Voltage:TrialTableNotFound", f"Could not find trial table: {path}")
    return path


def validate_trial_table(trial_table: Mapping[str, Any]) -> None:
    for name in ("filename", "slap2_info"):
        if name not in trial_table:
            raise _error("Voltage:InvalidTrialTable", f"trial_table.h5 is missing /{name}.")
    info = trial_table["slap2_info"]
    if not isinstance(info, Mapping) or "first_line" not in info or "last_line" not in info:
        raise _error(
            "Voltage:InvalidTrialTable",
            "trial_table.h5 must contain slap2_info/first_line and last_line.",
        )


def normalize_filename_grid(value: object) -> np.ndarray:
    array = np.asarray(value, dtype=object)
    if array.ndim == 0:
        array = array.reshape(1, 1)
    elif array.ndim == 1:
        array = array.reshape(1, -1)
    elif array.ndim != 2:
        raise _error("Voltage:InvalidFilenameGrid", "trial_table.filename must be a two-dimensional grid.")
    result = np.empty(array.shape, dtype=object)
    for index, item in np.ndenumerate(array):
        if item is None or (isinstance(item, np.ndarray) and item.size == 0):
            result[index] = ""
        elif isinstance(item, bytes):
            result[index] = item.decode("utf-8")
        else:
            result[index] = str(item)
    return result


def normalize_line_ranges(
    trial_table: Mapping[str, Any],
    filenames: np.ndarray,
    first_line_raw: object,
    last_line_raw: object,
) -> tuple[np.ndarray, np.ndarray]:
    """Normalize serialized one-based bounds to one-based inclusive integers."""

    first_line = np.rint(np.asarray(first_line_raw, dtype=np.float64)).astype(np.int64)
    last_line = np.rint(np.asarray(last_line_raw, dtype=np.float64)).astype(np.int64)
    if first_line.ndim == 1:
        first_line = first_line.reshape(1, -1)
    if last_line.ndim == 1:
        last_line = last_line.reshape(1, -1)
    info = trial_table.get("slap2_info", {})
    convention = str(info.get("line_range_convention", "")).strip().lower() if isinstance(info, Mapping) else ""
    if convention != "inclusive":
        for index, filename in np.ndenumerate(filenames):
            if filename and "-cycle-" in str(filename).lower():
                last_line[index] -= 1
    return first_line, last_line


def acquisition_prefix(filename: str) -> str:
    name = Path(filename).stem
    prefix = re.sub(r"_DMD\d+.*$", "", name, flags=re.IGNORECASE)
    prefix = re.sub(r"-DMD\d+.*$", "", prefix, flags=re.IGNORECASE)
    return prefix or name


def relabel_stable(values: object) -> np.ndarray:
    vals = np.asarray(values, dtype=np.float64).reshape(-1)
    result = np.ones(vals.size, dtype=np.int32)
    seen: list[float] = []
    for index, value in enumerate(vals):
        if not np.isfinite(value):
            result[index] = max(1, len(seen))
            continue
        if value not in seen:
            seen.append(float(value))
        result[index] = seen.index(float(value)) + 1
    return result


def infer_analysis_epochs(trial_table: Mapping[str, Any], filenames: np.ndarray) -> np.ndarray:
    n_paths, n_trials = filenames.shape
    result = np.ones((n_paths, n_trials), dtype=np.int32)
    explicit = np.asarray(trial_table.get("epoch", []), dtype=np.float64)
    if explicit.ndim == 1 and n_paths == 1:
        explicit = explicit.reshape(1, -1)
    for path_index in range(n_paths):
        use_explicit = explicit.shape == filenames.shape
        if use_explicit:
            finite = explicit[path_index, np.isfinite(explicit[path_index])]
            use_explicit = np.unique(finite).size > 1
        if use_explicit:
            result[path_index] = relabel_stable(explicit[path_index])
            continue
        current = 1
        previous = ""
        for trial_index in range(n_trials):
            filename = str(filenames[path_index, trial_index])
            if filename:
                prefix = acquisition_prefix(filename)
                if not previous:
                    previous = prefix
                elif prefix != previous:
                    current += 1
                    previous = prefix
            result[path_index, trial_index] = current
    return result


def resolve_data_dir(trial_table: Mapping[str, Any], trial_table_dir: Path, override: str = "") -> Path:
    """Folder of the raw files: ``override`` if given, else the trial table's, else beside the table.

    The trial table stores an absolute path from the machine that built it, which is stale once a
    session folder is moved or seen through another drive mapping.
    """
    if override:
        folder = Path(override)
        if not folder.is_dir():
            raise _error("Voltage:MissingDataDir", f"data_dir is not a folder: {folder}")
        return folder
    data_dir = trial_table.get("datadr", "")
    if isinstance(data_dir, np.ndarray) and data_dir.size == 1:
        data_dir = data_dir.item()
    if data_dir:
        return Path(str(data_dir))
    dynamic = trial_table_dir / "dynamic_data"
    return dynamic if dynamic.is_dir() else trial_table_dir


def resolve_data_file_path(data_dir: Path, trial_table_dir: Path, filename: str) -> Path:
    candidates = (
        Path(filename),
        data_dir / filename,
        trial_table_dir / filename,
        trial_table_dir / "dynamic_data" / filename,
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise _error(
        "Voltage:MissingDataFile",
        f"Could not find raw SLAP2 file {filename} in {data_dir} or beside the trial table. "
        "If the session was moved, set the data_dir parameter to the folder that holds the .dat files.",
    )


def build_acquisition_roi_mask(roi: object, n_rows: int, n_cols: int, source_roi_idx: int) -> np.ndarray:
    stored = _get(roi, "mask", default=None)
    if stored is not None and np.asarray(stored).size:
        mask = np.asarray(stored, dtype=bool).squeeze()
        # MATLAB lineage: accept acquisition masks whose spatial axes arrive transposed.
        if mask.shape == (n_cols, n_rows) and mask.shape != (n_rows, n_cols):
            mask = mask.T
        if mask.shape != (n_rows, n_cols):
            raise _error(
                "Voltage:UnexpectedMaskSize",
                f"Acquisition ROI {source_roi_idx + 1} mask size is {mask.shape}; expected {(n_rows, n_cols)}.",
            )
    else:
        shape = np.asarray(_get(roi, "shape_data", "shapeData", default=[]), dtype=np.float64)
        if shape.ndim != 2 or shape.shape[0] != 2 or shape.size == 0:
            raise _error(
                "Voltage:MissingRoiMask",
                f"Acquisition ROI {source_roi_idx + 1} has no usable mask/shapeData.",
            )
        # slap2_utils shapeData is 2 x N: row coordinates followed by columns.
        coordinates = np.rint(shape).astype(np.int64).T - 1
        valid = (
            (coordinates[:, 0] >= 0)
            & (coordinates[:, 0] < n_rows)
            & (coordinates[:, 1] >= 0)
            & (coordinates[:, 1] < n_cols)
        )
        if not np.all(valid):
            warnings.warn(
                f"Voltage:RoiShapeOutOfBounds: Acquisition ROI {source_roi_idx + 1} has "
                f"{np.count_nonzero(~valid)} out-of-bounds shapeData pixels; ignoring them.",
                RuntimeWarning,
                stacklevel=2,
            )
        mask = np.zeros((n_rows, n_cols), dtype=bool)
        coordinates = coordinates[valid]
        if coordinates.size:
            mask[coordinates[:, 0], coordinates[:, 1]] = True
    if not np.any(mask):
        warnings.warn(
            f"Voltage:EmptyAcquisitionROI: Acquisition ROI {source_roi_idx + 1} produced an empty mask.",
            RuntimeWarning,
            stacklevel=2,
        )
    return mask


def safe_roi_mode_string(value: object) -> str:
    if value is None:
        return ""
    try:
        return str(value)
    except Exception:
        return f"<{type(value).__name__}>"


def discover_voltage_rois(
    multi_data_files: object, z_idx: int, ch_idx: int
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    metadata = multi_data_files.metaData  # type: ignore[attr-defined]
    rois = metadata.AcquisitionContainer.ROIs
    if rois is None:
        raise _error(
            "Voltage:MissingAcquisitionROIs",
            "SLAP2 metadata are missing AcquisitionContainer.ROIs.rois.",
        )
    if isinstance(rois, np.ndarray):
        roi_items = list(rois.reshape(-1))
    elif isinstance(rois, Sequence) and not isinstance(rois, (str, bytes)):
        roi_items = list(rois)
    else:
        roi_items = [rois]
    n_rows = int(metadata.dmdPixelsPerColumn)
    n_cols = int(metadata.dmdPixelsPerRow)
    masks: list[np.ndarray] = []
    source_indices: list[int] = []
    counts: list[int] = []
    modes: list[str] = []
    for source_index, roi in enumerate(roi_items):
        mask = build_acquisition_roi_mask(roi, n_rows, n_cols, source_index)
        modes.append(safe_roi_mode_string(_get(roi, "imageMode", default="")))
        trace = Trace(multi_data_files, z_idx, ch_idx)
        trace.set_pixel_idxs((), mask)
        count = len(trace.trace_pixels)
        counts.append(count)
        if count:
            source_indices.append(source_index)
            masks.append(mask)
    mask_stack = (
        np.stack(masks, axis=2)
        if masks
        else np.zeros((n_rows, n_cols, 0), dtype=bool)
    )
    indices = np.asarray(source_indices, dtype=np.int32)
    discovery = {
        "method": "parse_plan_integration_membership",
        "n_acquisition_rois": len(roi_items),
        "n_voltage_rois": len(source_indices),
        "source_roi_idx": indices,
        "integration_super_pixel_counts": np.asarray(counts, dtype=np.int64),
        "imaging_mode": modes,
    }
    return mask_stack, indices, discovery


def resolve_sample_rate_hz(multi_data_files: object) -> float:
    metadata = multi_data_files.metaData  # type: ignore[attr-defined]
    period = metadata.linePeriod_s
    if period is not None and np.asarray(period).size:
        rate = 1.0 / float(np.asarray(period).reshape(-1)[0])
    else:
        parse_plan = metadata.AcquisitionContainer.ParsePlan
        rate_value = parse_plan.get("lineRateHz")
        if rate_value is None:
            raise _error("Voltage:MissingSampleRate", "Could not resolve SLAP2 line/sample rate.")
        rate = float(rate_value)
    if not np.isfinite(rate) or rate <= 0:
        raise _error("Voltage:MissingSampleRate", "SLAP2 line/sample rate must be finite and positive.")
    return rate


_FAST_Z_PLACEHOLDER = -10203.0


def resolve_z_depth(multi_data_files: object, z_idx: int = 0) -> float:
    values = multi_data_files.hDataFiles[0].fastZs  # type: ignore[attr-defined]
    if values is None or not np.asarray(values).size:
        metadata = multi_data_files.metaData  # type: ignore[attr-defined]
        values = metadata.AcquisitionContainer.ParsePlan.get("zs", [])
    array = np.asarray(values, dtype=np.float64).reshape(-1)
    # slap2_utils puts a placeholder before the planes of old-format metadata.
    if array.size and array[0] == _FAST_Z_PLACEHOLDER:
        array = array[1:]
    return float(array[z_idx]) if 0 <= z_idx < array.size else float("nan")


def get_geometry_meta(multi_data_files: object) -> dict[str, Any]:
    metadata = multi_data_files.metaData  # type: ignore[attr-defined]
    header = multi_data_files.header  # type: ignore[attr-defined]
    return {
        "dmd_pixels_per_row": metadata.dmdPixelsPerRow,
        "dmd_pixels_per_column": metadata.dmdPixelsPerColumn,
        "samples_per_line": metadata.samplesPerLine,
        "channels_save": metadata.channelsSave,
        "lines_per_cycle": header["linesPerCycle"],
    }


def validate_parse_plan_compatibility(multi_data_files: object, path_idx: int) -> None:
    for name in ("lineSuperPixelIDs", "lineFastZIdxs"):
        if getattr(multi_data_files, name, None) is None:
            raise _error(
                "Voltage:ParsePlanMissingField",
                f"Path{path_idx + 1} MultiDataFiles is missing {name}.",
            )
    data_files = getattr(multi_data_files, "hDataFiles", None)
    if not data_files or getattr(data_files[0], "zPixelReplacementMaps", None) is None:
        raise _error(
            "Voltage:ParsePlanMissingField",
            f"Path{path_idx + 1} DataFile is missing zPixelReplacementMaps.",
        )
    if not len(data_files[0].zPixelReplacementMaps) or not len(
        multi_data_files.lineSuperPixelIDs  # type: ignore[attr-defined]
    ):
        raise _error("Voltage:EmptyParsePlan", f"Path{path_idx + 1} has an empty SLAP2 parse plan.")


def validate_source_compatibility(
    path_idx: int,
    source_name: str,
    canonical_meta: Mapping[str, Any],
    source_meta: Mapping[str, Any],
    canonical_masks: np.ndarray,
    source_masks: np.ndarray,
    canonical_source_roi_idx: np.ndarray,
    source_roi_idx: np.ndarray,
    canonical_rate: float,
    source_rate: float,
) -> None:
    for name, value in canonical_meta.items():
        if not np.array_equal(np.asarray(value), np.asarray(source_meta.get(name))):
            raise _error(
                "Voltage:IncompatibleSource",
                f"Path{path_idx + 1} source {source_name} changed {name}.",
            )
    if not np.array_equal(canonical_masks, source_masks):
        raise _error(
            "Voltage:IncompatibleSourceROIs",
            f"Path{path_idx + 1} source {source_name} has different integration ROI masks.",
        )
    if not np.array_equal(canonical_source_roi_idx, source_roi_idx):
        raise _error(
            "Voltage:IncompatibleSourceROIs",
            f"Path{path_idx + 1} source {source_name} changed integration ROI order/identity.",
        )
    if abs(canonical_rate - source_rate) > max(1e-9, 1e-9 * abs(canonical_rate)):
        raise _error(
            "Voltage:IncompatibleSampleRate",
            f"Path{path_idx + 1} source {source_name} changed sample rate.",
        )


def compute_trial_offsets(lengths: object) -> tuple[np.ndarray, int]:
    values = np.asarray(lengths, dtype=np.int64).reshape(-1)
    offsets = np.zeros(values.size, dtype=np.int64)
    running = 0
    for index, length in enumerate(values):
        if length > 0:
            offsets[index] = running
            running += int(length)
    return offsets, running


def _create_dataset(handle: h5py.File, path: str, value: object, dtype: object) -> h5py.Dataset:
    """Write ``value`` in the column-major interchange layout.

    ``value`` has the dimensions of the established contract (for example
    ``(n_rois, 1, n_rows, n_cols)``). Files of this contract store arrays
    column-major (``row_major=0``), so h5py sees the axes reversed.
    """

    parent, name = path.rsplit("/", 1)
    group = handle.require_group(parent)
    array = np.asarray(value, dtype=dtype)
    if array.ndim == 0:
        array = array.reshape(1, 1)
    elif array.ndim == 1:
        array = array.reshape(-1, 1)
    return group.create_dataset(name, data=array.T, dtype=dtype)


def initialize_path_output(
    filename: Path,
    path_name: str,
    masks: np.ndarray,
    source_roi_idx: np.ndarray,
    sample_rate_hz: float,
    z_depth: float,
    trial_lengths: np.ndarray,
    trial_epoch: np.ndarray,
    first_line: np.ndarray,
    last_line: np.ndarray,
    trial_offsets: np.ndarray,
    params: Mapping[str, object],
) -> None:
    _, total_samples = compute_trial_offsets(trial_lengths)
    chunk_samples = min(total_samples, int(params["h5_chunk_samples"])) if total_samples else 1
    with h5py.File(filename, "a") as handle:
        _create_dataset(handle, f"{path_name}/Z_depths", [z_depth], np.float64)
        _create_dataset(handle, f"{path_name}/sample_rate_hz", sample_rate_hz, np.float64)
        _create_dataset(handle, f"{path_name}/frame_info/trial_num_frames", trial_lengths.reshape(-1, 1), np.int32)
        _create_dataset(handle, f"{path_name}/frame_info/trial_epoch", trial_epoch.reshape(-1, 1), np.int32)
        if total_samples:
            frame = handle.require_group(f"{path_name}/frame_info")
            # Column-major interchange layout: a (total_samples, 1) vector is (1, total_samples) in h5py.
            line_dataset = frame.create_dataset(
                "frame_line_idxs", (1, total_samples), dtype=np.int32, chunks=(1, chunk_samples)
            )
            epoch_dataset = frame.create_dataset(
                "sample_epoch", (1, total_samples), dtype=np.int32, chunks=(1, chunk_samples)
            )
            if bool(params["motion_censor_enable"]):
                frame.create_dataset(
                    "motion_censor",
                    (1, total_samples),
                    dtype=np.uint8,
                    chunks=(1, chunk_samples),
                    fillvalue=0,
                )
            for trial_index, length in enumerate(trial_lengths):
                n = int(length)
                if n <= 0:
                    continue
                lines = np.arange(int(first_line[trial_index]), int(last_line[trial_index]) + 1, dtype=np.int32)
                if lines.size != n:
                    raise _error(
                        "Voltage:InternalTrialLengthMismatch",
                        f"Trial {trial_index + 1} line vector length mismatch.",
                    )
                offset = int(trial_offsets[trial_index])
                line_dataset[0, offset : offset + n] = lines
                epoch_dataset[0, offset : offset + n] = int(trial_epoch[trial_index])
        n_rois = masks.shape[2]
        if not n_rois or not total_samples:
            return
        n_rows, n_cols = masks.shape[:2]
        profiles = np.moveaxis(masks, 2, 0).astype(np.float32)[:, None, :, :]
        coords = np.zeros((n_rois, 3), dtype=np.float64)
        pixel_count = np.zeros((n_rois, 1), dtype=np.int32)
        row_grid, column_grid = np.indices((n_rows, n_cols))
        for roi_index in range(n_rois):
            mask = masks[:, :, roi_index]
            pixel_count[roi_index, 0] = np.count_nonzero(mask)
            if np.any(mask):
                coords[roi_index, 1] = np.mean(row_grid[mask])
                coords[roi_index, 2] = np.mean(column_grid[mask])
        _create_dataset(handle, f"{path_name}/sources/spatial/profiles", profiles, np.float32)
        _create_dataset(handle, f"{path_name}/sources/spatial/coords", coords, np.float64)
        # MATLAB lineage: serialized source ROI identifiers remain one-based for existing consumers.
        _create_dataset(
            handle,
            f"{path_name}/sources/spatial/source_roi_index",
            (source_roi_idx + 1).reshape(-1, 1),
            np.int32,
        )
        _create_dataset(handle, f"{path_name}/sources/spatial/roi_pixel_count", pixel_count, np.int32)
        temporal = handle.require_group(f"{path_name}/sources/temporal")
        dtype = np.float64 if params["precision"] == "double" else np.float32
        compression = "gzip" if int(params["h5_deflate"]) > 0 else None
        compression_opts = int(params["h5_deflate"]) if compression else None
        names = ("raw_f", "f0", "dff") + (("var_factor",) if params["variance_mode"] == "kernel" else ())
        for name in names:
            # (n_rois, 1, total_samples) in the contract; time is the first h5py axis.
            temporal.create_dataset(
                name,
                (total_samples, 1, n_rois),
                dtype=dtype,
                chunks=(chunk_samples, 1, 1),
                fillvalue=np.nan,
                compression=compression,
                compression_opts=compression_opts,
            )
        if "var_factor" in temporal:
            temporal["var_factor"].attrs["meaning"] = (
                "Var[raw_f] = g * raw_f * var_factor for samples whose variance is g times their mean; "
                "sum of the squared kernel over the samples used, over the squared sum of the kernel, "
                "pooled over superpixels by expected brightness."
            )
        dff = temporal["dff"]
        dff.attrs["indicator_name"] = str(params["indicator_name"])
        dff.attrs["polarity"] = int(params["polarity"])


def trials_are_contiguous_in_source_and_output(
    trials: np.ndarray,
    first_line: np.ndarray,
    last_line: np.ndarray,
    trial_offsets: np.ndarray,
    trial_lengths: np.ndarray,
) -> bool:
    for previous, current in zip(trials[:-1], trials[1:], strict=True):
        if int(first_line[current]) != int(last_line[previous]) + 1:
            return False
        if int(trial_offsets[current]) != int(trial_offsets[previous]) + int(trial_lengths[previous]):
            return False
    return True


def _valid_trials(trials: object, trial_lengths: np.ndarray) -> np.ndarray:
    result = np.sort(np.asarray(trials, dtype=np.int64).reshape(-1))
    return result[trial_lengths[result] > 0]


def write_raw_block(
    dataset: h5py.Dataset,
    block: np.ndarray,
    block_first_line: int,
    trial_indices: object,
    first_line: np.ndarray,
    last_line: np.ndarray,
    trial_offsets: np.ndarray,
    trial_lengths: np.ndarray,
) -> int:
    """Write the lines of a ``(n_lines, n_rois)`` block that belong to the given trials.

    ``block_first_line`` is the zero-based source line of the block's first row.
    """

    writes = 0
    block_stop_line = block_first_line + block.shape[0]
    for trial_index in _valid_trials(trial_indices, trial_lengths):
        trial_first = int(first_line[trial_index]) - 1
        trial_stop = int(last_line[trial_index])
        lo, hi = max(trial_first, block_first_line), min(trial_stop, block_stop_line)
        if lo >= hi:
            continue
        output_start = int(trial_offsets[trial_index]) + lo - trial_first
        dataset[output_start : output_start + hi - lo, 0, :] = block[
            lo - block_first_line : hi - block_first_line
        ]
        writes += 1
    return writes


def resolve_motion_censor_source(params: Mapping[str, object]) -> str:
    """``"none"``, ``"online"``, ``"tracking_error"`` or ``"rec_neg_err"``.

    With ``"auto"`` the polarity decides (``polarity``, or the one of ``indicator_name``). An
    indicator that dims with depolarization (polarity -1) is
    censored on the tracking error (registered position of the raster frames), because a dimmer
    frame can be signal there. One that brightens is censored on the raster recNegErr.
    """
    if not bool(params["motion_censor_enable"]):
        return "none"
    source = str(params["motion_censor_source"])
    if source != "auto":
        return source
    polarity = resolve_polarity(params["indicator_name"], params["polarity"])
    return "rec_neg_err" if polarity > 0 else "tracking_error"


def write_raster_qc(
    filename: Path, path_name: str, source_idx: int, source_name: str, info: Mapping[str, Any]
) -> None:
    """Per-frame raster QC of one recording, kept so the mask can be recomputed without the raw data."""
    with h5py.File(filename, "a") as handle:
        group = handle.require_group(f"{path_name}/frame_info/raster_qc/source_{source_idx + 1}")
        group.attrs["recording"] = source_name
        group.attrs["rule"] = str(info["rule"])
        group.attrs["threshold"] = float(info["threshold"])
        group.attrs["meaning"] = (
            "discard is the rule's verdict per registered frame; each line takes its nearest frame. "
            "tracking_error: tracking_error_px (distance of motion_row/motion_col from the trial's "
            "median, pixels) above threshold. rec_neg_err: GIAnT discard_frames, normalized above "
            "threshold. Both series are stored whichever rule decided."
        )
        group.create_dataset("frame_line", data=np.asarray(info["line"], dtype=np.float64))
        for name in ("rec_neg_err", "normalized", "motion_row", "motion_col", "tracking_error_px"):
            group.create_dataset(name, data=np.asarray(info[name], dtype=np.float64))
        group.create_dataset("discard", data=np.asarray(info["discard"], dtype=np.uint8))
        group.create_dataset("frame_trial", data=np.asarray(info["trial"], dtype=np.int32) + 1)
        trials = info["trials"]
        group.create_dataset("trial", data=np.asarray([t["trial"] + 1 for t in trials], dtype=np.int32))
        group.create_dataset(
            "trial_alignment_read", data=np.asarray([t["read"] for t in trials], dtype=np.uint8)
        )
        group.create_dataset(
            "trial_registration_failed",
            data=np.asarray([t["registration_failed"] for t in trials], dtype=np.uint8),
        )
        group.create_dataset(
            "trial_alignment_file",
            data=np.asarray([t["alignment_name"] for t in trials], dtype=object),
            dtype=h5py.string_dtype(),
        )


def write_motion_mask_slices(
    filename: Path,
    path_name: str,
    line_mask: np.ndarray,
    trial_indices: object,
    first_line: np.ndarray,
    last_line: np.ndarray,
    trial_offsets: np.ndarray,
    trial_lengths: np.ndarray,
    dataset_name: str = "motion_censor",
) -> None:
    trials = _valid_trials(trial_indices, trial_lengths)
    if not trials.size:
        return
    with h5py.File(filename, "a") as handle:
        frame = handle[f"{path_name}/frame_info"]
        if dataset_name not in frame:
            like = frame["motion_censor"]
            frame.create_dataset(dataset_name, like.shape, dtype=np.uint8, chunks=like.chunks, fillvalue=0)
        dataset = frame[dataset_name]
        if trials_are_contiguous_in_source_and_output(
            trials, first_line, last_line, trial_offsets, trial_lengths
        ):
            n = int(np.sum(trial_lengths[trials]))
            start = int(first_line[trials[0]]) - 1
            stop = int(last_line[trials[-1]])
            segment = line_mask[start:stop]
            if start < 0 or stop > line_mask.size or segment.size != n:
                raise _error("Voltage:MotionMaskLengthMismatch", "Contiguous motion-mask length mismatch.")
            output_start = int(trial_offsets[trials[0]])
            dataset[0, output_start : output_start + n] = segment.astype(np.uint8)
            return
        for trial_index in trials:
            n = int(trial_lengths[trial_index])
            start = int(first_line[trial_index]) - 1
            stop = int(last_line[trial_index])
            segment = line_mask[start:stop]
            if start < 0 or stop > line_mask.size or segment.size != n:
                raise _error(
                    "Voltage:MotionMaskLengthMismatch",
                    f"Trial{trial_index + 1} motion-mask length mismatch.",
                )
            output_start = int(trial_offsets[trial_index])
            dataset[0, output_start : output_start + n] = segment.astype(np.uint8)


def write_derived_epoch(
    filename: Path,
    path_name: str,
    roi_idx: int,
    trials: object,
    trial_offsets: np.ndarray,
    trial_lengths: np.ndarray,
    f0: np.ndarray,
    dff: np.ndarray,
) -> None:
    selected = _valid_trials(trials, trial_lengths)
    if not selected.size:
        return
    n_epoch = int(np.sum(trial_lengths[selected]))
    if f0.size != n_epoch or dff.size != n_epoch:
        raise _error("Voltage:DerivedLengthMismatch", "Derived epoch length mismatch.")
    for previous, current in zip(selected[:-1], selected[1:], strict=True):
        if trial_offsets[current] != trial_offsets[previous] + trial_lengths[previous]:
            raise _error("Voltage:DisjointEpoch", "Epoch trials are not contiguous on the output axis.")
    start = int(trial_offsets[selected[0]])
    with h5py.File(filename, "a") as handle:
        handle[f"{path_name}/sources/temporal/f0"][start : start + n_epoch, 0, roi_idx] = f0
        handle[f"{path_name}/sources/temporal/dff"][start : start + n_epoch, 0, roi_idx] = dff


def transform_path_epochs(
    filename: Path,
    path_name: str,
    n_rois: int,
    trial_epoch: np.ndarray,
    trial_offsets: np.ndarray,
    trial_lengths: np.ndarray,
    sample_rate_hz: float,
    params: Mapping[str, object],
    epoch_ids: object,
) -> dict[str, float]:
    timing = {"read_s": 0.0, "compute_s": 0.0, "write_s": 0.0}
    valid_trials = np.flatnonzero(trial_lengths > 0)
    for roi_idx in range(n_rois):
        for epoch_id in np.asarray(epoch_ids).reshape(-1):
            trials = valid_trials[trial_epoch[valid_trials] == epoch_id]
            if not trials.size:
                continue
            expected = np.arange(trials[0], trials[-1] + 1)
            expected = expected[trial_lengths[expected] > 0]
            if not np.array_equal(trials, expected):
                raise _error("Voltage:DisjointEpoch", f"Path epoch {epoch_id} occurs in disjoint blocks.")
            start = int(trial_offsets[trials[0]])
            n_epoch = int(np.sum(trial_lengths[trials]))
            started = time.perf_counter()
            with h5py.File(filename, "r") as handle:
                raw = np.asarray(
                    handle[f"{path_name}/sources/temporal/raw_f"][start : start + n_epoch, 0, roi_idx]
                ).reshape(-1)
                censor = (
                    np.asarray(
                        handle[f"{path_name}/frame_info/motion_censor"][0, start : start + n_epoch],
                        dtype=bool,
                    )
                    if bool(params["motion_censor_enable"])
                    else np.zeros(n_epoch, dtype=bool)
                )
            timing["read_s"] += time.perf_counter() - started
            started = time.perf_counter()
            raw_for_derived = raw.copy()
            raw_for_derived[censor] = np.nan
            f0, _ = compute_voltage_f0(raw_for_derived, sample_rate_hz, params)
            dff, _ = compute_voltage_dff(
                raw_for_derived,
                f0,
                params["indicator_name"],
                params["polarity"],
                params["precision"],
            )
            f0[censor] = np.nan
            dff[censor] = np.nan
            timing["compute_s"] += time.perf_counter() - started
            started = time.perf_counter()
            write_derived_epoch(filename, path_name, roi_idx, trials, trial_offsets, trial_lengths, f0, dff)
            timing["write_s"] += time.perf_counter() - started
    return timing


def empty_timing() -> dict[str, float]:
    return {
        "metadata_s": 0.0,
        "source_open_s": 0.0,
        "output_init_s": 0.0,
        "raw_trace_s": 0.0,
        "raw_write_s": 0.0,
        "raw_h5_writes": 0.0,
        "derived_read_s": 0.0,
        "derived_compute_s": 0.0,
        "derived_write_s": 0.0,
        "total_s": 0.0,
    }


def configure_parallel_pool(params: Mapping[str, object]) -> dict[str, object]:
    """Return parameters configured for Python's per-batch thread executor."""

    result = dict(params)
    if bool(result["use_parallel"]) and int(result["n_workers"]) < 1:
        warnings.warn(
            "Voltage:ParallelPoolFailed: invalid worker count; using synchronous extraction.",
            RuntimeWarning,
            stacklevel=2,
        )
        result["use_parallel"] = False
    return result


def cleanup_partial_output(output_path: Path, original_error: BaseException) -> None:
    if not output_path.is_file():
        return
    try:
        output_path.unlink()
    except OSError as cleanup_error:
        warnings.warn(
            f"Voltage:PartialOutputCleanupFailed: extraction failed with {original_error!r}, and "
            f"the incomplete output could not be removed: {cleanup_error}.",
            RuntimeWarning,
            stacklevel=2,
        )


def voltage(
    dr_or_path_to_trial_table: str | Path,
    params_in: object | None = None,
    *,
    reader_factory: ReaderFactory | None = None,
) -> dict[str, Any]:
    """Extract SLAP2 integration-ROI voltage fluorescence to an experiment summary."""

    run_started = time.perf_counter()
    trial_table_path = resolve_trial_table_path(dr_or_path_to_trial_table)
    params = set_params("Voltage", params_in)
    params["polarity"] = resolve_polarity(
        params["indicator_name"], params["polarity"]
    )
    trial_table = load_struct_from_h5(trial_table_path)
    validate_trial_table(trial_table)
    trial_table_dir = trial_table_path.parent
    data_dir = resolve_data_dir(trial_table, trial_table_dir, str(params["data_dir"]))
    censor_source = resolve_motion_censor_source(params)
    registration = (
        read_registration(str(params["motion_raster_registration"]) or trial_table_path)
        if censor_source in ("tracking_error", "rec_neg_err")
        else []
    )
    output_dir = (
        Path(str(params["output_dir"]))
        if params["output_dir"]
        else trial_table_dir / "source_extraction"
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / str(params["output_filename"])
    if output_path.exists():
        if bool(params["overwrite"]):
            output_path.unlink()
        else:
            raise _error(
                "Voltage:OutputExists",
                f"Output already exists: {output_path}. Set overwrite=true to replace it.",
            )

    filenames = normalize_filename_grid(trial_table["filename"])
    info = trial_table["slap2_info"]
    assert isinstance(info, Mapping)
    first_line, last_line = normalize_line_ranges(
        trial_table, filenames, info["first_line"], info["last_line"]
    )
    if first_line.shape != filenames.shape or last_line.shape != filenames.shape:
        raise _error(
            "Voltage:TrialTableShapeMismatch",
            "filename, slap2_info.first_line, and slap2_info.last_line must have identical size.",
        )
    analysis_epoch = infer_analysis_epochs(trial_table, filenames)
    n_paths, n_trials = filenames.shape
    trial_num_samples = np.zeros((n_paths, n_trials), dtype=np.int64)
    valid_bounds = (first_line >= 1) & (last_line >= first_line)
    trial_num_samples[valid_bounds & (filenames != "")] = (
        last_line[valid_bounds & (filenames != "")] - first_line[valid_bounds & (filenames != "")] + 1
    )

    try:
        print(
            f"[voltage] Starting extraction: {n_paths} path(s), {n_trials} trial slot(s)",
            flush=True,
        )
        print(f"[voltage] Writing: {output_path}", flush=True)
        save_struct_to_h5(
            {
                "format_version": FORMAT_VERSION,
                "polarity": params["polarity"],
                "params": params,
            },
            output_path,
        )
        summary: dict[str, Any] = {
            "trial_table_path": str(trial_table_path),
            "output_path": str(output_path),
            "params": params,
            "n_paths": n_paths,
            "n_trials": n_trials,
            "path": [{} for _ in range(n_paths)],
            "timing": {"path": [empty_timing() for _ in range(n_paths)]},
        }
        factory = _reader_factory(reader_factory)
        parallel_configured = False
        total_voltage_rois = 0
        for path_idx in range(n_paths):
            path_started = time.perf_counter()
            timing = empty_timing()
            valid_trials = np.flatnonzero((filenames[path_idx] != "") & (trial_num_samples[path_idx] > 0))
            print(
                f"[voltage] Path {path_idx + 1}/{n_paths}: "
                f"{valid_trials.size} valid trial(s)",
                flush=True,
            )
            if not valid_trials.size:
                warnings.warn(
                    f"Voltage:NoValidTrials: Path{path_idx + 1} has no valid trials; skipping.",
                    RuntimeWarning,
                    stacklevel=2,
                )
                timing["total_s"] = time.perf_counter() - path_started
                summary["timing"]["path"][path_idx] = timing
                continue
            source_names = filenames[path_idx, valid_trials].tolist()
            unique_sources = list(dict.fromkeys(source_names))
            source_groups = np.asarray([unique_sources.index(name) for name in source_names])
            first_source = resolve_data_file_path(data_dir, trial_table_dir, unique_sources[0])
            metadata_started = time.perf_counter()
            first_mdf = factory(first_source)
            validate_parse_plan_compatibility(first_mdf, path_idx)
            masks, source_roi_idx, discovery = discover_voltage_rois(
                first_mdf, int(params["z_idx"]), int(params["ch_idx"])
            )
            sample_rate_hz = resolve_sample_rate_hz(first_mdf)
            z_depth = resolve_z_depth(first_mdf, int(params["z_idx"]))
            canonical_meta = get_geometry_meta(first_mdf)
            timing["metadata_s"] += time.perf_counter() - metadata_started
            n_rois = masks.shape[2]
            total_voltage_rois += n_rois
            trial_offsets, total_samples = compute_trial_offsets(trial_num_samples[path_idx])
            print(
                f"[voltage] Path {path_idx + 1}/{n_paths}: found {n_rois} voltage ROI(s), "
                f"{len(unique_sources)} source file(s), {total_samples} sample(s)",
                flush=True,
            )
            path_name = f"/Path{path_idx + 1}"
            path_summary: dict[str, Any] = {
                "n_acquisition_rois": discovery["n_acquisition_rois"],
                "n_rois": n_rois,
                "source_roi_idx": source_roi_idx,
                "roi_discovery": discovery,
                "sample_rate_hz": sample_rate_hz,
                "total_samples": total_samples,
                "trial_num_samples": trial_num_samples[path_idx].copy(),
                "trial_epoch": analysis_epoch[path_idx].copy(),
            }
            summary["path"][path_idx] = path_summary
            if not n_rois:
                _close(first_mdf)
                timing["total_s"] = time.perf_counter() - path_started
                summary["timing"]["path"][path_idx] = timing
                path_summary["timing"] = timing
                continue
            started = time.perf_counter()
            initialize_path_output(
                output_path,
                path_name,
                masks,
                source_roi_idx,
                sample_rate_hz,
                z_depth,
                trial_num_samples[path_idx],
                analysis_epoch[path_idx],
                first_line[path_idx],
                last_line[path_idx],
                trial_offsets,
                params,
            )
            timing["output_init_s"] += time.perf_counter() - started
            if not parallel_configured:
                params = configure_parallel_pool(params)
                summary["params"] = params
                parallel_configured = True
            epoch_ids = list(dict.fromkeys(analysis_epoch[path_idx, valid_trials].tolist()))
            path_summary["epoch_ids"] = np.asarray(epoch_ids, dtype=np.int32)
            path_summary["motion"] = []
            workers = int(params["n_workers"]) if bool(params["use_parallel"]) else 1
            for source_idx, source_name in enumerate(unique_sources):
                source_trials = valid_trials[source_groups == source_idx]
                print(
                    f"[voltage] Path {path_idx + 1}/{n_paths}, "
                    f"source {source_idx + 1}/{len(unique_sources)}: {source_name} "
                    f"({source_trials.size} trial(s))",
                    flush=True,
                )
                if source_idx == 0:
                    mdf = first_mdf
                    first_mdf = None
                    source_masks = masks
                    source_indices = source_roi_idx
                else:
                    started = time.perf_counter()
                    source_path = resolve_data_file_path(data_dir, trial_table_dir, source_name)
                    mdf = factory(source_path)
                    timing["source_open_s"] += time.perf_counter() - started
                    validate_parse_plan_compatibility(mdf, path_idx)
                    source_masks, source_indices, _ = discover_voltage_rois(
                        mdf, int(params["z_idx"]), int(params["ch_idx"])
                    )
                try:
                    validate_source_compatibility(
                        path_idx,
                        source_name,
                        canonical_meta,
                        get_geometry_meta(mdf),
                        masks,
                        source_masks,
                        source_roi_idx,
                        source_indices,
                        sample_rate_hz,
                        resolve_sample_rate_hz(mdf),
                    )
                    censor_lines = (
                        online_motion_sample_lines(
                            int(mdf.header["linesPerCycle"]),  # type: ignore[attr-defined]
                            int(params["motion_samples_per_cycle"]),
                        )
                        if censor_source == "online"
                        else None
                    )
                    with_variance = params["variance_mode"] == "kernel"
                    started = time.perf_counter()
                    try:
                        stream = TraceStream(
                            mdf,
                            masks,
                            int(params["z_idx"]),
                            int(params["ch_idx"]),
                            int(params["trace_window_lines"]),
                            int(params["trace_expected_window_lines"]),
                            workers=workers,
                            header_lines=censor_lines,
                            variance=with_variance,
                            line_gain=params["trace_line_gain"] == "fit",
                        )
                    except Exception as exc:
                        raise _error(
                            "Voltage:ROIExtractionFailed",
                            f"Path{path_idx + 1} could not plan ROI extraction for {source_name}: {exc!r}",
                        ) from exc
                    last_needed = int(np.max(last_line[path_idx, source_trials]))
                    if last_needed > stream.total_lines:
                        raise _error(
                            "Voltage:TraceTooShort",
                            f"Path{path_idx + 1} trials of {source_name} reach line {last_needed}; "
                            f"the recording has {stream.total_lines}.",
                        )
                    print(
                        f"[voltage]   Extracting {n_rois} ROI(s) from {stream.num_cycles} cycle(s)...",
                        flush=True,
                    )
                    # One open handle with room for a chunk of every ROI, so each chunk is written once.
                    cache_bytes = max(
                        64 * 1024 * 1024,
                        2 * n_rois * int(params["h5_chunk_samples"]) * (8 if params["precision"] == "double" else 4),
                    )
                    write_seconds = 0.0
                    with h5py.File(output_path, "a", rdcc_nbytes=cache_bytes, rdcc_nslots=100_003) as handle:
                        gains = handle.require_group(f"{path_name}/frame_info/line_gain").create_dataset(
                            f"source_{source_idx + 1}", data=stream.line_gains().astype(np.float32)
                        )
                        gains.attrs["recording"] = str(source_name)
                        gains.attrs["cycles_used"] = int(stream.line_gain_cycles)
                        gains.attrs["meaning"] = (
                            "(ROI, line of the scan cycle): mean sample of the ROI's superpixels on that line "
                            "over their mean sample on all their lines; NaN where the ROI is not read. The "
                            "extraction uses these per superpixel (trace_line_gain = fit). cycles_used = 0: not "
                            "estimated (trace_line_gain = none, or fewer than 1000 cycles) and every visit "
                            "counts as 1."
                        )
                        dataset = handle[f"{path_name}/sources/temporal/raw_f"]
                        variance_dataset = (
                            handle[f"{path_name}/sources/temporal/var_factor"] if with_variance else None
                        )
                        blocks = stream.blocks()
                        while True:
                            try:
                                block_first_line, block, factor = next(blocks)
                            except StopIteration:
                                break
                            except Exception as exc:
                                raise _error(
                                    "Voltage:ROIExtractionFailed",
                                    f"Path{path_idx + 1} ROI extraction failed for {source_name}: {exc!r}",
                                ) from exc
                            write_started = time.perf_counter()
                            timing["raw_h5_writes"] += write_raw_block(
                                dataset,
                                block,
                                block_first_line,
                                source_trials,
                                first_line[path_idx],
                                last_line[path_idx],
                                trial_offsets,
                                trial_num_samples[path_idx],
                            )
                            if variance_dataset is not None:
                                timing["raw_h5_writes"] += write_raw_block(
                                    variance_dataset,
                                    factor,
                                    block_first_line,
                                    source_trials,
                                    first_line[path_idx],
                                    last_line[path_idx],
                                    trial_offsets,
                                    trial_num_samples[path_idx],
                                )
                            write_seconds += time.perf_counter() - write_started
                    timing["raw_write_s"] += write_seconds
                    timing["raw_trace_s"] += time.perf_counter() - started - write_seconds
                    if censor_lines is not None:
                        # Offsets were decoded from the blocks read above; no second pass over the files.
                        print("[voltage]   Applying online motion censoring...", flush=True)
                        motion = online_motion_record(
                            stream.x_offset_pix.reshape(-1),
                            stream.y_offset_pix.reshape(-1),
                            stream.z_offset_um.reshape(-1),
                            censor_lines,
                            stream.lines_per_cycle,
                            stream.num_cycles,
                            sample_rate_hz,
                        )
                        motion_mask, motion_info = compute_source_motion_mask(
                            mdf, params, sample_rate_hz, motion
                        )
                        write_motion_mask_slices(
                            output_path,
                            path_name,
                            motion_mask,
                            source_trials,
                            first_line[path_idx],
                            last_line[path_idx],
                            trial_offsets,
                            trial_num_samples[path_idx],
                        )
                        path_summary["motion"].append(
                            {
                                "source": source_name,
                                "fraction_censored": motion_info["fraction_censored"],
                                "scale_um": motion_info["scale_um"],
                                "threshold_um": motion_info["threshold_um"],
                                "num_cycles": motion_info["num_cycles"],
                                "lines_per_cycle": motion_info["lines_per_cycle"],
                            }
                        )
                        if float(motion_info["fraction_censored"]) > float(
                            params["motion_max_frac_censored"]
                        ):
                            warnings.warn(
                                f"Voltage:MotionCensorHigh: {100 * float(motion_info['fraction_censored']):.1f}% "
                                f"of {source_name} is motion-censored.",
                                RuntimeWarning,
                                stacklevel=2,
                            )
                    if censor_source in ("tracking_error", "rec_neg_err"):
                        print(f"[voltage]   Applying raster motion censoring ({censor_source})...", flush=True)
                        recording = Path(str(source_name).replace("\\", "/")).name
                        raster_mask, raster_missing, raster_info = raster_line_mask(
                            [
                                trial
                                for trial in registration
                                if trial["path"] == path_idx and trial["recording"] == recording
                            ],
                            stream.total_lines,
                            params,
                            censor_source,
                        )
                        censored = (
                            raster_mask | raster_missing
                            if params["motion_missing_qc"] == "censor"
                            else raster_mask
                        )
                        for name, lines_flagged in (("motion_censor", censored), ("motion_qc_missing", raster_missing)):
                            write_motion_mask_slices(
                                output_path,
                                path_name,
                                lines_flagged,
                                source_trials,
                                first_line[path_idx],
                                last_line[path_idx],
                                trial_offsets,
                                trial_num_samples[path_idx],
                                dataset_name=name,
                            )
                        write_raster_qc(output_path, path_name, source_idx, str(source_name), raster_info)
                        used = np.concatenate(
                            [
                                np.arange(int(first_line[path_idx, t]) - 1, int(last_line[path_idx, t]))
                                for t in source_trials
                            ]
                        )
                        path_summary["motion"].append(
                            {
                                "source": source_name,
                                "censor_source": censor_source,
                                "fraction_censored": float(censored[used].mean()) if used.size else 0.0,
                                "fraction_missing_qc": float(raster_missing[used].mean()) if used.size else 0.0,
                                "registration_trials": len(raster_info["trials"]),
                                "registration_trials_read": sum(t["read"] for t in raster_info["trials"]),
                            }
                        )
                        if path_summary["motion"][-1]["fraction_censored"] > float(
                            params["motion_max_frac_censored"]
                        ):
                            warnings.warn(
                                f"Voltage:MotionCensorHigh: "
                                f"{100 * path_summary['motion'][-1]['fraction_censored']:.1f}% of {source_name} is "
                                f"motion-censored ({100 * path_summary['motion'][-1]['fraction_missing_qc']:.1f}% "
                                f"has no raster QC).",
                                RuntimeWarning,
                                stacklevel=2,
                            )
                finally:
                    _close(mdf)
            print(
                f"[voltage] Path {path_idx + 1}/{n_paths}: computing F0 and dF/F for "
                f"{len(epoch_ids)} epoch(s)...",
                flush=True,
            )
            derived = transform_path_epochs(
                output_path,
                path_name,
                n_rois,
                analysis_epoch[path_idx],
                trial_offsets,
                trial_num_samples[path_idx],
                sample_rate_hz,
                params,
                epoch_ids,
            )
            timing["derived_read_s"] += derived["read_s"]
            timing["derived_compute_s"] += derived["compute_s"]
            timing["derived_write_s"] += derived["write_s"]
            timing["total_s"] = time.perf_counter() - path_started
            summary["timing"]["path"][path_idx] = timing
            path_summary["timing"] = timing
            print(
                f"[voltage] Path {path_idx + 1}/{n_paths} complete "
                f"in {timing['total_s']:.1f} s",
                flush=True,
            )
        summary["timing"]["total_s"] = time.perf_counter() - run_started
        if total_voltage_rois == 0:
            output_path.unlink(missing_ok=True)
            raise _error(
                "Voltage:NoVoltageROIs",
                "No Voltage ROIs were found on any imaging path; no fluorescence data were extracted.",
            )
        print(
            f"[voltage] Extraction complete: {total_voltage_rois} voltage ROI(s) "
            f"in {summary['timing']['total_s']:.1f} s",
            flush=True,
        )
        return summary
    except Exception as exc:
        cleanup_partial_output(output_path, exc)
        raise


__all__ = ["FORMAT_VERSION", "voltage"]
