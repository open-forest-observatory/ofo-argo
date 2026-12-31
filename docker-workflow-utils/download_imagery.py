#!/usr/bin/env python3
"""
Download and extract imagery zip files from S3 for photogrammetry workflow.

This script downloads zip files containing imagery from S3 using rclone,
extracts them to a project-specific directory, and cleans up the zip files
to save space.

Usage:
    python download_imagery.py

Environment Variables:
    IMAGERY_ZIP_URLS: JSON array of S3 paths to download (e.g., '["bucket/path/file.zip"]')
                      Paths should be in format 'bucket/path/to/file.zip' without remote prefix.
                      The S3 connection is configured via the credentials below.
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
from pathlib import Path

from rclone_utils import rclone, s3_remote, unzip_and_delete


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
    imagery_urls_json = os.environ.get("IMAGERY_ZIP_URLS", "[]")
    download_dir = os.environ.get("DOWNLOAD_DIR", "")

    # Validate required environment variables
    if not download_dir:
        print("ERROR: DOWNLOAD_DIR environment variable is required")
        sys.exit(1)

    # Parse URLs
    try:
        imagery_urls = json.loads(imagery_urls_json)
    except json.JSONDecodeError as e:
        print(f"ERROR: Failed to parse IMAGERY_ZIP_URLS as JSON: {e}")
        print(f"  Value: {imagery_urls_json}")
        sys.exit(1)

    if not isinstance(imagery_urls, list):
        print(
            f"ERROR: IMAGERY_ZIP_URLS must be a JSON array, got: {type(imagery_urls).__name__}"
        )
        sys.exit(1)

    if not imagery_urls:
        print("WARNING: No imagery paths provided, nothing to download")
        # Still create the directory and output the path for consistency
        os.makedirs(download_dir, exist_ok=True)
        print(f"DOWNLOAD_PATH={download_dir}")
        sys.exit(0)

    # Create download directory
    os.makedirs(download_dir, exist_ok=True)
    print(f"Download directory: {download_dir}")
    print(f"Paths to download: {len(imagery_urls)}")

    # Process each S3 path
    failed_paths = []
    for i, s3_path in enumerate(imagery_urls, 1):
        print(f"\n[{i}/{len(imagery_urls)}] Processing: {s3_path}")

        try:
            # Download the zip file
            zip_path = download_s3(s3_path, download_dir)

            # Determine extraction folder name (filename without .zip extension)
            filename = extract_filename_from_url(s3_path)
            if filename.lower().endswith(".zip"):
                folder_name = filename[:-4]
            else:
                folder_name = filename
            extract_dir = os.path.join(download_dir, folder_name)

            # Extract the zip file, then delete it to save space
            unzip_and_delete(zip_path, extract_dir)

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

    s3_imagery_subset_path = os.environ.get("S3_IMAGERY_SUBSET_PATH", "").strip('"')

    # Remove downloaded images not explicitly marked for inclusion if requested
    if s3_imagery_subset_path != "":
        # If a path to a file on S3 is provided, attempt to download the corresponding file.
        # This file is an image metadata GeoPackage, or a text file, listing the image IDs, which
        # are the filename, minus the extension. The image ID contains the mission ID and is
        # assumed to be unique across all files.
        images_subset_file = download_s3(s3_imagery_subset_path, download_dir)

        print(f"Trying to read from {images_subset_file}")
        # Read which image_ids to retain
        images_subset = read_image_ids(images_subset_file)

        # Read all downloaded files
        downloaded_files = [f for f in Path(download_dir).rglob("*") if f.is_file()]

        # Exclude any files not in the inclusion list
        files_to_delete = [f for f in downloaded_files if f.stem not in images_subset]

        print(f"Removing {len(files_to_delete)} files not in subset")
        for f in files_to_delete:
            os.remove(f)

    # Report results
    print("\n" + "=" * 60)
    if failed_paths:
        print(f"FAILED: {len(failed_paths)} of {len(imagery_urls)} downloads failed:")
        for s3_path in failed_paths:
            print(f"  - {s3_path}")
        sys.exit(1)
    else:
        print(f"SUCCESS: All {len(imagery_urls)} downloads completed")
        print(f"DOWNLOAD_PATH={download_dir}")
        sys.exit(0)


if __name__ == "__main__":
    main()
