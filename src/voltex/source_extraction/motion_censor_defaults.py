from __future__ import annotations


def motion_censor_defaults() -> dict[str, object]:
    """Return the canonical motion-censor parameters."""

    return {
        "motion_censor_enable": False,
        # Which signal censors: "online" (x/y offsets in the line headers), "raster" (recNegErr of
        # a GIAnT registration of the raster ROIs) or "auto": online for indicators that dim with
        # depolarization, where a dimmer frame is real signal, and raster for those that brighten.
        "motion_censor_source": "auto",
        # trial_table.h5 of the GIAnT registration, or its folder. Empty: the trial table in use.
        "motion_raster_registration": "",
        # Floor of the recNegErr scale (GIAnT: 0.005).
        "motion_raster_scale_floor": 0.005,
        # Samples without raster QC (trial not registered, file missing, NaN): "censor" or "keep".
        # Either way they are recorded in frame_info/motion_qc_missing.
        "motion_missing_qc": "censor",
        "motion_pixel_size_um": 0.25,
        "motion_median_window_s": 4,
        "motion_thresh": 2.5,
        "motion_scale_floor_um": 0.25,
        "motion_abs_max_um": 0,
        "motion_pad_s": 0.025,
        "motion_merge_gap_s": 0.05,
        "motion_discard_initial_s": 0,
        "motion_samples_per_cycle": 1,
        "motion_max_frac_censored": 0.25,
    }


__all__ = ["motion_censor_defaults"]
