from __future__ import annotations


def motion_censor_defaults() -> dict[str, object]:
    """Return the canonical motion-censor parameters."""

    return {
        "motion_censor_enable": False,
        # What censors. From a GIAnT registration of the raster ROIs: "tracking_error" (the frame
        # sits more than motion_tracking_thresh_px from the trial's median position: motion the
        # online correction did not follow) or "rec_neg_err" (GIAnT's rule on frame dimming).
        # "online": the x/y offsets in the line headers, no registration needed. "auto":
        # tracking_error for indicators that dim with depolarization, where a dim frame can be
        # signal, and rec_neg_err for those that brighten.
        "motion_censor_source": "auto",
        "motion_tracking_thresh_px": 3.0,
        # Threshold on the normalized recNegErr (GIAnT motion_thresh: 2.0, not in pixels).
        "motion_rec_neg_err_thresh": 2.0,
        # trial_table.h5 of the GIAnT registration, or its folder. Empty: the trial table in use.
        "motion_raster_registration": "",
        # Floor of the recNegErr scale (GIAnT: 0.005).
        "motion_raster_scale_floor": 0.005,
        # Samples without raster QC (trial not registered, file missing, NaN): "censor" or "keep".
        # Either way they are recorded in frame_info/motion_qc_missing.
        "motion_missing_qc": "censor",
        "motion_pixel_size_um": 0.25,
        "motion_median_window_s": 4,
        # Threshold of the "online" rule (normalized, not in pixels).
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
