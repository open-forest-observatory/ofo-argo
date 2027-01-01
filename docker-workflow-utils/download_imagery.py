#!/usr/bin/env python3
"""
Download imagery from S3 for photogrammetry workflow.

The imagery to download is specified as S3 paths to mission folders (e.g.
ofo-public/drone/missions_03/000001). The images in {mission folder}/images/full/ are downloaded to
{DOWNLOAD_DIR}/{mission_id}_images/, where the mission ID is the name of the mission folder.

For backward compatibility, paths to zip files of images are also accepted. See download_zip().

Usage:
    python download_imagery.py

Environment Variables:
    IMAGERY_PATHS: JSON array of S3 paths of mission folders to download the images of (e.g.,
                   '["ofo-public/drone/missions_03/000001"]'), without a remote prefix. The S3
                   connection is configured via the credentials below.
    IMAGERY_ZIP_URLS: Previous name of IMAGERY_PATHS, only used if IMAGERY_PATHS is not set
    DOWNLOAD_DIR: Directory for downloads (e.g., '{TEMP_WORKING_DIR}/{workflow_name}/{iteration_id}/photogrammetry/downloaded-raw-imagery')
    S3_PROVIDER: S3 provider for rclone (e.g., 'Ceph', 'AWS')
    S3_ENDPOINT: S3 endpoint URL
    S3_ACCESS_KEY: S3 access key ID
    S3_SECRET_KEY: S3 secret access key
    S3_IMAGERY_SUBSET_PATH: Optional S3 path to a file listing the images to retain, either an
                            image metadata GeoPackage or a text file of image IDs

Output:
    Prints the download directory path to stdout on success.
    Exits with non-zero status on failure.
"""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional, Set

from rclone_utils import (list_s3_files, rclone, s3_folder_exists, s3_remote,
                          unzip_and_delete)

# Folder within each mission folder on S3 that contains the images
IMAGES_SUBFOLDER = "images/full"

# Suffix added to the mission ID to name the local folder of images. Photogrammetry configs and
# camera labels refer to this name, so it must not change.
LOCAL_FOLDER_SUFFIX = "_images"

# Number of images to download at once
IMAGE_TRANSFERS = 16


def extract_filename_from_url(url: str) -> str:
    """
    Extract the filename from an S3 path.

    Args:
        url: S3 path in format 'bucket/path/to/file.zip'

    Returns:
        The filename (e.g., 'file.zip')
    """
    # Path format: bucket/path/to/filename.zip
    # Extract the last path component
    return url.rstrip("/").split("/")[-1]


def download_s3(s3_path: str, download_dir: str) -> str:
    """
    Download a file from S3 using rclone.

    Args:
        s3_path: S3 path to download (format: 'bucket/path/to/file.zip')
        download_dir: Local directory to download to

    Returns:
        Local path to the downloaded file

    Raises:
        subprocess.CalledProcessError: If download fails
    """
    filename = extract_filename_from_url(s3_path)
    local_path = os.path.join(download_dir, filename)

    print(f"Downloading: {s3_path}")
    print(f"  -> {local_path}")

    rclone(
        "copyto",
        s3_remote(s3_path),
        local_path,
        extra_flags=["--transfers", "8", "--checkers", "8"],
    )

    # Verify download succeeded
    if not os.path.exists(local_path):
        raise FileNotFoundError(f"Download completed but file not found: {local_path}")

    file_size = os.path.getsize(local_path)
    print(f"  Downloaded: {file_size / (1024*1024):.1f} MB")

    return local_path


