from __future__ import annotations

from pathlib import Path
from typing import Any
import importlib
import json

import numpy as np
import pytest

from slap2_voltage_extraction.process_voltage import process_voltage

process_voltage_module = importlib.import_module(
    "slap2_voltage_extraction.process_voltage"
)


def assert_error_code(exception: BaseException, expected: str) -> None:
    assert getattr(exception, "code", None) == expected


class TrialTableBuilder:
    """Controllable Python test double for trial-table construction."""

    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self,
        directory: str | Path,
        save_directory: str | Path,
        use_all_files: bool,
        **_: object,
    ) -> dict[str, Any]:
        root = Path(directory)
        save_dir = Path(save_directory)
        self.calls.append(
            {
                "directory": root,
                "save_directory": save_dir,
                "use_all_files": use_all_files,
            }
        )
        if self.mode == "empty":
            return {}

        trial_table: dict[str, Any]
        if self.mode == "incomplete":
            trial_table = {"datadr": str(root)}
        else:
            trial_table = {
                "datadr": str(root),
                "savedr": str(save_dir),
                "filename": ["fixture.dat"],
                "true_trial_ix": [0],
                "epoch": [1],
                "slap2_info": {"first_line": [1], "last_line": [1]},
            }
        if self.mode != "missing-file":
            (save_dir / "trial_table.h5").touch()
        return trial_table


