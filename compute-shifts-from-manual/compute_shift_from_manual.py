"""Collect the final per-pair shift files based on a manual review of the registration results.

Takes the per-pair-data folder and a CSV with "Drone mission", "Ground plot", "Status", and
"Photogrammetry ID" columns.
Each row is matched to the subfolders of the input folder named
<drone mission>-<ground plot, zero-padded to 4 digits>-*. Depending on the status:
    * Good: the automatically computed <*_shift.csv> in the subfolder is used directly
    * Manually shifted: the subfolder must contain exactly one <*_shifted.gpkg> with a matching
      unshifted <*.gpkg> of the same stem. The shift between them is computed with
      compute_relative_translation. A "method" column set to "manual" is added.
    * No viable shift: a placeholder file is written with a "method" column set to
      "manual: no viable shift". The format will be determined later.
Manual and no-viable-shift files also get a "date" column with the date (YYYY-MM-DD) the script
was run.
Rows with any other status are skipped with a warning. Each shift file is written to
<output folder>/<drone mission>/<photogrammetry ID>/ground-reference-shifts/<drone mission>_<ground plot, zero-padded to 4 digits>_ground-reference-shift.csv
which matches the layout of the ground-reference shifts on S3.
"""

import argparse
import shutil
import warnings
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from tree_registration_and_matching.utils import compute_relative_translation

GOOD = "Good"
MANUALLY_SHIFTED = "Manually shifted"
NO_VIABLE_SHIFT = "No viable shift"
SHIFTED_SUFFIX = "_shifted"
MANUAL_METHOD = "manual"
NO_VIABLE_SHIFT_METHOD = "manual: no viable shift"


def find_manually_shifted_pair(subfolder: Path) -> tuple[Path, Path]:
    """Return the (reference, shifted) paths in a subfolder, or raise if there isn't exactly one."""
    shifted_files = sorted(subfolder.glob(f"*{SHIFTED_SUFFIX}.gpkg"))
    if len(shifted_files) != 1:
        raise FileNotFoundError(
            f"Expected exactly one *{SHIFTED_SUFFIX}.gpkg in {subfolder}, found "
            f"{[f.name for f in shifted_files]}"
        )
    shifted_file = shifted_files[0]
    reference_file = shifted_file.with_name(
        shifted_file.stem.removesuffix(SHIFTED_SUFFIX) + ".gpkg"
    )
    if not reference_file.is_file():
        raise FileNotFoundError(
            f"Found {shifted_file} but not the corresponding unshifted file {reference_file}"
        )
    return reference_file, shifted_file


def find_auto_shift_file(subfolder: Path) -> Path:
    """Return the automatically computed shift file in a subfolder."""
    shift_files = sorted(subfolder.glob("*_shift.csv"))
    if len(shift_files) != 1:
        raise FileNotFoundError(
            f"Expected exactly one *_shift.csv in {subfolder}, found "
            f"{[f.name for f in shift_files]}"
        )
    return shift_files[0]


def write_no_viable_shift_placeholder(output_file: Path, run_date: str) -> None:
    """Write a placeholder for a pair with no viable shift. The format is not final yet."""
    pd.DataFrame(
        [
            {
                "estimated_shift_x": np.nan,
                "estimated_shift_y": np.nan,
                "shift_CRS": None,
                "method": NO_VIABLE_SHIFT_METHOD,
                "date": run_date,
            }
        ]
    ).to_csv(output_file, index=False)