def download_images(
    s3_folder: str, local_dir: str, image_ids: Optional[Set[str]] = None
) -> None:
    """
    Download a folder of individual images from S3, keeping its subfolder structure.

    Args:
        s3_folder: S3 path of the folder (format: 'bucket/path/to/folder')
        local_dir: Local directory to download to. Created if it does not exist.
        image_ids: If given, only download the images with these IDs (filenames without extension)

    Raises:
        subprocess.CalledProcessError: If any image fails to download
    """
    os.makedirs(local_dir, exist_ok=True)
    flags = ["--transfers", str(IMAGE_TRANSFERS), "--checkers", str(IMAGE_TRANSFERS)]

    with tempfile.TemporaryDirectory() as tmpdir:
        if image_ids is not None:
            all_files = list_s3_files(s3_folder)
            files = [f for f in all_files if Path(f).stem in image_ids]
            print(f"  In subset: {len(files)} of {len(all_files)} files")
            if not files:
                return
            # The raw version of this flag doesn't treat any characters in the paths as special
            list_path = Path(tmpdir, "files.txt")
            list_path.write_text("\n".join(files) + "\n")
            flags += ["--files-from-raw", str(list_path)]

        rclone("copy", s3_remote(s3_folder), local_dir, extra_flags=flags)

    n_files = sum(1 for f in Path(local_dir).rglob("*") if f.is_file())
    print(f"  Downloaded: {n_files} files")


def download_mission(
    mission_path: str, download_dir: str, image_ids: Optional[Set[str]] = None
) -> None:
    """
    Download the images of a mission from S3.

    Args:
        mission_path: S3 path of the mission folder (e.g., 'ofo-public/drone/missions_03/000001')
        download_dir: Local directory in which to create the mission's folder of images
        image_ids: If given, only download the images with these IDs

    Raises:
        FileNotFoundError: If the mission has no folder of images
        subprocess.CalledProcessError: If any image fails to download
    """
    images_path = f"{mission_path}/{IMAGES_SUBFOLDER}"
    if not s3_folder_exists(images_path):
        raise FileNotFoundError(f"No images found in {images_path}")

    mission_id = extract_filename_from_url(mission_path)
    local_dir = os.path.join(download_dir, f"{mission_id}{LOCAL_FOLDER_SUFFIX}")
    download_images(images_path, local_dir, image_ids)


def download_zip(
    zip_path: str, download_dir: str, image_ids: Optional[Set[str]] = None
) -> None:
    """
    Download the images of a mission from S3, given the path of a zip file of them.

    BACKWARD COMPATIBILITY ONLY: this is for configs created when the imagery location was specified
    as a zip file, and for imagery that is only on S3 as a zip file. New configs should specify the
    mission folder instead. Once all imagery is unzipped on S3 and no configs refer to zip files,
    this function can be removed.

    If the images are also available unzipped, in a folder alongside the zip file, those are
    downloaded instead. Both ways produce the same local folder of images as download_mission().

    Args:
        zip_path: S3 path of the zip file (e.g.,
            'ofo-public/drone/missions_03/000001/images/000001_images.zip')
        download_dir: Local directory in which to create the mission's folder of images
        image_ids: If given, only download the images with these IDs, if they are available
            unzipped. A zip file can only be downloaded whole.

    Raises:
        subprocess.CalledProcessError: If the download or extraction fails
    """
    # The name of the zip file, without its extension, is already {mission_id}_images
    folder_name = extract_filename_from_url(zip_path)[: -len(".zip")]
    local_dir = os.path.join(download_dir, folder_name)

    unzipped_path = f"{os.path.dirname(zip_path)}/{os.path.basename(IMAGES_SUBFOLDER)}"
    if s3_folder_exists(unzipped_path):
        print(f"Using unzipped images in {unzipped_path}")
        download_images(unzipped_path, local_dir, image_ids)
    else:
        print(f"No unzipped images in {unzipped_path}. Using zip file.")
        local_zip_path = download_s3(zip_path, download_dir)

        # Extract the zip file, then delete it to save space
        unzip_and_delete(local_zip_path, local_dir)


def read_image_ids(path: str) -> set[str]:
    """
    Read the IDs of the images to retain.

    Args:
        path: Path to either an image metadata GeoPackage with an image_id column, or a text file
            with one image ID per line

    Returns:
        Set of image IDs
    """
    if path.endswith(".gpkg"):
        # A GeoPackage is an SQLite database, so this doesn't need any geospatial dependencies
        with sqlite3.connect(path) as con:
            (table,) = con.execute("SELECT table_name FROM gpkg_contents").fetchone()
            return {row[0] for row in con.execute(f'SELECT image_id FROM "{table}"')}

    with open(path, "r") as f:
        return {line.strip() for line in f if line.strip()}


