from __future__ import annotations

import contextlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import h5py
import numpy as np
import pytest

voltage_module = pytest.importorskip("voltex.voltage")
hdf5_module = pytest.importorskip("voltex.io")
voltage = voltage_module.voltage
FORMAT_VERSION = voltage_module.FORMAT_VERSION
save_struct_to_h5 = hdf5_module.save_struct_to_h5


@dataclass
class DataFile:
    filename: str
    fastZs: np.ndarray
    zPixelReplacementMaps: list[np.ndarray]


class FakeMultiDataFiles:
    """Faithful tiny SLAP2 reader double selected from the requested DAT path."""

    def __init__(self, filename: str | Path) -> None:
        path = Path(filename)
        if not path.is_file():
            raise FileNotFoundError(f"Fake raw data file does not exist: {path}")
        roi = type(
            "ROI",
            (),
            {
                "mask": np.asarray([[True, False], [False, False]], dtype=bool),
                # Deliberately not "Integrate": classification uses parse-plan membership.
                "imageMode": "test-double",
            },
        )()
        acquisition = type(
            "AcquisitionContainer",
            (),
            {
                "ROIs": [roi],
                "ParsePlan": {"lineRateHz": 1000, "zs": np.asarray([12.5])},
            },
        )()
        self.metaData = type(
            "MetaData",
            (),
            {
                "dmdPixelsPerRow": 2,
                "dmdPixelsPerColumn": 2,
                "samplesPerLine": 1,
                "channelsSave": 1,
                "linePeriod_s": 0.001,
                "AcquisitionContainer": acquisition,
            },
        )()
        self.header = {
            "dmdPixelsPerRow": 2,
            "dmdPixelsPerColumn": 2,
            "bytesPerCycle": 16,
            "firstCycleOffsetBytes": 0,
            "linesPerCycle": 8,
        }
        self.lineSuperPixelIDs = [np.asarray([5], dtype=np.uint32) for _ in range(8)]
        # slap2_utils convention: one-based plane number of each line, 0 for none.
        self.lineFastZIdxs = np.ones(8, dtype=np.int64)
        # Public positions use the established one-based int16 sample contract.
        self.lineDataStartIdxs = np.arange(1, 9, dtype=np.int64)
        replacement = 1 if "no_voltage" in path.name.lower() else 5
        self.hDataFiles = [
            DataFile(
                str(path),
                np.asarray([12.5], dtype=np.float64),
                [np.asarray([[0], [replacement]], dtype=np.uint32)],
            )
        ]

    def close(self) -> None:
        pass

    def __enter__(self) -> FakeMultiDataFiles:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


@pytest.mark.parametrize(
    ("fast_zs", "z_idx", "expected"),
    [
        ([12.5], 0, 12.5),
        # slap2_utils lists a placeholder before the planes of old-format metadata.
        ([-10203, -65.125], 0, -65.125),
        ([-10203, 229.0, 231.0], 1, 231.0),
    ],
)
def test_resolve_z_depth_skips_the_reader_placeholder(
    fast_zs: list[float], z_idx: int, expected: float
) -> None:
    reader = type("Reader", (), {"hDataFiles": [DataFile("a.dat", np.asarray(fast_zs), [])]})()

    assert voltage_module.resolve_z_depth(reader, z_idx) == expected


def params(output_dir: Path, **overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "output_dir": str(output_dir),
        "output_filename": "result.h5",
        "overwrite": False,
        "use_parallel": False,
        "precision": "single",
        "indicator_name": "test",
        "polarity": 1,
        "f0_method": "static",
        "f0_percentile": 50,
        "h5_chunk_samples": 16,
        "h5_deflate": 0,
    }
    values.update(overrides)
    return values


