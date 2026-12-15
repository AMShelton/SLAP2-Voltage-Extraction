"""Raster (recNegErr) motion censoring: GIAnT's discard rule and its mapping to lines."""

from __future__ import annotations

from pathlib import Path

import h5py
import numpy as np
import pytest

from voltex.exceptions import Slap2VoltageError
from voltex.io import save_struct_to_h5
from voltex.source_extraction.raster_censor import discard_frames, raster_line_mask, read_registration

PARAMS = {
    "motion_thresh": 2.5,
    "motion_discard_initial_s": 0.0,
    "motion_median_window_s": 0.05,
    "motion_pad_s": 0.025,
    "motion_raster_scale_floor": 0.005,
}


def series(seed: int, n: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    x = 0.02 + 0.002 * rng.standard_normal(n)
    x[100:105] += 0.05
    x[400:402] += 0.03
    x[650] += 0.012
    x[n - 3 :] += 0.04
    return x


def runs(flags: np.ndarray) -> list[list[int]]:
    edges = np.flatnonzero(np.diff(np.concatenate(([0], flags.astype(int), [0]))))
    return edges.reshape(-1, 2).tolist()


@pytest.mark.parametrize(
    ("seed", "n", "align_hz", "thresh", "initial_s", "expected"),
    [
        # Expected runs are GIAnT-Python's discard_frames (0c178c1) on the same input.
        (3, 800, 80.0, 2.5, 0.0, [[0, 1], [100, 105], [400, 402], [797, 800]]),
        (5, 700, 50.0, 2.0, 0.1, [[0, 5], [100, 105], [400, 402], [650, 651], [697, 700]]),
    ],
)
def test_discard_frames_matches_giant(seed, n, align_hz, thresh, initial_s, expected) -> None:
    discard, normalized = discard_frames(series(seed, n), align_hz, thresh, initial_s)

    assert runs(discard) == expected
    assert normalized.shape == discard.shape and np.isfinite(normalized).all()


def test_nan_frames_are_unknown_not_passed() -> None:
    values = series(3, 800)
    values[300] = np.nan
    values[100:105] += 0.2

    discard, normalized = discard_frames(values, 80.0, 2.5, median_window_s=1.0)

    # The NaN also makes the median of every window that holds it NaN (as in GIAnT).
    assert np.isnan(normalized[261:341]).all() and np.isfinite(normalized[[259, 342]]).all()
    assert not discard[261:341].any()
    assert discard[100:105].all()


def write_alignment(path: Path, centres: np.ndarray, values: np.ndarray, align_hz: float = 100.0) -> None:
    path.parent.mkdir(exist_ok=True)
    with h5py.File(path, "w") as handle:
        handle["recNegErr"] = values.reshape(1, -1)
        handle["DSframes"] = centres.astype(np.float64).reshape(1, -1)
        handle["alignHz"] = np.asarray([[align_hz]])


def registration_table(folder: Path, names: list[str], bounds: list[tuple[int, int]]) -> Path:
    n = len(names)
    table = {
        "datadr": str(folder),
        "savedr": str(folder),
        "filename": np.asarray(["rec.dat"] * n, dtype=object).reshape(1, n),
        "epoch": np.ones((1, n)),
        "slap2_info": {
            "first_line": np.asarray([b[0] for b in bounds], dtype=np.float64).reshape(1, n),
            "last_line": np.asarray([b[1] for b in bounds], dtype=np.float64).reshape(1, n),
        },
        "motion_correction": {
            "fn_adata": np.asarray(names, dtype=object).reshape(1, n),
            "registration_failed": np.zeros((1, n)),
        },
    }
    path = folder / "trial_table.h5"
    save_struct_to_h5(table, path)
    return path


def test_lines_take_their_nearest_frame_and_gaps_are_missing(tmp_path: Path) -> None:
    centres = np.arange(5, 400, 10)  # frame every 10 lines over lines 1..400
    values = np.full(centres.size, 0.02)
    values[20:22] = 0.3  # frames centred on lines 205 and 215
    values[30] = np.nan  # frame centred on line 305
    write_alignment(tmp_path / "motion_correction" / "T1_ALIGNMENTDATA.h5", centres, values)
    table = registration_table(
        tmp_path, ["T1_ALIGNMENTDATA.h5", "T2_ALIGNMENTDATA.h5"], [(1, 400), (401, 600)]
    )

    trials = read_registration(table)
    mask, missing, info = raster_line_mask(trials, 700, PARAMS)

    assert [t["alignment_file"] != "" for t in trials] == [True, False]
    assert np.flatnonzero(mask).tolist() == list(range(200, 220))  # lines 201..220
    # Unknown: the frames whose 5-frame median window holds the NaN (frames 28..32, lines 281..330),
    # the trial whose file is absent, and the lines no trial covers.
    assert np.flatnonzero(missing).tolist() == list(range(280, 330)) + list(range(400, 700))
    assert not (mask & missing).any()
    assert info["discard"].sum() == 2 and info["line"].size == centres.size
    assert [t["read"] for t in info["trials"]] == [True, False]


def test_a_table_without_a_registration_is_an_error(tmp_path: Path) -> None:
    save_struct_to_h5(
        {
            "datadr": str(tmp_path),
            "filename": np.asarray(["rec.dat"], dtype=object).reshape(1, 1),
            "epoch": np.ones((1, 1)),
            "slap2_info": {"first_line": np.ones((1, 1)), "last_line": np.full((1, 1), 10.0)},
        },
        tmp_path / "trial_table.h5",
    )

    with pytest.raises(Slap2VoltageError, match="RasterRegistrationNotFound"):
        read_registration(tmp_path)
