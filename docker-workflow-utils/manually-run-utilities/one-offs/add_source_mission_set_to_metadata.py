#!/usr/bin/env python3
"""
One-off: add a source_mission_set column (e.g. "missions_03") to image metadata files that
were created before it was added during ingestion. compile_metadata.py requires it.

Updates these files on S3, overwriting them:
  - individual: {prefix}/{id}/metadata-images/{id}_image-metadata.gpkg
  - compiled:   {prefix}/metadata-images-compiled.gpkg (missions) or
                {prefix}/selected-composites-images.gpkg (composites)

With "--kinds images missions", also updates the equivalent mission metadata files:
  - individual: {prefix}/{id}/metadata-mission/{id}_mission-metadata.gpkg
  - compiled:   {prefix}/metadata-missions-compiled.gpkg (missions) or
                {prefix}/selected-composites-polygons.gpkg (composites)

The column is added to the existing GeoPackages in place, so everything else in them is
unchanged. The original of each file is saved to --backup-dir before it is overwritten.

Safe to re-run: files that already have the column with the same value are skipped. Files
that have it with any other value are reported as failures and left alone.

Usage:
    # Check what would change, without uploading:
    python add_source_mission_set_to_metadata.py \
        --bucket ofo-public \
        --prefix drone/missions_03 \
        --source-mission-set missions_03 \
        --kinds images missions \
        --dry-run

    # Update the files:
    python add_source_mission_set_to_metadata.py \
        --bucket ofo-public \
        --prefix drone/missions_03 \
        --source-mission-set missions_03 \
        --kinds images missions \
        --backup-dir /path/to/backup

For composites, use --prefix drone/mission-composites_01, but keep --source-mission-set as the
folder that the images came from (e.g. missions_03).

Options: --targets individual (or compiled) limits which files are updated, and --ids limits
the individual files to specific missions.

Requirements: boto3, and enough space in the temporary folder for about twice the size of the
compiled files (over 1 GB). If /tmp is too full, set TMPDIR to a folder with more space.

Environment variables:
    S3_ENDPOINT: S3 endpoint URL (for non-AWS S3)
    AWS_ACCESS_KEY_ID / S3_ACCESS_KEY: Access key
    AWS_SECRET_ACCESS_KEY / S3_SECRET_KEY: Secret key
"""

import argparse
import os
import shutil
import sqlite3
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

COLUMN = "source_mission_set"

# For each kind of metadata: the subfolder and suffix of individual files, and the possible names of
# the compiled file (for individual missions and for composites)
KINDS = {
    "images": (
        "metadata-images",
        "image-metadata.gpkg",
        ("metadata-images-compiled.gpkg", "selected-composites-images.gpkg"),
    ),
    "missions": (
        "metadata-mission",
        "mission-metadata.gpkg",
        ("metadata-missions-compiled.gpkg", "selected-composites-polygons.gpkg"),
    ),
}


def get_s3_client():
    """Create a boto3 S3 client from environment variables."""
    return boto3.client(
        "s3",
        endpoint_url=os.environ.get("S3_ENDPOINT"),
        aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID")
        or os.environ.get("S3_ACCESS_KEY"),
        aws_secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY")
        or os.environ.get("S3_SECRET_KEY"),
        # Slow down and retry if the server limits the rate of requests
        config=Config(retries={"mode": "adaptive", "max_attempts": 10}),
    )


def list_prefix(client, bucket, prefix):
    """List the names of the subfolders (IDs) and files directly under a prefix."""
    pages = client.get_paginator("list_objects_v2").paginate(
        Bucket=bucket, Prefix=f"{prefix}/", Delimiter="/"
    )
    folders, files = [], []
    for page in pages:
        folders += [f["Prefix"] for f in page.get("CommonPrefixes", [])]
        files += [f["Key"] for f in page.get("Contents", [])]
    return (
        sorted(folder.rstrip("/").split("/")[-1] for folder in folders),
        {file.split("/")[-1] for file in files},
    )


