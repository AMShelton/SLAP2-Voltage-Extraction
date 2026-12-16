from __future__ import annotations

from pathlib import Path

import pytest

cli = pytest.importorskip("slap2_voltage_extraction.__main__")


def test_parse_args_accepts_integer_polarity() -> None:
    args = cli.parse_args(["session", "--polarity", "-1"])

    assert args.session == Path("session")
    assert args.polarity == -1


@pytest.mark.parametrize("polarity", ["0", "2", "negative"])
def test_parse_args_rejects_invalid_polarity(polarity: str) -> None:
    with pytest.raises(SystemExit):
        cli.parse_args(["session", "--polarity", polarity])


def test_main_passes_cli_overrides_to_process_voltage(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    captured: dict[str, object] = {}

    def fake_process_voltage(
        session: Path,
        save_directory: Path,
        **kwargs: object,
    ) -> tuple[dict[str, str], dict[str, object], dict[str, object]]:
        captured.update(
            session=session,
            save_directory=save_directory,
            **kwargs,
        )
        return {"output_path": "out/experiment_summary.h5"}, {}, {}

    monkeypatch.setattr(cli, "process_voltage", fake_process_voltage)

    cli.main(
        [
            "session",
            "--save-directory",
            "out",
            "--indicator-name",
            "custom-indicator",
            "--polarity",
            "1",
            "--overwrite",
            "--rebuild-trial-table",
        ]
    )

    params = captured["params_in"]
    assert isinstance(params, dict)
    assert params["indicator_name"] == "custom-indicator"
    assert params["polarity"] == 1
    assert params["overwrite"] is True
    assert captured["show_params_gui"] is False
    assert captured["existing_trial_table"] == "rebuild"
    assert "out/experiment_summary.h5" in capsys.readouterr().out