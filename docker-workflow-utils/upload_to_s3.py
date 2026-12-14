#!/usr/bin/env python3
"""
Upload a local file or folder to S3 with rclone, then optionally delete a local folder.

Usage:
    python3 /app/upload_to_s3.py <local_path> <s3_dest> \
        [--include PATTERN ...] [--sync] [--cleanup-dir DIR]

Arguments:
    local_path: Local file or folder to upload
    s3_dest: Destination on S3, starting with the bucket name. If local_path is a folder, its
        contents are copied into this folder. If it is a file, this is the destination file path.
    --include: rclone filter pattern, may be repeated. Only applies when uploading a folder.
    --sync: Use `rclone sync`, making the destination match the source. This deletes any
        files at the destination that are not present locally. Only applies to folders.
    --cleanup-dir: A local folder to delete after a successful upload

S3 credentials are read from the environment variables documented in rclone_utils.py.
"""

import argparse
import shutil
import sys
from pathlib import Path
from typing import List, Optional

from rclone_utils import UPLOAD_FLAGS, rclone, s3_remote


def upload_to_s3(
    local_path: Path,
    s3_dest: str,
    include: Optional[List[str]] = None,
    sync: bool = False,
    cleanup_dir: Optional[Path] = None,
) -> None:
    """
    Upload a local file or folder to S3, then optionally delete a local folder.

    Args:
        local_path: Local file or folder to upload
        s3_dest: Destination on S3, starting with the bucket name
        include: rclone --include filter patterns. Only applies to folders.
        sync: Use `rclone sync` rather than `rclone copy`. Only applies to folders.
        cleanup_dir: Local folder to delete after the upload succeeds

    Raises:
        FileNotFoundError: If local_path does not exist
        ValueError: If folder-only options are used when uploading a single file
    """
    include = include or []

    if local_path.is_dir():
        subcommand = "sync" if sync else "copy"
        rclone(
            subcommand,
            str(local_path),
            s3_remote(s3_dest),
            includes=include,
            extra_flags=["--transfers", "8", "--checkers", "8"] + UPLOAD_FLAGS,
        )
    elif local_path.is_file():
        if include or sync:
            raise ValueError("--include and --sync can only be used with a folder")
        rclone("copyto", str(local_path), s3_remote(s3_dest), extra_flags=UPLOAD_FLAGS)
    else:
        raise FileNotFoundError(f"Local path to upload does not exist: {local_path}")
    print(f"[upload] Upload successful: {local_path} -> {s3_dest}", flush=True)

    if cleanup_dir is not None:
        print(f"[cleanup] Removing local directory: {cleanup_dir}", flush=True)
        shutil.rmtree(cleanup_dir, ignore_errors=True)
        print("[cleanup] Done", flush=True)


def parse_args():
    parser = argparse.ArgumentParser(
        description="Upload a local file or folder to S3, then optionally delete a local folder"
    )
    parser.add_argument("local_path", type=Path, help="Local file or folder to upload")
    parser.add_argument(
        "s3_dest", help="Destination on S3, starting with the bucket name"
    )
    parser.add_argument(
        "--include",
        action="append",
        help="rclone filter pattern selecting files to upload. May be repeated. Folders only.",
    )
    parser.add_argument(
        "--sync",
        action="store_true",
        help="Use `rclone sync`, deleting destination files not present locally. Folders only.",
    )
    parser.add_argument(
        "--cleanup-dir",
        type=Path,
        help="Local folder to delete after a successful upload",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    try:
        upload_to_s3(**vars(args))
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)
