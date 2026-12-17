"""Command-line entry point for SLAP2 voltage extraction."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

from .parameters.set_params import set_params
from .process_voltage import process_voltage


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Extract voltage traces from a SLAP2 session."
    )
    parser.add_argument("session", type=Path, help="SLAP2 session directory")
    parser.add_argument(
        "--save-directory",
        type=Path,
        default=None,
        help="Output directory; default is the session directory",
    )
    parser.add_argument(
        "--params",
        default=None,
        help="JSON text or path to a JSON/MAT parameter file",
    )
    parser.add_argument(
        "--indicator-name",
        default=None,
        help="Indicator name; otherwise infer it from acquisition metadata",
    )
    parser.add_argument(
        "--polarity",
        type=int,
        choices=(-1, 1),
        default=None,
        help="Voltage indicator polarity; must agree with a recognized indicator prefix",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace an existing experiment_summary.h5",
    )
    parser.add_argument(
        "--rebuild-trial-table",
        action="store_true",
        help="Rebuild trial_table.h5 instead of reusing it",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(argv)
    params = set_params("Voltage", args.params)
    if args.indicator_name is not None:
        params["indicator_name"] = args.indicator_name
    if args.polarity is not None:
        params["polarity"] = args.polarity
    if args.overwrite:
        params["overwrite"] = True

    summary, _, _ = process_voltage(
        args.session,
        args.save_directory,
        params_in=params,
        show_params_gui=False,
        existing_trial_table=(
            "rebuild" if args.rebuild_trial_table else "reuse"
        ),
    )
    print(f"Voltage summary written to {summary['output_path']}")


if __name__ == "__main__":
    main()