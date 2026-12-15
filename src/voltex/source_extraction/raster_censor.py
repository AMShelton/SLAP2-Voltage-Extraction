"""Motion censoring from a GIAnT registration of the raster ROIs.

GIAnT (MATLAB ``MultiRoiRegistration``, GIAnT-Python ``giant register``, or
:func:`voltex.registration.register_raster_rois`) writes one
``*_ALIGNMENTDATA.h5`` per trial and path. Two rules read it:

``tracking_error``
    ``motionDSr``/``motionDSc`` are where each registered frame sits relative
    to its template, in pixels. The frames are in the coordinates of the DMD
    pattern, which the online correction moves, so this is the motion the
    online correction did *not* follow. A frame farther than a threshold from
    the trial's median position is censored. It does not depend on brightness,
    so it is the rule for an indicator that dims with depolarization.

``rec_neg_err``
    ``recNegErr`` is how much dimmer than its template a frame is; the rule is
    GIAnT's ``discard_frames``. For an indicator that brightens with
    depolarization a dim frame is not activity.

Nothing is registered here.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import h5py
import numpy as np

from ..exceptions import Slap2VoltageError
from ..io import load_struct_from_h5

REGISTRATION_FOLDER = "raster_registration"
"""Where ``voltex.registration.register_raster_rois`` puts a registration, beside the trial table."""


def _medfilt1_zeropad(values: np.ndarray, window: int) -> np.ndarray:
    """MATLAB ``medfilt1(x, n)``: zeros beyond both ends; even ``n`` uses ``x(k-n/2 : k+n/2-1)``."""
    lo = window // 2 if window % 2 == 0 else (window - 1) // 2
    padded = np.concatenate([np.zeros(lo), values, np.zeros(window - 1 - lo)])
    return np.median(np.lib.stride_tricks.sliding_window_view(padded, window), axis=1)


def _matlab_prctile(values: np.ndarray, percent: float) -> float:
    """MATLAB ``prctile``: sorted finite values sit at 100 * (i - 0.5) / n, linear in between."""
    ordered = np.sort(values[np.isfinite(values)])
    if not ordered.size:
        return float("nan")
    rank = percent / 100 * ordered.size + 0.5
    if rank <= 1:
        return float(ordered[0])
    if rank >= ordered.size:
        return float(ordered[-1])
    below = int(math.floor(rank))
    return float(ordered[below - 1] + (rank - below) * (ordered[below] - ordered[below - 1]))


def _dilate(flags: np.ndarray, window: int) -> np.ndarray:
    half = window // 2
    padded = np.concatenate([np.zeros(half, bool), flags, np.zeros(half, bool)])
    return np.lib.stride_tricks.sliding_window_view(padded, window).any(axis=1)


def _erode(flags: np.ndarray, window: int) -> np.ndarray:
    half = window // 2
    padded = np.concatenate([np.ones(half, bool), flags, np.ones(half, bool)])
    return np.lib.stride_tricks.sliding_window_view(padded, window).all(axis=1)


def discard_frames(
    rec_neg_err: Any,
    align_hz: float,
    motion_thresh: float = 2.0,
    discard_initial_s: float = 0.0,
    *,
    median_window_s: float = 4.0,
    pad_s: float = 0.025,
    scale_floor: float = 0.005,
) -> tuple[np.ndarray, np.ndarray]:
    """GIAnT's motion discards of one trial; returns ``(discard, normalized)`` per frame.

    recNegErr minus its ``median_window_s`` median, divided by the larger of the magnitude of its
    5th percentile and ``scale_floor``; frames above ``motion_thresh``, widened by ``pad_s`` on
    both sides where still above half the threshold, then closed; plus the first
    ``discard_initial_s``. ``normalized`` is NaN where recNegErr or its median is NaN: such
    frames are never discarded by this rule, so the caller has to treat them as unknown.
    """
    values = np.asarray(rec_neg_err, dtype=np.float64).ravel()
    if not values.size:
        return np.zeros(0, bool), np.zeros(0)
    window = max(1, math.floor(median_window_s * align_hz + 0.5))
    deviation = values - _medfilt1_zeropad(values, window)
    lower_tail = _matlab_prctile(deviation, 5)
    scale = max(scale_floor, -lower_tail) if math.isfinite(lower_tail) else scale_floor
    normalized = deviation / scale
    with np.errstate(invalid="ignore"):
        above, above_half = normalized > motion_thresh, normalized > motion_thresh / 2
    span = 2 * math.ceil(pad_s * align_hz) + 1
    discard = _erode(_dilate(_dilate(above, span) & above_half, span), span)
    discard[: math.ceil(discard_initial_s * align_hz)] = True
    return discard, normalized


def tracking_error(motion_row: Any, motion_col: Any) -> np.ndarray:
    """Lateral distance (pixels) of every frame from the trial's median position."""
    row = np.asarray(motion_row, dtype=np.float64).ravel()
    col = np.asarray(motion_col, dtype=np.float64).ravel()
    if not row.size or np.isnan(row).all() or np.isnan(col).all():
        return np.full(row.size, np.nan)
    return np.hypot(row - np.nanmedian(row), col - np.nanmedian(col))


