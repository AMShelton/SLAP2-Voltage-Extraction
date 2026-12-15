"""Registration of the raster ROIs: GIAnT's MultiRoiRegistration, built into VOLTex.

The motion-censoring rules (:mod:`voltex.source_extraction.raster_censor`) read a
GIAnT registration of the raster ROIs. :func:`register_raster_rois` makes one, so
a session goes from raw data to censored traces with VOLTex alone.

The registration code is in this repository (:mod:`voltex._giant`): GIAnT-Python's
``register_multiroi`` and what it needs, copied from commit 0c178c1 without changes
to the algorithm (``_giant/README.md`` has the details). What is written is what
the GIAnT pipeline writes: a ``trial_table.h5`` whose ``motion_correction/fn_adata``
lists one ``*_ALIGNMENTDATA.h5`` per trial and path, in ``motion_correction/``
beside it. A registration made elsewhere (the GIAnT Code Ocean capsule,
``giant register``, MATLAB ``MultiRoiRegistration``) is used the same way: name
its folder in ``motion_raster_registration``.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np

from .exceptions import Slap2VoltageError
from .io import load_struct_from_h5, save_struct_to_h5
from .source_extraction.raster_censor import REGISTRATION_FOLDER
from .voltage import normalize_filename_grid, resolve_trial_table_path


def _giant_registration() -> tuple[Any, Any]:
    """GIAnT's ``register_multiroi`` and ``ExecutionOptions``, from the copy in this package."""
    from ._giant.models.params import ExecutionOptions
    from ._giant.pipeline.register import register_multiroi

    return register_multiroi, ExecutionOptions


def _data_folder(table: Mapping[str, Any], table_dir: Path, override: str) -> Path:
    """The folder that really holds the recordings the table names."""
    names = [str(name) for name in normalize_filename_grid(table["filename"]).ravel() if str(name)]
    recorded = str(np.asarray(table.get("datadr", ""), dtype=object).ravel()[0]) if "datadr" in table else ""
    candidates = [Path(override)] if override else [Path(recorded), table_dir / "dynamic_data", table_dir]
    for folder in candidates:
        if str(folder) and names and all((folder / name).is_file() for name in names):
            return folder
    raise Slap2VoltageError(
        "Registration:MissingDataDir",
        f"The recordings named in the trial table are not in {', '.join(map(str, candidates))}. "
        "Pass data_dir, the folder that holds them.",
    )


def register_raster_rois(
    trial_table: str | Path,
    output_dir: str | Path | None = None,
    *,
    data_dir: str | Path = "",
    params: Mapping[str, Any] | None = None,
    device: str = "auto",
    max_workers: int = 1,
) -> Path:
    """Register the raster ROIs of every trial; return the registration's trial table.

    ``trial_table`` is the session's ``trial_table.h5`` or its folder. It is not changed: a copy
    that points at the raw data and at ``output_dir`` (default: ``raster_registration`` beside the
    trial table) is registered, and the alignment files go to ``output_dir/motion_correction``.
    Trials already registered there with the same settings are kept, so an interrupted run
    resumes. ``params`` are GIAnT's registration settings (``align_hz``, ``compensate_online``,
    ...; its defaults when omitted); ``device`` is ``"auto"``, ``"cpu"`` or ``"cuda"``.

    ``voltage`` finds the result by itself when ``output_dir`` is left at its default; otherwise
    pass the returned path as ``motion_raster_registration``.
    """
    try:
        register_multiroi, ExecutionOptions = _giant_registration()
    except ImportError as exc:
        raise Slap2VoltageError(
            "Registration:DependencyMissing",
            f"Raster registration could not be loaded ({exc}). It needs PyTorch, which is installed with "
            "VOLTex (uv sync). Without it, register with GIAnT and name its folder in "
            "motion_raster_registration.",
        ) from exc

    source = resolve_trial_table_path(trial_table)
    folder = Path(output_dir) if output_dir is not None else source.parent / REGISTRATION_FOLDER
    target = folder / "trial_table.h5"
    if not target.is_file():
        table = dict(load_struct_from_h5(source))
        table["datadr"] = str(_data_folder(table, source.parent, str(data_dir)))
        table["savedr"] = str(folder)
        for name in ("motion_correction", "row_major"):  # the layout marker is written by the save
            table.pop(name, None)
        folder.mkdir(parents=True, exist_ok=True)
        partial = folder / "trial_table.partial.h5"
        partial.unlink(missing_ok=True)
        save_struct_to_h5(table, partial)
        partial.replace(target)
    print(f"[voltage] Registering raster ROIs (GIAnT MultiRoiRegistration) into {folder}", flush=True)
    fields = register_multiroi(
        target,
        dict(params) if params else None,
        execution=ExecutionOptions(device=device, max_workers=int(max_workers)),
        stats=False,
    )
    failed = np.asarray(fields["registration_failed"], dtype=bool)
    print(
        f"[voltage] Registration done: {failed.size - int(failed.sum())} of {failed.size} "
        f"trial-path(s) not flagged as failed by GIAnT.",
        flush=True,
    )
    return target


__all__ = ["register_raster_rois"]
