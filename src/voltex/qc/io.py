"""Read-only access to voltage summaries with normalized array layouts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import h5py
import numpy as np


def find_voltage_summary(path: str | Path) -> Path:
    """Resolve one voltage experiment summary from a file or output folder."""

    candidate = Path(path).expanduser().resolve()
    if candidate.is_file():
        return candidate
    if not candidate.is_dir():
        raise FileNotFoundError(candidate)
    preferred = sorted(candidate.rglob("experiment_summary.h5"))
    legacy = sorted(candidate.rglob("VoltageSummary.h5"))
    matches = preferred or legacy or sorted(candidate.rglob("*.h5"))
    if len(matches) != 1:
        raise ValueError(
            f"Expected exactly one voltage summary below {candidate}, found {len(matches)}"
        )
    return matches[0]


class VoltageSummary:
    """Lazy, read-only view over one extracted voltage summary."""

    def __init__(self, path: str | Path) -> None:
        self.path = find_voltage_summary(path)
        self._handle: h5py.File | None = None

    def __enter__(self) -> VoltageSummary:
        self._handle = h5py.File(self.path, "r")
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @property
    def handle(self) -> h5py.File:
        if self._handle is None:
            raise RuntimeError("VoltageSummary must be used as a context manager")
        return self._handle

    def close(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None

    @property
    def paths(self) -> list[str]:
        names = [name for name in self.handle if name.startswith("Path")]
        return sorted(names, key=lambda value: int(value[4:]))

    def n_rois(self, path_name: str) -> int:
        dataset = self.handle[f"{path_name}/sources/spatial/source_roi_index"]
        count = int(np.prod(dataset.shape))
        if count <= 0:
            raise ValueError(f"Expected at least one ROI in {dataset.name}")
        return count

    def sample_rate_hz(self, path_name: str) -> float:
        value = np.asarray(self.handle[f"{path_name}/sample_rate_hz"][()]).reshape(-1)
        rate = float(value[0])
        if not np.isfinite(rate) or rate <= 0:
            raise ValueError(f"Expected a positive finite sample rate for {path_name}, got {rate}")
        return rate

    def trial_lengths(self, path_name: str) -> np.ndarray:
        dataset = self.handle[f"{path_name}/frame_info/trial_num_frames"]
        lengths = np.asarray(dataset[()], dtype=np.int64).reshape(-1)
        if lengths.size == 0 or np.any(lengths <= 0):
            raise ValueError(f"Expected positive trial lengths in {dataset.name}, got {lengths.tolist()}")
        return lengths

    def trial_epochs(self, path_name: str) -> np.ndarray:
        location = f"{path_name}/frame_info/trial_epoch"
        expected = self.trial_lengths(path_name).size
        if location not in self.handle:
            return np.ones(expected, dtype=np.int64)
        epochs = np.asarray(self.handle[location][()], dtype=np.int64).reshape(-1)
        if epochs.size != expected:
            raise ValueError(f"Expected {expected} trial epochs in /{location}, got {epochs.size}")
        return epochs

    def trial_slices(self, path_name: str) -> list[slice]:
        lengths = self.trial_lengths(path_name)
        stops = np.cumsum(lengths)
        starts = np.concatenate(([0], stops[:-1]))
        return [slice(int(start), int(stop)) for start, stop in zip(starts, stops, strict=True)]

    def motion_censor(self, path_name: str) -> np.ndarray:
        location = f"{path_name}/frame_info/motion_censor"
        total = int(self.trial_lengths(path_name).sum())
        if location not in self.handle:
            return np.zeros(total, dtype=bool)
        motion = np.asarray(self.handle[location][()], dtype=bool).reshape(-1)
        if motion.size != total:
            raise ValueError(f"Expected motion_censor length {total} in /{location}, got {motion.size}")
        return motion

    def has_motion_censor(self, path_name: str) -> bool:
        return f"{path_name}/frame_info/motion_censor" in self.handle

    @property
    def format_version(self) -> str:
        if "format_version" not in self.handle:
            return ""
        value = np.asarray(self.handle["format_version"][()]).reshape(-1)[0]
        return value.decode("utf-8") if isinstance(value, bytes) else str(value)

    def source_roi_indices(self, path_name: str) -> np.ndarray:
        location = f"{path_name}/sources/spatial/source_roi_index"
        values = np.asarray(self.handle[location][()], dtype=np.int64).reshape(-1)
        if values.size != self.n_rois(path_name):
            raise ValueError(f"Unexpected source ROI index count in /{location}: {values.size}")
        return values

    def roi_pixel_counts(self, path_name: str) -> np.ndarray:
        location = f"{path_name}/sources/spatial/roi_pixel_count"
        values = np.asarray(self.handle[location][()], dtype=np.int64).reshape(-1)
        expected = self.n_rois(path_name)
        if values.size != expected:
            raise ValueError(f"Expected {expected} ROI pixel counts in /{location}, got {values.size}")
        return values

    def trace(self, path_name: str, signal: str, roi_index: int) -> np.ndarray:
        dataset = self.handle[f"{path_name}/sources/temporal/{signal}"]
        n_rois = self.n_rois(path_name)
        n_samples = int(self.trial_lengths(path_name).sum())
        if not 0 <= roi_index < n_rois:
            raise IndexError(f"ROI index {roi_index} is outside [0, {n_rois})")
        shape = tuple(int(value) for value in dataset.shape)
        if len(shape) != 3:
            raise ValueError(f"Expected a 3-D temporal dataset, got {dataset.name} {shape}")
        roi_major = shape == (n_rois, 1, n_samples)
        time_major = shape == (n_samples, 1, n_rois)
        if roi_major and time_major:
            raise ValueError(f"Ambiguous temporal axes for {dataset.name} {shape}")
        if roi_major:
            return np.asarray(dataset[roi_index, 0, :], dtype=np.float64)
        if time_major:
            return np.asarray(dataset[:, 0, roi_index], dtype=np.float64)
        raise ValueError(
            f"Expected {dataset.name} shape {(n_rois, 1, n_samples)} or "
            f"{(n_samples, 1, n_rois)}, got {shape}"
        )

    def profiles(self, path_name: str) -> np.ndarray:
        dataset = self.handle[f"{path_name}/sources/spatial/profiles"]
        values = np.asarray(dataset[()])
        n_rois = self.n_rois(path_name)
        if values.ndim != 4:
            raise ValueError(f"Expected 4-D ROI profiles, got {values.shape}")
        if values.shape[0] == n_rois and values.shape[1] == 1:
            return values[:, 0, :, :]
        if values.shape[-1] == n_rois and values.shape[2] == 1:
            return np.moveaxis(values[:, :, 0, :], -1, 0)
        raise ValueError(f"Cannot infer ROI profile axes for {values.shape}")

    def parameter(self, name: str, default: Any = None) -> Any:
        location = f"params/{name}"
        if location not in self.handle:
            return default
        value = np.asarray(self.handle[location][()])
        if value.size == 0:
            return default
        item = value.reshape(-1)[0]
        return item.decode("utf-8") if isinstance(item, bytes) else item.item() if hasattr(item, "item") else item


__all__ = ["VoltageSummary", "find_voltage_summary"]