def install_builder(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> TrialTableBuilder:
    builder = TrialTableBuilder(mode)
    monkeypatch.setattr(process_voltage_module, "build_trial_table_slap2", builder)
    return builder


def test_rejects_missing_data_directory(tmp_path: Path) -> None:
    with pytest.raises(ValueError) as caught:
        process_voltage(tmp_path / "missing", tmp_path, False, {}, False)

    assert_error_code(caught.value, "processVoltage:InvalidDataDirectory")


@pytest.mark.parametrize(
    ("argument", "value"),
    [("use_all_files", 2), ("show_params_gui", "yes")],
)
def test_rejects_nonlogical_flags(
    tmp_path: Path, argument: str, value: object
) -> None:
    kwargs = {argument: value}
    with pytest.raises(ValueError) as caught:
        process_voltage(tmp_path, tmp_path, params_in={}, **kwargs)

    assert_error_code(caught.value, "setParams:InvalidLogical")


def test_empty_builder_result_uses_requested_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    builder = install_builder(monkeypatch, "empty")

    with pytest.raises(ValueError) as caught:
        process_voltage(tmp_path, tmp_path, True, {}, False)

    assert_error_code(caught.value, "processVoltage:EmptyTrialTable")
    assert builder.calls == [
        {
            "directory": tmp_path,
            "save_directory": tmp_path,
            "use_all_files": True,
        }
    ]


def test_headless_default_processes_all_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    builder = install_builder(monkeypatch, "missing-file")

    with pytest.raises(ValueError) as caught:
        process_voltage(tmp_path, tmp_path, params_in={}, show_params_gui=False)

    assert_error_code(caught.value, "processVoltage:MissingTrialTable")
    assert builder.calls[0]["use_all_files"] is True


def test_builder_must_create_trial_table_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_builder(monkeypatch, "missing-file")

    with pytest.raises(ValueError) as caught:
        process_voltage(tmp_path, tmp_path, False, {}, False)

    assert_error_code(caught.value, "processVoltage:MissingTrialTable")


def test_incomplete_trial_table_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_builder(monkeypatch, "incomplete")

    with pytest.raises(ValueError) as caught:
        process_voltage(tmp_path, tmp_path, False, {}, False)

    assert_error_code(caught.value, "processVoltage:IncompleteTrialTable")


def test_unknown_voltage_parameter_is_rejected_before_extraction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_builder(monkeypatch, "valid")

    with pytest.raises(ValueError) as caught:
        process_voltage(
            tmp_path,
            tmp_path,
            False,
            {"not_a_voltage_parameter": 1},
            False,
        )

    assert_error_code(caught.value, "processVoltage:UnknownParameter")


@pytest.mark.parametrize(
    ("metadata_in_parent", "params_in", "expected_indicator"),
    [
        (False, {}, "ASAP7y"),
        (True, {}, "ASAP7y"),
        (False, {"ch_idx": 1}, "ASAP8e"),
        (False, {"indicator_name": "ASAP8"}, "ASAP8"),
    ],
)
def test_resolves_indicator_with_optional_acquisition_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    metadata_in_parent: bool,
    params_in: dict[str, object],
    expected_indicator: str,
) -> None:
    session_dir = tmp_path / "slap2"
    session_dir.mkdir()
    install_builder(monkeypatch, "valid")
    metadata_dir = tmp_path if metadata_in_parent else session_dir
    (metadata_dir / "acquisition.json").write_text(
        json.dumps(
            {
                "data_streams": [
                    {
                        "configurations": [
                            {
                                "channels": [
                                    {
                                        "channel_name": "Path 1 Green channel",
                                        "intended_measurement": ["ASAP7y", "HaloTag"],
                                    },
                                    {
                                        "channel_name": "Path 1 Red channel",
                                        "intended_measurement": "ASAP8e",
                                    },
                                    {
                                        "channel_name": "Path 2 Green channel",
                                        "intended_measurement": ["ASAP7y", "HaloTag"],
                                    },
                                    {
                                        "channel_name": "Path 2 Red channel",
                                        "intended_measurement": "ASAP8e",
                                    },
                                ]
                            }
                        ]
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    captured_params: dict[str, object] = {}

    def fake_voltage(
        _trial_table_path: Path,
        params: dict[str, object],
        **_: object,
    ) -> dict[str, object]:
        captured_params.update(params)
        return {"output_path": str(session_dir / "VoltageSummary.h5")}

    monkeypatch.setattr(process_voltage_module, "voltage", fake_voltage)
    monkeypatch.setattr(
        process_voltage_module,
        "load_struct_from_h5",
        lambda _path: {"final": True},
    )
    reader = type(
        "Reader",
        (),
        {
            "metaData": type(
                "Metadata", (), {"channelsSave": np.asarray([1, 2])}
            )(),
            "close": lambda self: None,
        },
    )()

    _summary, _trial_table, resolved_params = process_voltage(
        session_dir,
        session_dir,
        False,
        params_in,
        False,
        reader_factory=lambda _path: reader,
    )

    assert resolved_params["indicator_name"] == expected_indicator
    assert captured_params["indicator_name"] == expected_indicator


def test_does_not_infer_mixed_indicator_families(tmp_path: Path) -> None:
    (tmp_path / "acquisition.json").write_text(
        json.dumps(
            {
                "data_streams": [
                    {
                        "configurations": [
                            {
                                "channels": [
                                    {
                                        "channel_name": "Path 1 Green channel",
                                        "intended_measurement": ["ASAP7y", "ASAP8e"],
                                    }
                                ]
                            }
                        ]
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    reader = type(
        "Reader",
        (),
        {
            "metaData": type(
                "Metadata", (), {"channelsSave": np.asarray([1])}
            )(),
            "close": lambda self: None,
        },
    )()

    inferred = process_voltage_module._infer_indicator_name(
        tmp_path,
        {"datadr": str(tmp_path), "filename": [["fixture.dat"]]},
        0,
        lambda _path: reader,
    )

    assert inferred == ("", None)


def test_existing_output_stops_before_extraction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_builder(monkeypatch, "valid")
    output_dir = tmp_path / "custom-output"
    output_dir.mkdir()
    output_path = output_dir / "already-there.h5"
    output_path.touch()

    with pytest.raises(ValueError) as caught:
        process_voltage(
            tmp_path,
            tmp_path,
            False,
            {
                "output_dir": str(output_dir),
                "output_filename": output_path.name,
                "overwrite": False,
            },
            False,
        )

    assert_error_code(caught.value, "processVoltage:OutputExists")