def main() -> None:
    """Main entry point for download script."""
    print("=" * 60)
    print("Starting imagery download")
    print("=" * 60)

    # Get environment variables
    # IMAGERY_ZIP_URLS is for backward compatibility with older versions of the workflows
    imagery_paths_json = os.environ.get(
        "IMAGERY_PATHS", os.environ.get("IMAGERY_ZIP_URLS", "[]")
    )
    download_dir = os.environ.get("DOWNLOAD_DIR", "")

    # Validate required environment variables
    if not download_dir:
        print("ERROR: DOWNLOAD_DIR environment variable is required")
        sys.exit(1)

    # Parse paths
    try:
        imagery_paths = json.loads(imagery_paths_json)
    except json.JSONDecodeError as e:
        print(f"ERROR: Failed to parse IMAGERY_PATHS as JSON: {e}")
        print(f"  Value: {imagery_paths_json}")
        sys.exit(1)

    if not isinstance(imagery_paths, list):
        print(
            f"ERROR: IMAGERY_PATHS must be a JSON array, got: {type(imagery_paths).__name__}"
        )
        sys.exit(1)

    if not imagery_paths:
        print("WARNING: No imagery paths provided, nothing to download")
        # Still create the directory and output the path for consistency
        os.makedirs(download_dir, exist_ok=True)
        print(f"DOWNLOAD_PATH={download_dir}")
        sys.exit(0)

    # Create download directory
    os.makedirs(download_dir, exist_ok=True)
    print(f"Download directory: {download_dir}")
    print(f"Paths to download: {len(imagery_paths)}")

    # If a path to a subset file on S3 is provided, read which images to retain. This file is an
    # image metadata GeoPackage, or a text file, listing the image IDs, which are the filename, minus
    # the extension. The image ID contains the mission ID and is assumed to be unique across all files.
    s3_imagery_subset_path = os.environ.get("S3_IMAGERY_SUBSET_PATH", "").strip('"')
    images_subset = None
    if s3_imagery_subset_path != "":
        images_subset_file = download_s3(s3_imagery_subset_path, download_dir)
        print(f"Trying to read from {images_subset_file}")
        images_subset = read_image_ids(images_subset_file)
        print(f"Images in subset: {len(images_subset)}")

    # Process each S3 path
    failed_paths = []
    for i, s3_path in enumerate(imagery_paths, 1):
        print(f"\n[{i}/{len(imagery_paths)}] Processing: {s3_path}")

        try:
            path = s3_path.rstrip("/")
            if path.lower().endswith(".zip"):
                # For backward compatibility only. New configs should specify mission folders.
                download_zip(path, download_dir, images_subset)
            else:
                download_mission(path, download_dir, images_subset)

            print(f"  Successfully processed: {s3_path}")

        except subprocess.CalledProcessError as e:
            print(f"ERROR: Command failed for {s3_path}: {e}")
            failed_paths.append(s3_path)
        except FileNotFoundError as e:
            print(f"ERROR: File not found for {s3_path}: {e}")
            failed_paths.append(s3_path)
        except Exception as e:
            print(f"ERROR: Unexpected error for {s3_path}: {e}")
            failed_paths.append(s3_path)

    # Remove downloaded files not in the subset, if there is one. These are the images that came from
    # zip files, which can only be downloaded whole, and the subset file itself.
    if images_subset is not None:
        # Read all downloaded files
        downloaded_files = [f for f in Path(download_dir).rglob("*") if f.is_file()]

        # Exclude any files not in the inclusion list
        files_to_delete = [f for f in downloaded_files if f.stem not in images_subset]

        print(f"Removing {len(files_to_delete)} files not in subset")
        for f in files_to_delete:
            os.remove(f)

        n_missing = len(images_subset - {f.stem for f in downloaded_files})
        if n_missing > 0:
            print(f"WARNING: {n_missing} images in the subset were not found")

    # Report results
    print("\n" + "=" * 60)
    if failed_paths:
        print(f"FAILED: {len(failed_paths)} of {len(imagery_paths)} downloads failed:")
        for s3_path in failed_paths:
            print(f"  - {s3_path}")
        sys.exit(1)
    else:
        print(f"SUCCESS: All {len(imagery_paths)} downloads completed")
        print(f"DOWNLOAD_PATH={download_dir}")
        sys.exit(0)


if __name__ == "__main__":
    main()