def write_trial_table(
    work_dir: Path,
    filename: str | list[str],
    first_line: int | list[int],
    last_line: int | list[int],
) -> Path:
    filenames = [filename] if isinstance(filename, str) else filename
    first_lines = [first_line] if isinstance(first_line, int) else first_line
    last_lines = [last_line] if isinstance(last_line, int) else last_line
    table = {
        "datadr": str(work_dir),
        "filename": np.asarray(filenames, dtype=object).reshape(1, -1),
        "epoch": np.ones((1, len(filenames)), dtype=np.int32),
        "slap2_info": {
            "first_line": np.asarray(first_lines, dtype=np.int64).reshape(1, -1),
            "last_line": np.asarray(last_lines, dtype=np.int64).reshape(1, -1),
            "line_range_convention": "inclusive",
        },
    }
    path = work_dir / "trial_table.h5"
    save_struct_to_h5(table, path)
    return path


def assert_error_code(exc: BaseException, expected: str) -> None:
    assert getattr(exc, "code", None) == expected or expected in str(exc)


def scalar(group: h5py.File, path: str) -> Any:
    value = group[path][()]
    return value.item() if isinstance(value, np.ndarray) and value.size == 1 else value


def text(group: h5py.File, path: str) -> str:
    value = scalar(group, path)
    if isinstance(value, bytes):
        return value.decode("utf-8")
    if isinstance(value, np.ndarray):
        return "".join(chr(int(item)) for item in value.ravel(order="F"))
    return str(value)


@pytest.fixture(autouse=True)
def install_fake_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(voltage_module, "MultiDataFiles", FakeMultiDataFiles, raising=False)