def main(per_pair_folder: Path, status_csv: Path, output_folder: Path) -> None:
    """Write the final shift file for every reviewed drone-plot pair, based on its review status.

    Each row of the status CSV is matched to the subfolders of per_pair_folder named
    <drone mission>-<ground plot, zero-padded to 4 digits>-*. For each matching subfolder, a shift
    file is written to
    <output_folder>/<drone mission>/<photogrammetry ID>/ground-reference-shifts/<drone mission>_<ground plot>_ground-reference-shift.csv
    The contents depend on the status:
        * Good: a copy of the automatically computed *_shift.csv in the subfolder
        * Manually shifted: the shift between the subfolder's *_shifted.gpkg and the unshifted
          .gpkg of the same stem. A warning is raised if it matches the automatic shift, since the
          shifted file may not have been manually edited. A "method" column set to "manual" and a
          "date" column with the date the script was run are added.
        * No viable shift: a placeholder with empty shift values, a "method" column set to
          "manual: no viable shift" and a "date" column with the date the script was run
    Rows with any other status are skipped with a warning.

    Args:
        per_pair_folder (Path): Folder with one subfolder of registration results per pair
        status_csv (Path): CSV with "Drone mission", "Ground plot", "Status" and
            "Photogrammetry ID" columns
        output_folder (Path): Folder to write the shift files to. Created if it does not exist.

    Raises:
        FileNotFoundError: If no subfolder matches a row, or a subfolder does not contain exactly
            one of the files needed for its status
        ValueError: If two subfolders would write the same output file
    """
    status_df = pd.read_csv(
        status_csv, dtype={"Drone mission": str, "Ground plot": int}
    )
    status_df["Status"] = status_df["Status"].str.strip()
    status_df["Photogrammetry ID"] = status_df["Photogrammetry ID"].str.strip()

    unknown = status_df[
        ~status_df["Status"].isin([GOOD, MANUALLY_SHIFTED, NO_VIABLE_SHIFT])
    ]
    if len(unknown) > 0:
        warnings.warn(
            f"Skipping {len(unknown)} rows with unrecognized statuses: "
            f"{unknown['Status'].value_counts(dropna=False).to_dict()}"
        )

    output_folder.mkdir(parents=True, exist_ok=True)
    written = {}
    run_date = date.today().isoformat()

    for _, row in status_df.drop(unknown.index).iterrows():
        mission = row["Drone mission"]
        plot = row["Ground plot"]
        status = row["Status"]
        photogrammetry_id = row["Photogrammetry ID"]

        subfolders = sorted(
            p for p in per_pair_folder.glob(f"{mission}-{plot:04d}-*") if p.is_dir()
        )
        if len(subfolders) == 0:
            raise FileNotFoundError(
                f"No subfolder of {per_pair_folder} matches {mission}-{plot:04d}"
            )

        for subfolder in subfolders:
            output_file = (
                output_folder
                / mission
                / photogrammetry_id
                / "ground-reference-shifts"
                / f"{mission}_{plot:04d}_ground-reference-shift.csv"
            )
            if output_file in written:
                raise ValueError(
                    f"{subfolder} and {written[output_file]} would both write {output_file}"
                )
            written[output_file] = subfolder
            output_file.parent.mkdir(exist_ok=True, parents=True)

            if status == GOOD:
                shutil.copyfile(find_auto_shift_file(subfolder), output_file)
            elif status == MANUALLY_SHIFTED:
                reference_file, shifted_file = find_manually_shifted_pair(subfolder)
                try:
                    shift = compute_relative_translation(reference_file, shifted_file)
                except ValueError:
                    warnings.warn(
                        f"The manual shift for {subfolder.name} is not consistent for all trees"
                    )

                # The automated registration also writes a *_shifted.gpkg, so flag the case where
                # the file appears not to have been manually edited.
                auto_shift = pd.read_csv(find_auto_shift_file(subfolder)).iloc[0]
                if np.allclose(
                    shift.loc[0, ["estimated_shift_x", "estimated_shift_y"]].astype(
                        float
                    ),
                    auto_shift[["estimated_shift_x", "estimated_shift_y"]].astype(
                        float
                    ),
                    atol=1e-3,
                ):
                    warnings.warn(
                        f"The manual shift for {subfolder.name} is the same as the automatically "
                        "computed one. Was the shifted file edited?"
                    )
                shift["method"] = MANUAL_METHOD
                shift["date"] = run_date
                shift.to_csv(output_file, index=False)
            else:
                write_no_viable_shift_placeholder(output_file, run_date)

    print(f"Wrote {len(written)} shift files to {output_folder}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("per_pair_folder", type=Path, help="The per-pair-data folder")
    parser.add_argument(
        "status_csv",
        type=Path,
        help="CSV with 'Drone mission', 'Ground plot', 'Status', 'Photogrammetry ID' columns",
    )
    parser.add_argument(
        "output_folder", type=Path, help="Where to write the shift files"
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    main(
        args.per_pair_folder,
        args.status_csv,
        args.output_folder,
    )
