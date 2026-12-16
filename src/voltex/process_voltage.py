"""High-level trial-table construction and voltage-extraction orchestration."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import json
from pathlib import Path
import re
from typing import Any

import numpy as np

from .build_trial_table_slap2 import build_trial_table_slap2
from .parameters.options_gui import options_gui
from .parameters.set_params import set_params
from .io import load_struct_from_h5
from .exceptions import Slap2VoltageError
from .source_extraction.raster_censor import read_registration
from .voltage import ReaderFactory, resolve_motion_censor_source, voltage


def _error(code: str, message: str) -> Slap2VoltageError:
    return Slap2VoltageError(code, message)


def _voltage_indicator_names(value: object) -> list[str]:
    if isinstance(value, str):
        return re.findall(
            r"\bASAP[78][A-Za-z0-9._-]*", value, flags=re.IGNORECASE
        )
    if isinstance(value, list):
        return [
            name
            for item in value
            for name in _voltage_indicator_names(item)
        ]
    return []


def _selected_channel_number(
    trial_table: Mapping[str, Any],
    ch_idx: int,
    reader_factory: ReaderFactory | None,
) -> int | None:
    filenames = np.asarray(trial_table["filename"], dtype=object).reshape(-1)
    source_name = next((str(value) for value in filenames if str(value)), "")
    if not source_name:
        return None
    factory = reader_factory
    if factory is None:
        try:
            from slap2_utils import MultiDataFiles
        except ImportError:
            return None
        factory = MultiDataFiles
    reader = None
    try:
        reader = factory(Path(str(trial_table["datadr"])) / source_name)
        channels = np.asarray(reader.metaData.channelsSave, dtype=np.int64).reshape(-1)  # type: ignore[attr-defined]
        return int(channels[ch_idx]) if ch_idx < channels.size else None
    except (AttributeError, IndexError, OSError, TypeError, ValueError):
        return None
    finally:
        if reader is not None:
            closer = getattr(reader, "close", None)
            if callable(closer):
                closer()


def _infer_indicator_name(
    directory: Path,
    trial_table: Mapping[str, Any],
    ch_idx: int,
    reader_factory: ReaderFactory | None,
) -> tuple[str, Path | None]:
    candidates = (directory / "acquisition.json", directory.parent / "acquisition.json")

    for path in dict.fromkeys(candidates):
        if not path.is_file():
            continue
        try:
            acquisition = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        if not isinstance(acquisition, Mapping):
            continue

        channel_number = _selected_channel_number(
            trial_table, ch_idx, reader_factory
        )
        if channel_number is None:
            return "", None
        measurements: list[str] = []
        for stream in acquisition.get("data_streams", []):
            if not isinstance(stream, Mapping):
                continue
            for configuration in stream.get("configurations", []):
                if not isinstance(configuration, Mapping):
                    continue
                channels_by_path: dict[str, list[Mapping[str, Any]]] = {}
                for channel in configuration.get("channels", []):
                    if not isinstance(channel, Mapping):
                        continue
                    match = re.search(
                        r"\bPath\s*(\d+)\b",
                        str(channel.get("channel_name", "")),
                        flags=re.IGNORECASE,
                    )
                    if match:
                        channels_by_path.setdefault(match.group(1), []).append(channel)
                for channels in channels_by_path.values():
                    if channel_number > len(channels):
                        continue
                    measurement = channels[channel_number - 1].get("intended_measurement")
                    measurements.extend(_voltage_indicator_names(measurement))
        families = {name[:5].lower() for name in measurements}
        if len(families) == 1:
            return measurements[0], path

    return "", None


def logical_scalar(value: object, name: str) -> bool:
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (int, float, np.integer, np.floating)) and not isinstance(
        value, (bool, np.bool_)
    ):
        numeric = float(value)
        if np.isfinite(numeric) and numeric in (0.0, 1.0):
            return bool(numeric)
    raise _error("setParams:InvalidLogical", f"{name} must be a scalar logical or 0/1.")


def local_voltage_params(
    params_in: object | None,
    force_gui: bool,
    *,
    option_updates: Mapping[str, Any] | None = None,
) -> dict[str, object]:
    """Merge defaults, apply the headless GUI adapter, and validate parameters."""

    params = set_params("Voltage", params_in)
    known_names = set(set_params("Voltage"))
    unknown_names = sorted(set(params) - known_names)
    if unknown_names:
        raise _error(
            "processVoltage:UnknownParameter",
            f"Unknown voltage parameter: {unknown_names[0]}",
        )
    if force_gui:
        params = options_gui(params, function_name="Voltage", updates=option_updates)
        params = set_params("Voltage", params)
    return params


def validate_process_trial_table(trial_table: Mapping[str, Any]) -> None:
    required = ("datadr", "savedr", "filename", "true_trial_ix", "epoch", "slap2_info")
    for name in required:
        if name not in trial_table:
            raise _error(
                "processVoltage:IncompleteTrialTable",
                f'Trial table missing field "{name}".',
            )
    filenames = np.asarray(trial_table["filename"], dtype=object)
    info = trial_table["slap2_info"]
    if (
        filenames.size == 0
        or not isinstance(info, Mapping)
        or "first_line" not in info
        or "last_line" not in info
    ):
        raise _error(
            "processVoltage:IncompleteTrialTable",
            "Trial table is empty or missing first_line/last_line metadata.",
        )


def process_voltage(
    directory: str | Path,
    save_directory: str | Path | None = None,
    use_all_files: bool = True,
    params_in: object | None = None,
    show_params_gui: bool = True,
    *,
    existing_trial_table: str = "reuse",
    option_updates: Mapping[str, Any] | None = None,
    data_reader: Callable[[str | Path], object] | None = None,
    tiff_reader: Callable[[str | Path], tuple[np.ndarray, str, list[Any]]] | None = None,
    reader_factory: ReaderFactory | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, object]]:
    """Build/reuse a trial table, configure parameters, and run extraction.

    When motion censoring needs a registration of the raster ROIs and the session has none, the
    raster ROIs are registered first (:func:`voltex.registration.register_raster_rois`).

    ``use_all_files`` defaults to true because the Python workflow is
    headless. ``existing_trial_table`` accepts ``"reuse"``, ``"rebuild"``,
    or ``"cancel"``. ``option_updates`` is passed
    to the headless :func:`options_gui` adapter when ``show_params_gui`` is true.
    """

    root = Path(directory)
    save_dir = Path(save_directory) if save_directory is not None else root
    use_all = logical_scalar(use_all_files, "use_all_files")
    show_gui = logical_scalar(show_params_gui, "show_params_gui")
    if not root.is_dir():
        raise _error(
            "processVoltage:InvalidDataDirectory",
            f"SLAP2 directory not found: {root}",
        )
    save_dir.mkdir(parents=True, exist_ok=True)

    print(f"[voltage] Session: {root}", flush=True)
    print(f"[voltage] Output directory: {save_dir}", flush=True)

    action = str(existing_trial_table).strip().lower()
    if action not in {"reuse", "rebuild", "cancel"}:
        raise ValueError("existing_trial_table must be 'reuse', 'rebuild', or 'cancel'")
    if action == "cancel":
        raise _error("processVoltage:Cancelled", "Processing cancelled by user.")

    trial_table_path = save_dir / "trial_table.h5"
    if trial_table_path.is_file() and action == "reuse":
        print(f"[voltage] Reusing trial table: {trial_table_path}", flush=True)
        trial_table = load_struct_from_h5(trial_table_path)
    else:
        print("[voltage] Discovering recordings and building trial table...", flush=True)
        trial_table = build_trial_table_slap2(
            root,
            save_dir,
            use_all,
            data_reader=data_reader,
            tiff_reader=tiff_reader,
        )
    if not trial_table:
        raise _error(
            "processVoltage:EmptyTrialTable",
            "No trial table returned; epoch selection may have been cancelled.",
        )
    if not trial_table_path.is_file():
        raise _error(
            "processVoltage:MissingTrialTable",
            f"No trial table created: {trial_table_path}",
        )
    validate_process_trial_table(trial_table)
    print("[voltage] Trial table validated; configuring extraction parameters...", flush=True)

    voltage_params = local_voltage_params(
        params_in,
        show_gui,
        option_updates=option_updates,
    )
    if not str(voltage_params["indicator_name"]).strip():
        indicator_name, metadata_path = _infer_indicator_name(
            root,
            trial_table,
            int(voltage_params["ch_idx"]),
            reader_factory,
        )
        if indicator_name:
            voltage_params["indicator_name"] = indicator_name
            print(
                f"[voltage] Inferred indicator_name={indicator_name!r} from {metadata_path}",
                flush=True,
            )
    voltage_output_dir = (
        Path(str(voltage_params["output_dir"]))
        if voltage_params["output_dir"]
        else save_dir / "source_extraction"
    )
    expected_voltage_path = voltage_output_dir / str(voltage_params["output_filename"])
    if expected_voltage_path.is_file() and not bool(voltage_params["overwrite"]):
        raise _error(
            "processVoltage:OutputExists",
            "Voltage output already exists: "
            f"{expected_voltage_path}. Enable overwrite or change output_dir/output_filename.",
        )

    if resolve_motion_censor_source(voltage_params) in ("tracking_error", "rec_neg_err"):
        registered = str(voltage_params["motion_raster_registration"]) or trial_table_path
        try:
            read_registration(registered)
        except Slap2VoltageError:
            if voltage_params["motion_raster_registration"]:
                raise
            from .registration import register_raster_rois

            register_raster_rois(trial_table_path, data_dir=str(voltage_params["data_dir"]))

    summary = voltage(
        trial_table_path,
        voltage_params,
        reader_factory=reader_factory,
    )
    final_trial_table = load_struct_from_h5(trial_table_path)
    print(f"[voltage] Processing complete: {summary['output_path']}", flush=True)
    return summary, final_trial_table, voltage_params


__all__ = ["process_voltage"]