class TestVoltage:
    def test_uses_default_experiment_summary_path(
        self, tmp_path: Path, write_int16
    ) -> None:
        work_dir = tmp_path / "work"
        work_dir.mkdir()
        trial_table_path = write_trial_table(work_dir, "source.dat", 1, 4)
        write_int16(str(work_dir / "source.dat"), np.arange(20, 36, dtype=np.int16))
        extraction_params = params(work_dir)
        extraction_params.pop("output_dir")
        extraction_params.pop("output_filename")

        summary = voltage(trial_table_path, extraction_params)

        assert Path(summary["output_path"]) == (
            work_dir / "source_extraction" / "experiment_summary.h5"
        )

    def test_extracts_single_roi_and_writes_public_contract(
        self, tmp_path: Path, write_int16
    ) -> None:
        work_dir = tmp_path / "work"
        output_dir = tmp_path / "output"
        work_dir.mkdir()
        output_dir.mkdir()
        trial_table_path = write_trial_table(work_dir, "source.dat", 1, 8)
        write_int16(str(work_dir / "source.dat"), np.arange(100, 132, dtype=np.int16))

        summary = voltage(trial_table_path, params(output_dir))

        output_path = output_dir / "result.h5"
        assert Path(summary["trial_table_path"]) == trial_table_path
        assert Path(summary["output_path"]) == output_path
        assert summary["n_paths"] == 1
        assert summary["n_trials"] == 1
        path_summary = summary["path"][0]
        assert path_summary["n_acquisition_rois"] == 1
        assert path_summary["n_rois"] == 1
        np.testing.assert_array_equal(path_summary["source_roi_idx"], [0])
        assert path_summary["sample_rate_hz"] == 1000
        assert path_summary["total_samples"] == 8
        np.testing.assert_array_equal(path_summary["trial_num_samples"], [8])
        np.testing.assert_array_equal(path_summary["trial_epoch"], [1])
        np.testing.assert_array_equal(path_summary["epoch_ids"], [1])
        assert output_path.is_file()

        with h5py.File(output_path, "r") as handle:
            assert text(handle, "/format_version") == "0.2.5"
            assert FORMAT_VERSION == "0.2.5"
            assert scalar(handle, "/polarity") == 1
            assert scalar(handle, "/params/polarity") == 1
            assert "/params/indicator_direction" not in handle
            assert scalar(handle, "/Path1/sample_rate_hz") == 1000
            np.testing.assert_array_equal(handle["/Path1/frame_info/trial_num_frames"][...].ravel(), [8])
            np.testing.assert_array_equal(handle["/Path1/frame_info/frame_line_idxs"][...].ravel(), np.arange(1, 9))
            np.testing.assert_array_equal(handle["/Path1/frame_info/sample_epoch"][...].ravel(), np.ones(8))
            np.testing.assert_array_equal(handle["/Path1/sources/spatial/source_roi_index"][...].ravel(), [1])
            np.testing.assert_array_equal(handle["/Path1/sources/spatial/roi_pixel_count"][...].ravel(), [1])
            raw = handle["/Path1/sources/temporal/raw_f"][...]
            f0 = handle["/Path1/sources/temporal/f0"][...]
            dff = handle["/Path1/sources/temporal/dff"][...]
            assert raw.dtype == np.float32
            # (n_rois, 1, n_samples) stored column-major: time is the first h5py axis.
            assert raw.shape == f0.shape == dff.shape == (8, 1, 1)
            assert handle["/Path1/frame_info/frame_line_idxs"].shape == (1, 8)
            assert handle["/Path1/frame_info/trial_num_frames"].shape == (1, 1)
            assert handle["/Path1/sources/spatial/profiles"].shape == (2, 2, 1, 1)
            assert handle["/Path1/sources/spatial/coords"].shape == (3, 1)
            assert np.all(np.isfinite(raw))
            assert np.min(raw) > 0
            np.testing.assert_allclose(f0, np.full_like(f0, np.median(raw)), atol=1e-5, rtol=0)
            np.testing.assert_allclose(dff, (raw - f0) / f0, atol=1e-5, rtol=0)
            attrs = handle["/Path1/sources/temporal/dff"].attrs
            assert attrs["polarity"] == 1
            assert "indicator_direction" not in attrs
            assert "sign_convention" not in attrs

    def test_unknown_indicator_without_polarity_fails_before_output_creation(
        self, tmp_path: Path, write_int16
    ) -> None:
        work_dir = tmp_path / "work"
        output_dir = tmp_path / "output"
        work_dir.mkdir()
        trial_table_path = write_trial_table(work_dir, "source.dat", 1, 4)
        write_int16(str(work_dir / "source.dat"), np.arange(20, 36, dtype=np.int16))

        with pytest.raises(Exception) as caught:
            voltage(trial_table_path, params(output_dir, polarity=None))

        assert_error_code(caught.value, "Voltage:UnknownIndicatorPolarity")
        assert not output_dir.exists()

    def test_explicit_polarity_must_agree_with_known_indicator(
        self, tmp_path: Path, write_int16
    ) -> None:
        work_dir = tmp_path / "work"
        output_dir = tmp_path / "output"
        work_dir.mkdir()
        trial_table_path = write_trial_table(work_dir, "source.dat", 1, 4)
        write_int16(str(work_dir / "source.dat"), np.arange(20, 36, dtype=np.int16))

        with pytest.raises(Exception) as caught:
            voltage(
                trial_table_path,
                params(output_dir, indicator_name="ASAP7", polarity=1),
            )

        assert_error_code(caught.value, "Voltage:PolarityMismatch")
        assert not output_dir.exists()

    def test_directory_input_resolves_trial_table(self, tmp_path: Path, write_int16) -> None:
        work_dir = tmp_path / "work"
        output_dir = tmp_path / "output"
        work_dir.mkdir()
        output_dir.mkdir()
        write_trial_table(work_dir, "source.dat", 1, 4)
        write_int16(str(work_dir / "source.dat"), np.arange(20, 36, dtype=np.int16))

        summary = voltage(work_dir, params(output_dir))

        assert Path(summary["trial_table_path"]) == work_dir / "trial_table.h5"

    def test_data_dir_parameter_finds_data_that_was_moved(self, tmp_path: Path, write_int16) -> None:
        work_dir = tmp_path / "work"
        moved = tmp_path / "moved"
        output_dir = tmp_path / "output"
        for folder in (work_dir, moved, output_dir):
            folder.mkdir()
        write_trial_table(work_dir, "source.dat", 1, 4)  # stores work_dir as the data folder
        write_int16(str(moved / "source.dat"), np.arange(20, 36, dtype=np.int16))

        with pytest.raises(Exception) as caught:
            voltage(work_dir, params(output_dir))
        assert_error_code(caught.value, "Voltage:MissingDataFile")

        with pytest.raises(Exception) as caught:
            voltage(work_dir, params(output_dir, data_dir=str(tmp_path / "absent")))
        assert_error_code(caught.value, "Voltage:MissingDataDir")

        summary = voltage(work_dir, params(output_dir, data_dir=str(moved)))

        assert Path(summary["output_path"]).is_file()

    def test_existing_output_is_preserved_without_overwrite(self, tmp_path: Path) -> None:
        work_dir = tmp_path / "work"
        output_dir = tmp_path / "output"
        work_dir.mkdir()
        output_dir.mkdir()
        trial_table_path = write_trial_table(work_dir, "source.dat", 1, 4)
        output_path = output_dir / "result.h5"
        output_path.write_text("sentinel", encoding="utf-8")

        with pytest.raises(Exception) as caught:
            voltage(trial_table_path, params(output_dir))

        assert_error_code(caught.value, "Voltage:OutputExists")
        assert output_path.read_text(encoding="utf-8") == "sentinel"

    def test_shape_mismatch_cleans_partial_output(self, tmp_path: Path) -> None:
        work_dir = tmp_path / "work"
        output_dir = tmp_path / "output"
        work_dir.mkdir()
        output_dir.mkdir()
        trial_table_path = write_trial_table(
            work_dir, ["source.dat", "source.dat"], [1, 5], [8]
        )
        output_path = output_dir / "result.h5"

        with pytest.raises(Exception) as caught:
            voltage(trial_table_path, params(output_dir))

        assert_error_code(caught.value, "Voltage:TrialTableShapeMismatch")
        assert not output_path.exists()

    def test_no_voltage_rois_fails_without_leaving_output(
        self, tmp_path: Path, write_int16
    ) -> None:
        work_dir = tmp_path / "work"
        output_dir = tmp_path / "output"
        work_dir.mkdir()
        output_dir.mkdir()
        trial_table_path = write_trial_table(work_dir, "no_voltage.dat", 1, 4)
        write_int16(str(work_dir / "no_voltage.dat"), np.arange(1, 17, dtype=np.int16))
        output_path = output_dir / "result.h5"

        with pytest.raises(Exception) as caught:
            voltage(trial_table_path, params(output_dir))

        assert_error_code(caught.value, "Voltage:NoVoltageROIs")
        assert not output_path.exists()

    def test_missing_trial_table_reports_public_error(self, tmp_path: Path) -> None:
        with pytest.raises(Exception) as caught:
            voltage(tmp_path / "missing.h5", params(tmp_path))
        assert_error_code(caught.value, "Voltage:TrialTableNotFound")