def _text(value: object) -> str:
    item = np.asarray(value, dtype=object).ravel()
    item = item[0] if item.size else ""
    return item.decode() if isinstance(item, bytes) else str(item)


def read_registration(trial_table: str | Path) -> list[dict[str, object]]:
    """Trials of a GIAnT registration: path, recording, line range and alignment file of each.

    ``trial_table`` lists the registration itself (``motion_correction/fn_adata``), or has a
    ``raster_registration`` folder beside it whose trial table does.
    """
    path = Path(trial_table)
    if path.is_dir():
        path = path / "trial_table.h5"
    if not path.is_file():
        raise Slap2VoltageError(
            "Voltage:RasterRegistrationNotFound", f"No registration trial table at {path}."
        )
    table = load_struct_from_h5(path)
    registration = table.get("motion_correction")
    own = path.parent / REGISTRATION_FOLDER / "trial_table.h5"
    if not isinstance(registration, Mapping) and own.is_file() and own != path:
        return read_registration(own)
    if not isinstance(registration, Mapping) or "fn_adata" not in registration:
        raise Slap2VoltageError(
            "Voltage:RasterRegistrationNotFound",
            f"{path} has no motion_correction/fn_adata: the raster ROIs are not registered. Register "
            "them with voltex.registration.register_raster_rois (or process_voltage, which does it), "
            "or name a GIAnT registration in motion_raster_registration.",
        )
    info = table["slap2_info"]
    filenames = np.asarray(table["filename"], dtype=object)
    files = np.asarray(registration["fn_adata"], dtype=object).reshape(filenames.shape)
    first = np.rint(np.asarray(info["first_line"], dtype=np.float64)).reshape(filenames.shape)
    last = np.rint(np.asarray(info["last_line"], dtype=np.float64)).reshape(filenames.shape)
    failed = np.asarray(
        registration.get("registration_failed", np.zeros(filenames.shape)), dtype=np.float64
    ).reshape(filenames.shape)
    folders = [path.parent / "motion_correction", path.parent]
    saved = _text(table.get("savedr", ""))
    if saved:
        folders += [Path(saved) / "motion_correction", Path(saved)]
    trials = []
    for path_index in range(filenames.shape[0]):
        for trial_index in range(filenames.shape[1]):
            name = _text(files[path_index, trial_index])
            recording = _text(filenames[path_index, trial_index])
            if not recording:
                continue
            candidates = [Path(name)] + [folder / Path(name).name for folder in folders] if name else []
            trials.append(
                {
                    "path": path_index,
                    "trial": trial_index,
                    "recording": Path(recording.replace("\\", "/")).name,
                    "first_line": int(first[path_index, trial_index]),
                    "last_line": int(last[path_index, trial_index]),
                    "registration_failed": bool(failed[path_index, trial_index]),
                    "alignment_file": next((str(c) for c in candidates if c.is_file()), ""),
                    "alignment_name": Path(name).name,
                }
            )
    return trials


def _read_alignment(filename: str) -> dict[str, Any]:
    """Frame centres, alignHz and the per-frame series; a series the file lacks is all NaN."""
    with h5py.File(filename, "r") as handle:
        centres = np.asarray(handle["DSframes"][()], dtype=np.float64).ravel()
        if not centres.size:
            raise ValueError("DSframes is empty")
        out: dict[str, Any] = {
            "centres": centres,
            "align_hz": float(np.asarray(handle["alignHz"][()]).ravel()[0]),
        }
        for key, name in (("rec_neg_err", "recNegErr"), ("motion_row", "motionDSr"), ("motion_col", "motionDSc")):
            values = (
                np.asarray(handle[name][()], dtype=np.float64).ravel()
                if name in handle
                else np.full(centres.size, np.nan)
            )
            if values.size != centres.size:
                raise ValueError(f"{name} and DSframes differ in length")
            out[key] = values
    return out


