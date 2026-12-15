# GIAnT's raster registration inside VOLTex

This folder is GIAnT-Python's `MultiRoiRegistration` and the modules it needs, so that VOLTex registers raster ROIs without GIAnT-Python being installed. Use it through `voltex.registration.register_raster_rois`.

- Source: https://github.com/AllenNeuralDynamics/GIAnT-Python, branch `dev`, commit `0c178c15eba944e93fb62d92715ac39cbbab6a11` (version 0.1.14), copied on 2026-12-15.
- Licence: MIT, copyright Neural Dynamics accelerator at the Allen Institute (`LICENSE` in this folder).

## What is here

| Here | In GIAnT-Python (`src/giant_python/`) | Changed? |
|---|---|---|
| `registration/` (all files, with `stats/`) | `registration/` | no |
| `pipeline/register.py`, `pipeline/reg_stats.py` | same | no |
| `io/hdf5.py`, `io/trial_table.py`, `io/slap2_raster.py`, `io/slap2.py` | same | no |
| `models/trial_table.py` | same | no |
| `parallel.py` | same | no |
| `extraction/raster/alignment.py` | same | no (needed by `registration/stats/session.py`) |
| `models/params.py` | same | reduced to the registration settings: `MultiRoiRegistrationParams`, `ExecutionOptions`, `resolve_registration_options` and their helpers, each unchanged. The band and SILo settings are left out. |
| `__init__.py` of `pipeline`, `io`, `models`, `extraction` | same | empty here, so nothing outside this list is imported |
| `__init__.py` (this folder) | `__init__.py` | holds only the version string, which `register.py` writes into `align_params/implementation` |

36 files, about 14,400 lines. Every import between these files is relative, so the copies run unchanged under `voltex._giant`.

## Checked

On the first 12 s of 891836_2026-11-23 (both DMDs, four trial-paths) this copy writes `motionDSr`, `motionDSc`, `recNegErr` and `DSframes` equal to those of GIAnT-Python run directly (largest difference 0).

## Updating to a newer GIAnT-Python

Copy the same files from the new commit over these, redo the reduction of `models/params.py` (keep the names listed above), leave the empty `__init__.py` files as they are, change the commit here and in `__init__.py`, and run the check above again. GIAnT's own tests are not copied; they stay with GIAnT-Python.

## Taking it out again (for a Code Ocean capsule that links to the GIAnT registration capsule)

Delete this folder and `voltex/registration.py`, remove `torch`, `joblib`, `threadpoolctl` and `tqdm` from `pyproject.toml`, and remove the registration step from `process_voltage`. The censoring code reads any GIAnT registration through `motion_raster_registration` and needs nothing from here.