def add_column(path, value, backup_path=None):
    """
    Add the column to a GeoPackage in place, with the same value in every row.

    If backup_path is given, the original is copied there before it is changed.

    Returns True if the file was changed, or False if it already had the column with this value.

    Raises:
        ValueError: If the file already has the column with any other value
    """
    with closing(sqlite3.connect(path)) as con:
        # Spatial index triggers refer to these functions, which only exist in GDAL. They must be
        # defined for updates to run, but are not called unless a geometry or row ID changes.
        for function in ["ST_IsEmpty", "ST_MinX", "ST_MaxX", "ST_MinY", "ST_MaxY"]:
            con.create_function(function, 1, unexpected_call)

        tables = con.execute("SELECT table_name FROM gpkg_contents").fetchall()
        if len(tables) != 1:
            raise ValueError(f"expected 1 layer, found {len(tables)}")
        table = tables[0][0]

        columns = [row[1] for row in con.execute(f'PRAGMA table_info("{table}")')]
        if COLUMN in columns:
            existing = {
                row[0]
                for row in con.execute(f'SELECT DISTINCT {COLUMN} FROM "{table}"')
            }
            if existing <= {value}:
                return False
            raise ValueError(f"{COLUMN} already has other values: {existing}")

        if backup_path:
            backup_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, backup_path)

        with con:
            con.execute(f'ALTER TABLE "{table}" ADD COLUMN {COLUMN} TEXT')
            con.execute(f'UPDATE "{table}" SET {COLUMN} = ?', (value,))
        return True


def unexpected_call(_):
    """Stand in for a GDAL function that should never be called."""
    raise RuntimeError("Unexpected change to a geometry")


def process_file(client, bucket, key, value, backup_dir, dry_run):
    """Update one file on S3. Returns (status, key, message)."""
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            local_path = os.path.join(tmpdir, os.path.basename(key))
            client.download_file(bucket, key, local_path)

            backup_path = None if dry_run else Path(backup_dir, bucket, key)
            if not add_column(local_path, value, backup_path):
                return "already done", key, ""
            if dry_run:
                return "would update", key, ""

            client.upload_file(local_path, bucket, key)
            return "updated", key, ""
    except ClientError as e:
        if e.response["Error"]["Code"] in ("404", "NoSuchKey"):
            return "not found", key, ""
        return "failed", key, str(e)
    except Exception as e:
        return "failed", key, str(e)


def main():
    parser = argparse.ArgumentParser(
        description=f"Add a {COLUMN} column to existing metadata files on S3"
    )
    parser.add_argument("--bucket", required=True, help="S3 bucket (e.g. ofo-public)")
    parser.add_argument(
        "--prefix",
        required=True,
        help="S3 prefix containing the metadata (e.g. drone/missions_03)",
    )
    parser.add_argument(
        "--source-mission-set",
        required=True,
        help="Value for the column: the folder the images come from (e.g. missions_03)",
    )
    parser.add_argument(
        "--kinds",
        nargs="+",
        choices=list(KINDS),
        default=["images"],
        help="Kinds of metadata to update (default: images)",
    )
    parser.add_argument(
        "--targets",
        nargs="+",
        choices=["individual", "compiled"],
        default=["individual", "compiled"],
        help="Which files to update (default: both)",
    )
    parser.add_argument(
        "--ids", nargs="+", help="Only update individual files for these IDs"
    )
    parser.add_argument(
        "--backup-dir", help="Local folder for the original files (required to update)"
    )
    parser.add_argument("--workers", type=int, default=8, help="Files to do at once")
    parser.add_argument(
        "--dry-run", action="store_true", help="Check the files without uploading"
    )
    args = parser.parse_args()
    if not args.dry_run and not args.backup_dir:
        parser.error("Provide --backup-dir, or use --dry-run")

    client = get_s3_client()
    prefix = args.prefix.strip("/")

    all_ids, files = list_prefix(client, args.bucket, prefix)
    keys = []
    if "individual" in args.targets:
        ids = args.ids or all_ids
        for kind in args.kinds:
            folder, suffix, _ = KINDS[kind]
            keys += [f"{prefix}/{i}/{folder}/{i}_{suffix}" for i in ids]
    if "compiled" in args.targets:
        for kind in args.kinds:
            names = [name for name in KINDS[kind][2] if name in files]
            if not names:
                parser.error(f"No compiled {kind} file in {prefix}: {KINDS[kind][2]}")
            keys += [f"{prefix}/{name}" for name in names]
    print(f"Files to check: {len(keys)}")

    counts = Counter()
    with ThreadPoolExecutor(args.workers) as pool:
        results = pool.map(
            lambda key: process_file(
                client,
                args.bucket,
                key,
                args.source_mission_set,
                args.backup_dir,
                args.dry_run,
            ),
            keys,
        )
        for status, key, message in results:
            counts[status] += 1
            if status in ("failed", "not found"):
                print(f"{status.upper()}: {key} {message}")

    for status, count in sorted(counts.items()):
        print(f"{status}: {count}")
    if counts["failed"] or counts["not found"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