def raster_line_mask(
    trials: Sequence[Mapping[str, object]],
    total_lines: int,
    params: Mapping[str, object],
    rule: str,
) -> tuple[np.ndarray, np.ndarray, dict[str, object]]:
    """Censor mask and missing-QC mask for every line of one recording of one path.

    ``trials`` are the registration's trials of that recording (see :func:`read_registration`);
    ``rule`` is ``"tracking_error"`` or ``"rec_neg_err"``. Each line takes the verdict of the
    frame whose centre (``DSframes``, one-based line) is nearest. A line is *missing* when no
    registered trial covers it, its alignment file cannot be read, it lies more than one frame
    spacing from any frame centre, or the rule's value for its frame is NaN. Missing is reported
    apart from the mask and is never counted as passed. Both rules' values are returned for every
    frame, whichever rule decides, so the other can be applied later without the raw data.
    """
    if rule not in ("tracking_error", "rec_neg_err"):
        raise ValueError(f"unknown raster censoring rule {rule!r}")
    mask = np.zeros(total_lines, dtype=bool)
    missing = np.ones(total_lines, dtype=bool)
    names = ("line", "rec_neg_err", "normalized", "motion_row", "motion_col", "tracking_error_px", "discard", "trial")
    frames: dict[str, list[np.ndarray]] = {name: [] for name in names}
    summary = []
    for trial in trials:
        first = max(1, int(trial["first_line"]))
        last = min(total_lines, int(trial["last_line"]))
        entry = {
            "trial": int(trial["trial"]),
            "alignment_name": str(trial["alignment_name"]),
            "registration_failed": bool(trial["registration_failed"]),
            "read": False,
            "frames": 0,
        }
        summary.append(entry)
        if last < first or not trial["alignment_file"]:
            continue
        try:
            data = _read_alignment(str(trial["alignment_file"]))
        except (OSError, KeyError, ValueError):
            continue
        centres, align_hz = data["centres"], data["align_hz"]
        by_brightness, normalized = discard_frames(
            data["rec_neg_err"],
            align_hz,
            float(params["motion_rec_neg_err_thresh"]),
            float(params["motion_discard_initial_s"]),
            median_window_s=float(params["motion_median_window_s"]),
            pad_s=float(params["motion_pad_s"]),
            scale_floor=float(params["motion_raster_scale_floor"]),
        )
        distance = tracking_error(data["motion_row"], data["motion_col"])
        if rule == "tracking_error":
            value = distance
            with np.errstate(invalid="ignore"):
                discard = distance > float(params["motion_tracking_thresh_px"])
            discard[: math.ceil(float(params["motion_discard_initial_s"]) * align_hz)] = True
        else:
            value, discard = normalized, by_brightness
        lines = np.arange(first, last + 1, dtype=np.float64)
        nearest = np.clip(np.searchsorted((centres[:-1] + centres[1:]) / 2, lines), 0, centres.size - 1)
        spacing = float(np.median(np.diff(centres))) if centres.size > 1 else np.inf
        uncovered = np.abs(lines - centres[nearest]) > spacing
        mask[first - 1 : last] = discard[nearest] & ~uncovered
        missing[first - 1 : last] = ~np.isfinite(value[nearest]) | uncovered
        entry.update(read=True, frames=int(centres.size), align_hz=align_hz)
        for name, values in (
            ("line", centres),
            ("rec_neg_err", data["rec_neg_err"]),
            ("normalized", normalized),
            ("motion_row", data["motion_row"]),
            ("motion_col", data["motion_col"]),
            ("tracking_error_px", distance),
            ("discard", discard.astype(np.float64)),
            ("trial", np.full(centres.size, int(trial["trial"]), dtype=np.float64)),
        ):
            frames[name].append(values)
    metrics: dict[str, object] = {
        name: (np.concatenate(parts) if parts else np.zeros(0)) for name, parts in frames.items()
    }
    metrics["rule"] = rule
    metrics["threshold"] = float(
        params["motion_tracking_thresh_px" if rule == "tracking_error" else "motion_rec_neg_err_thresh"]
    )
    metrics["trials"] = summary
    metrics["fraction_censored"] = float(mask.mean()) if total_lines else 0.0
    metrics["fraction_missing"] = float(missing.mean()) if total_lines else 0.0
    return mask, missing, metrics


__all__ = ["REGISTRATION_FOLDER", "discard_frames", "raster_line_mask", "read_registration", "tracking_error"]
