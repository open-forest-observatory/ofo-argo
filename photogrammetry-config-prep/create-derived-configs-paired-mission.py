#!/usr/bin/env python3
"""
Generate derived Metashape configuration files from a base config and drone mission metadata from
two paired drone mssions.

For each pair of mission in the input GeoPackage, creates a YAML config file that overrides
the base config with mission-specific values. These include attributes which are the same as the
single mission case (photo paths, CRS, S3 download path) as well as attributes which correct for
variation in recorded altitudes between the two missions in the pair (apply_paired_altitude_offset,
paired_altitude_offset, lower_offset_folders, upper_offset_folders). The "s3_imagery_subset_path"
attribute is the S3 path of the composite's image metadata file, which lists the images to use.

*** NOTE: {composite_id}_images_subset.txt FILES ARE NO LONGER CREATED ***
This script used to upload a text file to S3 for each composite, listing the image IDs to use for
photogrammetry. It was removed because it duplicated the image_id column of the composite's image
metadata: {composite_id}/metadata-images/{composite_id}_image-metadata.gpkg. The configs now point to
that file instead. This means that:
* The image metadata must be on S3 before photogrammetry is run. Upload it with
  docker-workflow-utils/manually-run-utilities/generate_mission_pairs/upload_paired_metadata_by_project.py
* The workflows need an argo-workflow-utils image whose download_imagery.py can read GeoPackages.
* --skip-existing now looks for photogrammetry outputs, not the text file.
Text files from before this change are still on S3, because older configs refer to them.

Inputs, read from S3 unless local files are given:
* selected-composites-images.gpkg: the images in each composite, from S3_COMPOSITE_MISSIONS_PATH. This
  is an output of pair_missions.py, which only saves it to S3 if run with --s3-upload-composites-folder.
* metadata-missions-compiled.gpkg: metadata for the individual missions, from the folder(s) that the
  images came from (the source_mission_set column of the images file, e.g. missions_03).
The date that each S3 file was last modified is printed, to help notice if it is out of date.

Usage:
    # Edit the path constants below, then create configs for all composites:
    python create-derived-configs-paired-mission.py

    # Skip composites that already have photogrammetry outputs on S3, in PHOTOGRAMMETRY_SUBFOLDER.
    # Set OUTPUT_DIR_CONFIGS to a new folder first:
    python create-derived-configs-paired-mission.py --skip-existing

    # Use local files instead of S3 (either or both):
    python create-derived-configs-paired-mission.py \
        --local-images selected-composites-images.gpkg \
        --local-missions metadata-missions-compiled.gpkg

Dependencies: geopandas, pyyaml

Reading from S3 uses the js2s3 rclone remote, configured via environment variables (no config file needed):
* RCLONE_CONFIG_JS2S3_TYPE: Set to "s3"
* RCLONE_CONFIG_JS2S3_PROVIDER: S3 provider (e.g., "Other")
* RCLONE_CONFIG_JS2S3_ENDPOINT: S3 endpoint URL
* RCLONE_CONFIG_JS2S3_ENV_AUTH: Set to "true" to use AWS env vars for auth
* AWS_ACCESS_KEY_ID: S3 access key
* AWS_SECRET_ACCESS_KEY: S3 secret key
"""

import argparse
import copy
import math
import subprocess
import tempfile
from pathlib import Path

import geopandas as gpd
import pandas as pd
import yaml

# =============================================================================
# Configuration Constants
# =============================================================================

# Path to the base automate-metashape configuration YAML
BASE_CONFIG_PATH = Path(
    "/ofo-share/repos/derek/ofo-argo/photogrammetry-config-prep/config-prep-runs/composite-run_02/config-base.yml"
)

# Output directory for derived config files
OUTPUT_DIR_CONFIGS = Path(
    "/ofo-share/argo-data/argo-input/derek-paired-20261230/configs"
)
# The path, starting at the bucket, of the folder with each composite's metadata and photogrammetry
# outputs. The configs refer to the image metadata here to define which images to use.
S3_COMPOSITE_MISSIONS_PATH = "ofo-public/drone/mission-composites_01"

# File in S3_COMPOSITE_MISSIONS_PATH listing the images selected for every composite
COMPOSITE_IMAGES_FILENAME = "selected-composites-images.gpkg"

# File in each source mission folder with the metadata of all of its missions
MISSION_METADATA_FILENAME = "metadata-missions-compiled.gpkg"

