"""Raster registration entry point: the table it hands to GIAnT, and where the result is found."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from voltex.exceptions import Slap2VoltageError
from voltex.io import load_struct_from_h5, save_struct_to_h5
import voltex.registration as registration_module
from voltex.registration import register_raster_rois
from voltex.source_extraction.raster_censor import read_registration


def session(folder: Path, datadr: str) -> Path:
    """A session whose recording sits in dynamic_data; the table's own data folder is ``datadr``."""
    (folder / "dynamic_data").mkdir(parents=True)
    (folder / "dynamic_data" / "rec.dat").write_bytes(b"\0" * 8)
    table = {
        "datadr": datadr,
        "savedr": "Z:/somewhere/else",
        "filename": np.asarray(["rec.dat"], dtype=object).reshape(1, 1),
        "epoch": np.ones((1, 1)),
        "slap2_info": {"first_line": np.ones((1, 1)), "last_line": np.full((1, 1), 400.0)},
        "motion_correction": {"fn_adata": np.asarray(["old.h5"], dtype=object).reshape(1, 1)},
    }
    save_struct_to_h5(table, folder / "trial_table.h5")
    return folder / "trial_table.h5"


@pytest.fixture
def giant(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """Stand-in for the registration that records the call and lists one alignment file."""
    calls: dict[str, object] = {}

    def register_multiroi(trial_table, params=None, *, execution=None, stats=True):
        table = dict(load_struct_from_h5(trial_table))
        calls.update(table=dict(table), params=params, execution=execution, stats=stats)
        table.pop("row_major", None)
        table["motion_correction"] = {
            "fn_adata": np.asarray(["E1T1DMD1_ALIGNMENTDATA.h5"], dtype=object).reshape(1, 1),
            "registration_failed": np.zeros((1, 1)),
        }
        Path(trial_table).unlink()
        save_struct_to_h5(table, trial_table)
        return {"registration_failed": np.zeros((1, 1), dtype=bool)}

    monkeypatch.setattr(
        registration_module, "_giant_registration", lambda: (register_multiroi, lambda **kwargs: kwargs)
    )
    return calls


def test_registration_runs_on_a_copy_that_points_at_the_data(tmp_path: Path, giant) -> None:
    source = session(tmp_path / "s", datadr="Z:/moved/away/dynamic_data")
    before = source.read_bytes()

    target = register_raster_rois(source, params={"align_hz": 80}, device="cpu", max_workers=2)

    assert target == tmp_path / "s" / "raster_registration" / "trial_table.h5"
    assert source.read_bytes() == before  # the session's own table is not touched
    handed = giant["table"]
    assert Path(str(np.asarray(handed["datadr"], dtype=object).ravel()[0])) == tmp_path / "s" / "dynamic_data"
    assert Path(str(np.asarray(handed["savedr"], dtype=object).ravel()[0])) == target.parent
    assert "motion_correction" not in handed  # an older registration is not carried over
    assert giant["params"] == {"align_hz": 80}
    assert giant["execution"] == {"device": "cpu", "max_workers": 2} and giant["stats"] is False


def test_voltage_finds_a_registration_made_beside_the_trial_table(tmp_path: Path, giant) -> None:
    source = session(tmp_path / "s", datadr="")
    with pytest.raises(Slap2VoltageError):
        read_registration(tmp_path / "missing")
    register_raster_rois(source)

    trials = read_registration(source.parent / "raster_registration")
    assert [t["alignment_name"] for t in trials] == ["E1T1DMD1_ALIGNMENTDATA.h5"]


def test_recordings_that_cannot_be_found_are_an_error(tmp_path: Path, giant) -> None:
    source = session(tmp_path / "s", datadr="")
    (tmp_path / "s" / "dynamic_data" / "rec.dat").rename(tmp_path / "rec.dat")

    with pytest.raises(Slap2VoltageError) as caught:
        register_raster_rois(source)
    assert caught.value.code == "Registration:MissingDataDir"
    assert register_raster_rois(source, data_dir=tmp_path).is_file()


def test_a_registration_that_cannot_load_says_what_it_needs(tmp_path: Path, monkeypatch) -> None:
    def unavailable():
        raise ImportError("No module named 'torch'")

    monkeypatch.setattr(registration_module, "_giant_registration", unavailable)
    source = session(tmp_path / "s", datadr="")

    with pytest.raises(Slap2VoltageError) as caught:
        register_raster_rois(source)
    assert caught.value.code == "Registration:DependencyMissing"


def test_the_built_in_registration_is_giants() -> None:
    pytest.importorskip("torch")
    register_multiroi, execution_options = registration_module._giant_registration()
    from voltex._giant.models.params import MultiRoiRegistrationParams

    assert register_multiroi.__module__ == "voltex._giant.pipeline.register"
    assert MultiRoiRegistrationParams().compensate_online is True
    assert execution_options(device="cpu", max_workers=1).device == "cpu"