class TestVoltageRoiDiscoveryContract:
    def test_parse_plan_classification_ignores_imaging_mode_string(
        self, tmp_path: Path, write_int16
    ) -> None:
        """The integration mapping above is valid despite imagingMode='test-double'."""
        work_dir = tmp_path / "work"
        output_dir = tmp_path / "output"
        work_dir.mkdir()
        output_dir.mkdir()
        trial_table_path = write_trial_table(work_dir, "source.dat", 1, 8)
        write_int16(str(work_dir / "source.dat"), np.arange(100, 132, dtype=np.int16))

        summary = voltage(trial_table_path, params(output_dir))

        discovery = summary["path"][0]["roi_discovery"]
        assert discovery["method"] == "parse_plan_integration_membership"
        np.testing.assert_array_equal(discovery["source_roi_idx"], [0])
        np.testing.assert_array_equal(discovery["integration_super_pixel_counts"], [1])
        assert discovery["imaging_mode"] == ["test-double"]

    def test_all_zero_rois_fail_and_delete_output(self, tmp_path: Path, write_int16) -> None:
        work_dir = tmp_path / "work"
        output_dir = tmp_path / "output"
        work_dir.mkdir()
        output_dir.mkdir()
        trial_table_path = write_trial_table(work_dir, "no_voltage.dat", 1, 4)
        write_int16(str(work_dir / "no_voltage.dat"), np.arange(1, 17, dtype=np.int16))
        output_path = output_dir / "result.h5"

        with pytest.raises(Exception) as caught:
            voltage(trial_table_path, params(output_dir, use_parallel=True))

        assert_error_code(caught.value, "Voltage:NoVoltageROIs")
        assert not output_path.exists()