# Subfolder of each composite's folder that --skip-existing checks for photogrammetry outputs
PHOTOGRAMMETRY_SUBFOLDER = "photogrammetry_01"

# S3 path prefix for the individual drone missions. The configs refer to each mission's folder:
# {S3_DRONE_PATH}/{source_mission_set}/{mission_id}
# The source_mission_set (e.g. missions_03) is a column of the composite images GeoPackage, so that
# the images always come from the same folder that was used to pair the missions.
# This assumes the standard OFO directory structure where the images are in the 'images/full'
# subfolder of each mission's folder
# Note: No remote prefix needed - just bucket/path format. The S3 credentials come from the
# cluster's s3-credentials Kubernetes secret.
S3_DRONE_PATH = "ofo-public/drone"

# rclone remote used to read metadata and list existing photogrammetry outputs
RCLONE_REMOTE = "js2s3"


# =============================================================================
# Helper Functions
# =============================================================================
def read_gpkg_from_s3(s3_path: str) -> gpd.GeoDataFrame:
    """
    Read a GeoPackage from S3, printing when it was last modified.

    Args:
        s3_path: S3 path (format: 'bucket/path/to/file.gpkg')

    Raises:
        subprocess.CalledProcessError: If the file doesn't exist or can't be downloaded
    """
    remote = f"{RCLONE_REMOTE}:{s3_path}"
    cmd = ["rclone", "lsf", "--format", "t", remote]
    result = subprocess.run(cmd, check=True, stdout=subprocess.PIPE, text=True)
    print(f"Reading {remote} (last modified {result.stdout.strip()})")

    # The download is deleted once it has been read
    with tempfile.TemporaryDirectory() as tmpdir:
        local_path = Path(tmpdir, Path(s3_path).name)
        subprocess.run(["rclone", "copyto", remote, str(local_path)], check=True)
        return gpd.read_file(local_path)


def read_mission_metadata(source_mission_sets: list[str]) -> gpd.GeoDataFrame:
    """
    Read the metadata of the individual missions in one or more source folders on S3.

    Args:
        source_mission_sets: Names of folders in S3_DRONE_PATH (e.g. ["missions_03"])
    """
    return pd.concat(
        [
            read_gpkg_from_s3(f"{S3_DRONE_PATH}/{name}/{MISSION_METADATA_FILENAME}")
            for name in source_mission_sets
        ],
        ignore_index=True,
    )


def list_processed_composites() -> set[str]:
    """
    List the composites that already have photogrammetry outputs on S3.

    Composites count as processed if they have a photogrammetry report in PHOTOGRAMMETRY_SUBFOLDER.

    Returns:
        Set of composite IDs

    Raises:
        subprocess.CalledProcessError: If the S3 listing fails
    """
    remote = f"{RCLONE_REMOTE}:{S3_COMPOSITE_MISSIONS_PATH}"
    cmd = [
        "rclone",
        "lsf",
        remote,
        "--recursive",
        "--files-only",
        "--max-depth",
        "4",
        "--include",
        f"*/{PHOTOGRAMMETRY_SUBFOLDER}/full/*_report.pdf",
    ]
    print(f"Listing already-processed composites in {remote}")
    result = subprocess.run(cmd, check=True, stdout=subprocess.PIPE, text=True)

    # Paths look like {composite_id}/photogrammetry_01/full/{composite_id}_report.pdf
    return {path.split("/")[0] for path in result.stdout.splitlines()}


def compute_utm_epsg(longitude: float, latitude: float) -> str:
    """
    Compute the UTM EPSG code for a given longitude/latitude.

    Args:
        longitude: Longitude in degrees (-180 to 180)
        latitude: Latitude in degrees (used to determine hemisphere)

    Returns:
        EPSG code string in format "EPSG::32XXX" (northern) or "EPSG::327XX" (southern)
    """
    zone = int(math.floor((longitude + 180) / 6)) + 1
    if latitude >= 0:
        epsg_code = 32600 + zone  # Northern hemisphere
    else:
        epsg_code = 32700 + zone  # Southern hemisphere
    return f"EPSG::{epsg_code}"


def parse_sub_mission_ids(sub_mission_ids_str: str, mission_id: str) -> list[str]:
    """
    Parse comma-separated sub-mission IDs and generate photo paths.

    Args:
        sub_mission_ids_str: Comma-separated string like "000002-01, 000002-02"
        mission_id: The parent mission ID (e.g., "000002")

    Returns:
        List of photo paths like ["__DOWNLOADED__/000002_images/000002-01", ...]
    """
    sub_ids = [s.strip() for s in sub_mission_ids_str.split(",")]
    return [f"__DOWNLOADED__/{mission_id}_images/{sub_id}" for sub_id in sub_ids]


