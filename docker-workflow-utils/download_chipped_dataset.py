#!/usr/bin/env python3
"""
Download one pre-chipped dataset (per-view tree chips plus the per-tree metadata) from S3.

The data is expected to have been created by the multiview-training-data-prep workflow, which
writes the following for each drone-plot pair:
    {s3_folder}/{dataset_id}/{dataset_id}_matched-trees.gpkg
    {s3_folder}/{dataset_id}/chips/{mission_id}_images.zip  (one zip per constituent mission)

The metadata file is copied to --metadata-file. A different version of it, stored next to the original,
can be selected with --matched-trees-file-suffix. The chip zips are downloaded into --chips-dir,
extracted in place, and then deleted.

Usage:
    python3 /app/download_chipped_dataset.py \
        --s3-folder ofo-public/drone/training-data_01 \
        --dataset-id 000004_000005_0010 \
        --chips-dir /data/.../chips \
        --metadata-file /data/.../matched-trees.gpkg \
        [--mission-type {all,nadir,oblique}] \
        [--matched-trees-file-suffix _matched-trees.gpkg]

S3 credentials are read from the environment variables documented in rclone_utils.py.
"""

import argparse
import sys
from pathlib import Path

from rclone_utils import rclone, s3_remote, unzip_and_delete

MISSION_TYPES = ("all", "nadir", "oblique")
DEFAULT_MATCHED_TREES_FILE_SUFFIX = "_matched-trees.gpkg"
IMAGE_EXTS = {".png", ".jpg", ".jpeg"}


def chip_zip_pattern(dataset_id: str, mission_type: str) -> str:
    """
    Determine which chip zip files to download for a dataset.

    Args:
        dataset_id: The dataset ID as it appears on S3. Either `<drone_mission_id>_<plot_id>` for a
            single mission or `<drone_mission_id_nadir>_<drone_mission_id_oblique>_<plot_id>` for a
            paired mission.
        mission_type: One of 'all', 'nadir' or 'oblique'. Only paired missions can be subset; all
            chips are used for single-mission datasets.

    Raises:
        ValueError: If the mission type is invalid or the dataset ID has an unexpected format

    Returns:
        An rclone --include pattern selecting the zip files to download
    """
    if mission_type not in MISSION_TYPES:
        raise ValueError(
            f"Invalid mission type: {mission_type}. Must be one of {MISSION_TYPES}"
        )

    split_dataset = dataset_id.split("_")
    if len(split_dataset) not in (2, 3):
        raise ValueError(
            f"Unexpected dataset ID format: {dataset_id}. Expected "
            "<drone_mission_id>_<plot_id> or "
            "<drone_mission_id_nadir>_<drone_mission_id_oblique>_<plot_id>"
        )

    if mission_type == "all" or len(split_dataset) == 2:
        # Select all files
        return "*.zip"

    nadir_id, oblique_id, _ = split_dataset
    mission_id = nadir_id if mission_type == "nadir" else oblique_id
    return f"{mission_id}_images.zip"


def download_chipped_dataset(
    s3_folder: str,
    dataset_id: str,
    chips_dir: Path,
    metadata_file: Path,
    mission_type: str = "all",
    matched_trees_file_suffix: str = DEFAULT_MATCHED_TREES_FILE_SUFFIX,
) -> None:
    """
    Download the per-tree metadata and the chips for one dataset.

    Args:
        s3_folder: S3 folder containing one subfolder per dataset, starting with the bucket name
        dataset_id: The dataset ID (subfolder name on S3)
        chips_dir: Local folder that the chip zips are downloaded to and extracted in
        metadata_file: Local path to write the per-tree metadata (.gpkg) to
        mission_type: Which chips to download. See chip_zip_pattern().
        matched_trees_file_suffix: End of the metadata file's name on S3, after the dataset ID

    Raises:
        FileNotFoundError: If the metadata or any chips are missing after the download
    """
    # Compute this first so an invalid mission type fails before any download
    include_pattern = chip_zip_pattern(dataset_id, mission_type)
    dataset_s3_folder = f"{s3_folder.rstrip('/')}/{dataset_id}"

    # Per-tree metadata, linking the drone tree IDs to field attributes
    metadata_file.parent.mkdir(parents=True, exist_ok=True)
    rclone(
        "copyto",
        s3_remote(f"{dataset_s3_folder}/{dataset_id}{matched_trees_file_suffix}"),
        str(metadata_file),
    )
    if not metadata_file.is_file():
        raise FileNotFoundError(f"Metadata file not downloaded: {metadata_file}")
    print(f"[download] Metadata completed: {metadata_file}", flush=True)

    # Chipped imagery, stored as one zip per mission
    chips_dir.mkdir(parents=True, exist_ok=True)
    rclone(
        "copy",
        s3_remote(f"{dataset_s3_folder}/chips"),
        str(chips_dir),
        includes=[include_pattern],
        extra_flags=["--transfers", "2", "--checkers", "2"],
    )
    zip_files = sorted(chips_dir.glob("*.zip"))
    if not zip_files:
        raise FileNotFoundError(
            f"No chip zips matching '{include_pattern}' found in "
            f"{dataset_s3_folder}/chips"
        )
    print(f"[download] Downloaded {len(zip_files)} chip zip(s)", flush=True)

    # Extract each zip into the chips folder, then delete it
    for zip_file in zip_files:
        unzip_and_delete(str(zip_file), str(chips_dir))

    n_chips = sum(
        1
        for f in chips_dir.rglob("*")
        if f.is_file() and f.suffix.lower() in IMAGE_EXTS
    )
    if n_chips == 0:
        raise FileNotFoundError(f"No chip images found after extraction in {chips_dir}")
    print(f"[download] {n_chips} chips extracted to {chips_dir}", flush=True)


def parse_args():
    parser = argparse.ArgumentParser(
        description="Download one pre-chipped dataset (chips and per-tree metadata) from S3"
    )
    parser.add_argument(
        "--s3-folder",
        required=True,
        help="S3 folder containing one subfolder per dataset, starting with the bucket name",
    )
    parser.add_argument(
        "--dataset-id",
        required=True,
        help="The dataset ID, e.g. <drone_mission_id(s)>_<plot_id>",
    )
    parser.add_argument(
        "--chips-dir",
        required=True,
        type=Path,
        help="Local folder to download and extract the chips into",
    )
    parser.add_argument(
        "--metadata-file",
        required=True,
        type=Path,
        help="Local path to write the per-tree metadata (.gpkg) to",
    )
    parser.add_argument(
        "--mission-type",
        default="all",
        choices=MISSION_TYPES,
        help="Which chips to download. Only applies to paired-mission datasets. (default: %(default)s)",
    )
    parser.add_argument(
        "--matched-trees-file-suffix",
        default=DEFAULT_MATCHED_TREES_FILE_SUFFIX,
        help="End of the per-tree metadata file's name on S3, after the dataset ID. (default: %(default)s)",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    try:
        download_chipped_dataset(**vars(args))
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)