class TestMotionCensorSource:
    """What censors is decided by the indicator; raster QC comes from a GIAnT registration."""

    @pytest.mark.parametrize(
        ("overrides", "expected"),
        [
            ({"motion_censor_enable": False, "indicator_name": "ASAP8"}, "none"),
            ({"indicator_name": "ASAP7"}, "tracking_error"),
            ({"indicator_name": "ASAP8"}, "rec_neg_err"),
            ({"indicator_name": "x", "polarity": -1}, "tracking_error"),
            ({"indicator_name": "x", "polarity": 1}, "rec_neg_err"),
            ({"indicator_name": "ASAP7", "motion_censor_source": "rec_neg_err"}, "rec_neg_err"),
            ({"indicator_name": "ASAP8", "motion_censor_source": "tracking_error"}, "tracking_error"),
            ({"indicator_name": "ASAP7", "motion_censor_source": "online"}, "online"),
        ],
    )
    def test_source_follows_the_indicator_unless_set(self, tmp_path: Path, overrides, expected) -> None:
        values = {"motion_censor_enable": True, "polarity": None, **overrides}
        resolved = voltage_module.set_params("Voltage", params(tmp_path, **values))

        assert voltage_module.resolve_motion_censor_source(resolved) == expected

    @staticmethod
    def _session(work_dir: Path, write_int16, alignment: bool = True) -> Path:
        work_dir.mkdir()
        write_int16(str(work_dir / "source.dat"), np.arange(1000, 1400, dtype=np.int16))  # 400 lines
        table = {
            "datadr": str(work_dir),
            "filename": np.asarray(["source.dat"], dtype=object).reshape(1, 1),
            "epoch": np.ones((1, 1), dtype=np.int32),
            "slap2_info": {
                "first_line": np.asarray([[1]], dtype=np.int64),
                "last_line": np.asarray([[400]], dtype=np.int64),
                "line_range_convention": "inclusive",
            },
            "motion_correction": {
                "fn_adata": np.asarray(["E1T1DMD1_ALIGNMENTDATA.h5"], dtype=object).reshape(1, 1),
                "registration_failed": np.zeros((1, 1)),
            },
        }
        save_struct_to_h5(table, work_dir / "trial_table.h5")
        if alignment:
            centres = np.arange(5, 400, 10)
            rec_neg_err = np.full(centres.size, 0.02)
            rec_neg_err[20:22] = 0.3  # frames centred on lines 205 and 215
            row = np.zeros(centres.size)
            row[5:8] = 4.0  # frames centred on lines 55, 65, 75 sit 4 px from the rest
            (work_dir / "motion_correction").mkdir()
            with h5py.File(work_dir / "motion_correction" / "E1T1DMD1_ALIGNMENTDATA.h5", "w") as handle:
                handle["recNegErr"] = rec_neg_err.reshape(1, -1)
                handle["motionDSr"] = row.reshape(-1, 1)
                handle["motionDSc"] = np.zeros((centres.size, 1))
                handle["DSframes"] = centres.astype(np.float64).reshape(1, -1)
                handle["alignHz"] = np.asarray([[100.0]])
        return work_dir

    def _run(self, tmp_path: Path, work_dir: Path, **overrides: object) -> h5py.File:
        values = {
            "indicator_name": "ASAP8",
            "polarity": None,
            "motion_censor_enable": True,
            "motion_median_window_s": 0.05,
            "motion_max_frac_censored": 1,
            **overrides,
        }
        summary = voltage(work_dir, params(tmp_path / "output", **values))
        return h5py.File(summary["output_path"], "r")

    def test_brightening_indicator_is_censored_on_raster_rec_neg_err(self, tmp_path: Path, write_int16) -> None:
        work_dir = self._session(tmp_path / "work", write_int16)

        with self._run(tmp_path, work_dir) as handle:
            frame = handle["Path1/frame_info"]
            censor = frame["motion_censor"][0, :].astype(bool)
            dff = handle["Path1/sources/temporal/dff"][:, 0, 0]

            assert np.flatnonzero(censor).tolist() == list(range(200, 220))  # lines 201..220
            assert not frame["motion_qc_missing"][0, :].any()
            assert np.array_equal(np.isnan(dff), censor)
            assert np.isfinite(handle["Path1/sources/temporal/raw_f"][:, 0, 0]).all()
            qc = frame["raster_qc/source_1"]
            assert qc["discard"][()].sum() == 2 and qc["frame_line"].shape == (40,)
            assert qc["trial_alignment_read"][()].tolist() == [1]
            assert qc.attrs["rule"] == "rec_neg_err" and qc.attrs["threshold"] == 2.0

    def test_dimming_indicator_is_censored_on_tracking_error(self, tmp_path: Path, write_int16) -> None:
        work_dir = self._session(tmp_path / "work", write_int16)

        with self._run(tmp_path, work_dir, indicator_name="ASAP7") as handle:
            frame = handle["Path1/frame_info"]
            censor = frame["motion_censor"][0, :].astype(bool)
            dff = handle["Path1/sources/temporal/dff"][:, 0, 0]

            # The three displaced frames (lines 51..80), not the two dim ones (lines 201..220).
            assert np.flatnonzero(censor).tolist() == list(range(50, 80))
            assert not frame["motion_qc_missing"][0, :].any()
            assert np.array_equal(np.isnan(dff), censor)
            qc = frame["raster_qc/source_1"]
            assert qc.attrs["rule"] == "tracking_error" and qc.attrs["threshold"] == 3.0
            np.testing.assert_allclose(qc["tracking_error_px"][()][[4, 5, 8]], [0.0, 4.0, 0.0])
            assert qc["normalized"][()][20] > 2.0

    @pytest.mark.parametrize(("policy", "censored"), [("censor", True), ("keep", False)])
    def test_missing_raster_qc_is_recorded_and_follows_the_policy(
        self, tmp_path: Path, write_int16, policy: str, censored: bool
    ) -> None:
        work_dir = self._session(tmp_path / "work", write_int16, alignment=False)

        with pytest.warns(RuntimeWarning) if censored else contextlib.nullcontext():
            handle = self._run(tmp_path, work_dir, motion_missing_qc=policy, motion_max_frac_censored=0.5)
        with handle:
            frame = handle["Path1/frame_info"]
            assert frame["motion_qc_missing"][0, :].all()
            assert frame["motion_censor"][0, :].all() == censored
            assert frame["motion_censor"][0, :].any() == censored
            assert frame["raster_qc/source_1/trial_alignment_read"][()].tolist() == [0]

    def test_no_registration_is_read_when_censoring_is_off(self, tmp_path: Path, write_int16) -> None:
        work_dir = self._session(tmp_path / "work", write_int16, alignment=False)

        with self._run(tmp_path, work_dir, indicator_name="ASAP7", motion_censor_enable=False) as handle:
            assert "motion_censor" not in handle["Path1/frame_info"]
            assert "raster_qc" not in handle["Path1/frame_info"]
            gains = handle["Path1/frame_info/line_gain/source_1"]
            assert gains.attrs["cycles_used"] == 0 and gains.shape[0] == 1  # too short to estimate

    def test_variance_factor_is_written_only_when_asked(self, tmp_path: Path, write_int16) -> None:
        work_dir = self._session(tmp_path / "work", write_int16)

        with self._run(tmp_path, work_dir, motion_censor_enable=False) as handle:
            assert "var_factor" not in handle["Path1/sources/temporal"]
        with self._run(
            tmp_path, work_dir, motion_censor_enable=False, variance_mode="kernel", overwrite=True
        ) as handle:
            assert "var_factor" in handle["Path1/sources/temporal"]