def create_derived_config(
    base_config: dict,
    mission_id: str,
    photo_paths: list[str],
    project_crs: str,
    s3_download_path: str,
    altitude_offset: float,
    lower_offset_folders: list[str],
    upper_offset_folders: list[str],
    s3_imagery_subset_path: str,
) -> dict:
    """
    Create a derived config by applying mission-specific overrides to the base config.

    Args:
        base_config: The base configuration dictionary
        mission_id: Mission identifier
        photo_paths: List of photo directory paths
        project_crs: UTM EPSG code string
        s3_download_path: S3 rclone path for imagery download
        altitude_offset: The difference in meters requested between the upper and lower image sets
        lower_offset_folders: Include the images in this list of folders in the lower offset group
        upper_offset_folders: Include the images in this list of folders in the upper offset group
        s3_imagery_subset_path: Path to a file on S3 which lists the images to include

    Returns:
        New config dictionary with overrides applied
    """
    config = copy.deepcopy(base_config)
    config["project"]["photo_path"] = photo_paths
    config["project"]["project_crs"] = project_crs

    # Altitude adjustment parameters
    config["add_photos"]["apply_paired_altitude_offset"] = True
    config["add_photos"]["paired_altitude_offset"] = altitude_offset
    config["add_photos"]["lower_offset_folders"] = lower_offset_folders
    config["add_photos"]["upper_offset_folders"] = upper_offset_folders

    # Argo
    config["argo"]["s3_imagery_download"] = s3_download_path
    # Remove the previous name of this setting, in case the base config has it
    config["argo"].pop("s3_imagery_zip_download", None)
    config["argo"]["s3_imagery_subset_path"] = s3_imagery_subset_path

    return config


# =============================================================================
# Main Script
# =============================================================================


