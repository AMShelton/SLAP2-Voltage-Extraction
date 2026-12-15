"""Settings of the raster registration (MultiRoiRegistration).

The registration part of GIAnT-Python ``models/params.py``: the classes and
functions below are unchanged; the band and SILo settings of that file are
not part of VOLTex.
"""
from __future__ import annotations
import math
import re
from dataclasses import asdict, dataclass, fields
from numbers import Integral, Real
from pathlib import Path
from typing import TYPE_CHECKING, Optional, Union
import numpy as np


def _positive(name: str, value: object, *, integer: bool = False) -> None:
    """Reject nonfinite, nonpositive, boolean, or nonnumeric values.

    Raises
    ------
    ValueError
        If value is not a positive finite number (a positive integer if integer).
    """
    kind = Integral if integer else Real
    if (
        isinstance(value, bool)
        or not isinstance(value, kind)
        or not math.isfinite(value)
        or value <= 0
    ):
        label = "positive integer" if integer else "positive finite number"
        raise ValueError(f"{name} must be a {label}")


def _nonnegative(name: str, value: object) -> None:
    """Reject nonfinite, negative, boolean, or nonnumeric values.

    Raises
    ------
    ValueError
        If value is not a finite nonnegative number.
    """
    if (
        isinstance(value, bool)
        or not isinstance(value, Real)
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError(f"{name} must be a finite nonnegative number")


@dataclass
class MultiRoiRegistrationParams:
    """Scientific settings for SLAP2 raster registration.

    Field meanings and defaults follow GIAnT-MATLAB
    setParams('MultiRoiRegistration'); they are saved under their MATLAB
    names in the trial table's motion_correction/align_params.

    Attributes
    ----------
    align_hz : float
        Rate of the registered frames (alignHz).
    maxshift : int
        Largest motion in pixels; the output grid is padded by it.
    clip_shift : int
        Smallest search radius per frame around the previous frame's motion
        (clipShift).
    alpha : float
        Unused template decay (kept for parity with MATLAB's parameters).
    overwrite_existing : bool
        Re-register trials whose outputs exist. Otherwise existing outputs
        are kept if they were made with the same settings (all fields but
        this one), and registered again if not.
    save_tif : bool
        Save the registered movie as TIFF, as GIAnT-MATLAB does by default.
        Otherwise (the default) it is a deflated HDF5 /data, about 7x
        smaller, which GIAnT-MATLAB SILo also reads.
    ref_stack_template, is_revolt, include_integration_rois : bool
        MATLAB options not yet ported; must be False.
    compensate_online : bool
        Undo the online motion correction line by line, so that frames
        spanning a change of the DMD offset are not blurred
        (compensateOnline). On by default for SLAP2 since 2026-12-04;
        ``False`` is GIAnT-MATLAB's default (for comparisons with it).
    init_frames : int
        Frames matched pairwise for the initial template (MATLAB: 40).
    init_search : int
        Largest shift of the pairwise matching (MATLAB: 3).
    min_samples : int
        Contributions a template pixel needs (MATLAB minSamps: 15).
    schedule : str
        'sequential' (MATLAB's frame loop, the default) or 'grow'
        (batched growth from seed frames, see
        :mod:`giant_python.registration.growth`).
    frames_per_front : int
        grow: frames taken from each island edge per sub-round.
    min_fronts : int
        grow: add seeds when fewer fronts remain.
    seed_accept_quantile : float
        grow: a seed's peak correlation and margin must reach this
        quantile of the aligned frames'.
    junction_jump_px : float or None
        grow: motion jump at a junction that triggers realignment
        (None: max(1, 99.9th percentile of per-frame steps)).
    polish : bool
        grow: rematch every frame to the final template without itself.
    polish_radius : int
        grow: search radius of the polish pass.
    var_factor_deflate : int
        Deflate level (0-9) of varFacDS in the alignment file; 0 stores
        it uncompressed, as MATLAB does. MATLAB's h5read decompresses
        transparently.
    movie_deflate : int
        Deflate level (0-9) of HDF5 movies (save_tif=False, the
        default); MATLAB writes 4.
    """

    align_hz: float = 80.0
    maxshift: int = 40
    clip_shift: int = 5
    alpha: float = 0.005
    overwrite_existing: bool = False
    save_tif: bool = False
    ref_stack_template: bool = False
    is_revolt: bool = False
    include_integration_rois: bool = False
    compensate_online: bool = True
    init_frames: int = 40
    init_search: int = 3
    min_samples: int = 15
    schedule: str = "sequential"
    frames_per_front: int = 1
    min_fronts: int = 16
    seed_accept_quantile: float = 0.1
    junction_jump_px: float | None = None
    polish: bool = False
    polish_radius: int = 2
    var_factor_deflate: int = 1
    movie_deflate: int = 1

    def __post_init__(self) -> None:
        """Validate values and reject options that are not ported.

        Raises
        ------
        ValueError
            If a setting is invalid.
        NotImplementedError
            If a MATLAB option that is not ported is True.
        """
        _positive("align_hz", self.align_hz)
        for name in (
            "maxshift",
            "clip_shift",
            "init_frames",
            "init_search",
            "min_samples",
            "frames_per_front",
            "min_fronts",
            "polish_radius",
        ):
            _positive(name, getattr(self, name), integer=True)
        _nonnegative("alpha", self.alpha)
        self._validate_growth_and_output()
        for name in (
            "overwrite_existing",
            "save_tif",
            "polish",
            "ref_stack_template",
            "is_revolt",
            "include_integration_rois",
            "compensate_online",
        ):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be a bool")
        for name in (
            "ref_stack_template",
            "is_revolt",
            "include_integration_rois",
        ):
            if getattr(self, name):
                raise NotImplementedError(f"{name}=True is not supported yet in GIAnT-Python")

    def _validate_growth_and_output(self) -> None:
        """Validate the growth-schedule and output-compression settings.

        Raises
        ------
        ValueError
            If a setting is invalid.
        """
        if self.schedule not in ("sequential", "grow"):
            raise ValueError("schedule must be 'sequential' or 'grow'")
        if not 0 <= self.seed_accept_quantile < 1:
            raise ValueError("seed_accept_quantile must be in [0, 1)")
        if self.junction_jump_px is not None:
            _positive("junction_jump_px", self.junction_jump_px)
        for name in ("var_factor_deflate", "movie_deflate"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, Integral) or not 0 <= value <= 9:
                raise ValueError(f"{name} must be an integer from 0 to 9")

    def to_matlab(self) -> dict:
        """Return the parameters under GIAnT-MATLAB's align_params names.

        Returns
        -------
        dict
            MATLAB's parameter names and their values (numbers as float).
        """
        return {
            "alignHz": float(self.align_hz),
            "maxshift": float(self.maxshift),
            "clipShift": float(self.clip_shift),
            "alpha": float(self.alpha),
            "overwriteExisting": self.overwrite_existing,
            "saveTif": self.save_tif,
            "refStackTemplate": self.ref_stack_template,
            "isReVolt": self.is_revolt,
            "includeIntegrationROIs": self.include_integration_rois,
            "compensateOnline": self.compensate_online,
            "initFrames": float(self.init_frames),
            "initSearch": float(self.init_search),
            "minSamps": float(self.min_samples),
            "schedule": self.schedule,
            "framesPerFront": float(self.frames_per_front),
            "minFronts": float(self.min_fronts),
            "seedAcceptQuantile": float(self.seed_accept_quantile),
            "junctionJumpPx": (
                float("nan") if self.junction_jump_px is None else float(self.junction_jump_px)
            ),
            "polish": self.polish,
            "polishRadius": float(self.polish_radius),
            "varFactorDeflate": float(self.var_factor_deflate),
            "movieDeflate": float(self.movie_deflate),
        }


@dataclass
class ExecutionOptions:
    """Run policy, separate from scientific configuration.

    Attributes
    ----------
    max_workers : int
        Positive number of worker processes; preserves the default of six.
    verbose : bool
        Enable stage messages and progress bars.
    max_trials : int or None
        Positive debug limit per DMD. None processes all trials.
    device : str
        Torch device for registration: 'auto' (CUDA when available),
        'cpu', 'cuda' or 'cuda:N'. Band extraction ignores it.
    gpu_workers : int
        Trials registered at once on one CUDA device, each in its own
        process (default 1). Each process keeps to an equal share of the
        device's memory, and a trial that still runs out of it is
        registered again alone. On a 48 GB card, 6 were 1.7 times as fast
        as 1 on 20 s trials, with the same results.
    gpu_mps : str
        Whether several ``gpu_workers`` share the device through NVIDIA's
        Multi-Process Service, so that their calls run side by side
        instead of taking turns (see
        :mod:`giant_python.registration.mps`): ``'auto'`` (default) uses it
        where it can be started and goes on without it otherwise,
        ``'on'`` requires it, ``'off'`` never starts it. The results do
        not depend on it. Ignored with one worker and on the CPU.
    """

    max_workers: int = 6
    verbose: bool = False
    max_trials: int | None = None
    device: str = "auto"
    gpu_workers: int = 1
    gpu_mps: str = "auto"

    def __post_init__(self) -> None:
        """Validate scheduling and debug limits.

        Raises
        ------
        ValueError
            If a setting is invalid.
        """
        if self.gpu_mps not in ("auto", "on", "off"):
            raise ValueError("gpu_mps must be 'auto', 'on' or 'off'")
        _positive("max_workers", self.max_workers, integer=True)
        _positive("gpu_workers", self.gpu_workers, integer=True)
        if self.max_trials is not None:
            _positive("max_trials", self.max_trials, integer=True)
        if not isinstance(self.verbose, bool):
            raise ValueError("verbose must be a bool")
        if not isinstance(self.device, str) or not (
            self.device in ("auto", "cpu") or self.device.startswith("cuda")
        ):
            raise ValueError("device must be 'auto', 'cpu' or 'cuda[:N]'")
ExecutionInput = Optional[ExecutionOptions | dict]
RegistrationParamsInput = Optional[MultiRoiRegistrationParams | dict]


def _option_values(
    option: object,
    model: type[
        BandSiloParams
        | ExecutionOptions
        | AnnotationOptions
        | MultiRoiRegistrationParams
        | SiloParams
        | SiloExecution
    ],
) -> dict:
    """Copy a typed option or validate a strictly scoped dictionary.

    Parameters
    ----------
    option : object
        An instance of model, a dict of its fields, or None.
    model : type
        The options class.

    Returns
    -------
    dict
        The field values of option; empty for None.

    Raises
    ------
    TypeError
        If a dict has unknown fields, or option is neither model, dict nor None.
    """
    if option is None:
        return {}
    if isinstance(option, model):
        return asdict(option)
    if isinstance(option, dict):
        allowed = {item.name for item in fields(model)}
        unknown = option.keys() - allowed
        if unknown:
            raise TypeError(f"Unknown {model.__name__} fields: {unknown}")
        return dict(option)
    raise TypeError(f"Expected {model.__name__}, dict, or None")


def resolve_registration_options(
    params: RegistrationParamsInput = None,
    execution: ExecutionInput = None,
) -> tuple[MultiRoiRegistrationParams, ExecutionOptions]:
    """Resolve registration science and execution options.

    Parameters
    ----------
    params : MultiRoiRegistrationParams, dict or None
        Scientific settings only; unknown fields raise TypeError.
    execution : ExecutionOptions, dict or None
        Run options.

    Returns
    -------
    tuple of MultiRoiRegistrationParams, ExecutionOptions
        Fresh validated objects.
    """
    return (
        MultiRoiRegistrationParams(**_option_values(params, MultiRoiRegistrationParams)),
        ExecutionOptions(**_option_values(execution, ExecutionOptions)),
    )