def main():
    parser = argparse.ArgumentParser(
        description="Create Metashape configs for paired (composite) missions."
    )
    parser.add_argument(
        "--skip-existing",
        action="store_true",
        help="Skip composites that already have photogrammetry outputs on S3.",
    )
    parser.add_argument(
        "--local-images",
        type=Path,
        help=f"Local {COMPOSITE_IMAGES_FILENAME} to use instead of the one on S3",
    )
    parser.add_argument(
        "--local-missions",
        type=Path,
        help=f"Local {MISSION_METADATA_FILENAME} to use instead of the one(s) on S3",
    )
    args = parser.parse_args()

    config_list_path = OUTPUT_DIR_CONFIGS / "config-list.txt"

    # A partial run would replace an earlier run's config list with only the new composites
    if args.skip_existing and config_list_path.exists():
        parser.error(
            f"{config_list_path} already exists and would be overwritten. "
            "Set OUTPUT_DIR_CONFIGS to a new folder when using --skip-existing."
        )

    processed_composites = list_processed_composites() if args.skip_existing else set()

    if args.local_images:
        print(f"Reading local file {args.local_images}")
        images_metadata_gdf = gpd.read_file(args.local_images)
    else:
        images_metadata_gdf = read_gpkg_from_s3(
            f"{S3_COMPOSITE_MISSIONS_PATH}/{COMPOSITE_IMAGES_FILENAME}"
        )
    if (
        "source_mission_set" not in images_metadata_gdf.columns
        or images_metadata_gdf["source_mission_set"].isna().any()
    ):
        parser.error(
            "The composite images have a missing or incomplete source_mission_set column. Recreate "
            "them with pair_missions.py."
        )

    if args.local_missions:
        print(f"Reading local file {args.local_missions}")
        mission_metadata_gdf = gpd.read_file(args.local_missions)
        if "source_mission_set" not in mission_metadata_gdf.columns:
            parser.error(
                f"{args.local_missions} has no source_mission_set column. Recreate it with "
                "compile_metadata.py."
            )
    else:
        mission_metadata_gdf = read_mission_metadata(
            sorted(images_metadata_gdf["source_mission_set"].unique())
        )

    # Mission IDs can be repeated across source folders, so look missions up by both
    sub_mission_ids = mission_metadata_gdf.set_index(
        ["source_mission_set", "mission_id"]
    )["sub_mission_ids"]

    images_by_pair = images_metadata_gdf.groupby("composite_id")

    # Load base configuration
    print(f"Loading base config from: {BASE_CONFIG_PATH}")
    with open(BASE_CONFIG_PATH) as f:
        base_config = yaml.safe_load(f)

    # Create output directories
    OUTPUT_DIR_CONFIGS.mkdir(parents=True, exist_ok=True)

    # Process each mission
    success_count = 0
    skipped_count = 0
    standard_config_filenames = []

    for paired_missions_id, included_images in images_by_pair:
        if paired_missions_id in processed_composites:
            skipped_count += 1
            continue

        # The image metadata on S3 defines which images to use. This replaces the
        # _images_subset.txt files that this script used to create (see the note at the top).
        s3_imagery_subset_path = f"{S3_COMPOSITE_MISSIONS_PATH}/{paired_missions_id}/metadata-images/{paired_missions_id}_image-metadata.gpkg"

        # Determine the mean altitude for the high and low mission sets. Note that Groupby.mean
        # works similarly to nanmean in that it excludes missing values. It is highly unlikely that
        # all values would be NaN, since that only occurs when all cameras for that gorup are not
        # aligned or do not have a valid DTM. In practice, ~1% are missing altitide.
        mean_altitudes = (
            included_images[["photogrammetry_altitude_agl", "mission_type"]]
            .groupby("mission_type")
            .mean()
        )

        altitude_difference = float(
            mean_altitudes.loc["hn", "photogrammetry_altitude_agl"]
            - mean_altitudes.loc["lo", "photogrammetry_altitude_agl"]
        )

        # The paired_mission_id is just the two mission IDs concatenated
        mission_id_hn, mission_id_lo = paired_missions_id.split("_")

        # Determine the folder that each mission came from, and its sub-mission IDs
        source_mission_sets = included_images.groupby("mission_id")[
            "source_mission_set"
        ].first()
        sub_mission_ids_lo = sub_mission_ids.loc[
            (source_mission_sets[mission_id_lo], mission_id_lo)
        ]
        sub_mission_ids_hn = sub_mission_ids.loc[
            (source_mission_sets[mission_id_hn], mission_id_hn)
        ]

        # Compute centroid for UTM zone calculation
        centroid = included_images.dissolve().centroid
        project_crs = compute_utm_epsg(centroid.x.values[0], centroid.y.values[0])

        # Generate photo paths from sub-mission IDs
        # Compute independent LO and HN photo paths for use in the altitude offset step.
        photo_paths_lo = parse_sub_mission_ids(
            str(sub_mission_ids_lo), str(mission_id_lo)
        )
        photo_paths_hn = parse_sub_mission_ids(
            str(sub_mission_ids_hn), str(mission_id_hn)
        )
        # The total photo paths is just the concatenation of the LO and HN ones
        photo_paths = photo_paths_lo + photo_paths_hn

        # Generate S3 download paths, in the folder that each mission's metadata came from
        s3_download_paths = [
            f"{S3_DRONE_PATH}/{source_mission_sets[mission_id]}/{mission_id}"
            for mission_id in [mission_id_lo, mission_id_hn]
        ]

        # Create derived config
        derived_config = create_derived_config(
            base_config,
            paired_missions_id,  # unused
            photo_paths,
            project_crs,
            s3_download_paths,
            altitude_offset=altitude_difference,
            lower_offset_folders=photo_paths_lo,
            upper_offset_folders=photo_paths_hn,
            s3_imagery_subset_path=s3_imagery_subset_path,
        )

        # Write the config file
        output_config_filename = f"{paired_missions_id}.yml"
        output_config_path = OUTPUT_DIR_CONFIGS / output_config_filename
        with open(output_config_path, "w") as f:
            yaml.dump(derived_config, f, default_flow_style=False, sort_keys=False)

        standard_config_filenames.append(output_config_filename)

        success_count += 1

    # Write config list file with priority and standard sections
    with open(config_list_path, "w") as f:
        f.write("# Standard-priority missions\n")
        for filename in standard_config_filenames:
            f.write(f"{filename}\n")
        f.write("\n")

    if args.skip_existing:
        print(f"Skipped {skipped_count} composites with photogrammetry outputs on S3")
    print(
        f"Successfully created {success_count} derived config files in: {OUTPUT_DIR_CONFIGS}"
    )
    print(f"  - Standard: {len(standard_config_filenames)}")
    print(f"Config list written to: {config_list_path}")


if __name__ == "__main__":
    main()
