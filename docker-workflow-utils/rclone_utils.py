"""
Shared helpers for transferring data to and from S3 with rclone.

The S3 connection is configured with rclone's on-the-fly backend syntax (`:s3:`), using
settings read from the following environment variables. This avoids needing a pre-configured
rclone remote.

Environment Variables:
    S3_PROVIDER: S3 provider for rclone (e.g., 'Ceph', 'AWS')
    S3_ENDPOINT: S3 endpoint URL
    S3_ACCESS_KEY: S3 access key ID
    S3_SECRET_KEY: S3 secret access key
"""

import os
import subprocess
from typing import Dict, Iterable, List

# Flags applied to every rclone transfer for robustness and progress logging
COMMON_FLAGS = [
    "--retries",
    "5",
    "--retries-sleep",
    "15s",
    "--stats",
    "15s",
    "--stats-log-level",
    "NOTICE",
]

# Exit code that rclone uses when a directory is not found
RCLONE_DIR_NOT_FOUND = 3

# Flags that improve throughput and reliability when uploading large files
UPLOAD_FLAGS = [
    "--s3-upload-cutoff",
    "200Mi",
    "--s3-chunk-size",
    "100Mi",
    "--s3-upload-concurrency",
    "4",
]


def get_s3_env() -> Dict[str, str]:
    """
    Build the environment for rclone commands, adding the S3 connection settings.

    The settings are passed as RCLONE_S3_* environment variables, which are equivalent to the
    --s3-* command-line flags. Using the environment keeps the credentials out of the command line,
    so they are not exposed in process listings or error messages.
    """
    env = os.environ.copy()
    env.update(
        {
            "RCLONE_S3_PROVIDER": os.environ.get("S3_PROVIDER", ""),
            "RCLONE_S3_ENDPOINT": os.environ.get("S3_ENDPOINT", ""),
            "RCLONE_S3_ACCESS_KEY_ID": os.environ.get("S3_ACCESS_KEY", ""),
            "RCLONE_S3_SECRET_ACCESS_KEY": os.environ.get("S3_SECRET_KEY", ""),
        }
    )
    return env


def s3_remote(path: str) -> str:
    """
    Convert an S3 path to an rclone on-the-fly remote path.

    Args:
        path: S3 path in format 'bucket/path/to/object', without any remote prefix

    Returns:
        The path prefixed with ':s3:'
    """
    return f":s3:{path.lstrip('/')}"


def rclone(
    subcommand: str,
    src: str,
    dst: str,
    includes: Iterable[str] = (),
    extra_flags: Iterable[str] = (),
) -> None:
    """
    Run an rclone transfer command with the standard flags and S3 credentials.

    Args:
        subcommand: rclone subcommand, e.g. 'copy', 'copyto' or 'sync'
        src: Source path. Use s3_remote() to build S3 paths.
        dst: Destination path. Use s3_remote() to build S3 paths.
        includes: Optional rclone --include filter patterns
        extra_flags: Any additional flags to pass to rclone

    Raises:
        subprocess.CalledProcessError: If rclone exits with a non-zero status
    """
    include_flags = []
    for pattern in includes:
        include_flags.extend(["--include", pattern])

    cmd = (
        ["rclone", subcommand, src, dst]
        + include_flags
        + COMMON_FLAGS
        + list(extra_flags)
    )
    print(f"[rclone] {subcommand} {src} -> {dst}", flush=True)
    subprocess.run(cmd, check=True, env=get_s3_env())


def list_s3_files(path: str) -> List[str]:
    """
    List all the files in an S3 folder and its subfolders.

    Args:
        path: S3 path in format 'bucket/path/to/folder', without any remote prefix

    Returns:
        File paths, relative to the folder

    Raises:
        subprocess.CalledProcessError: If the folder can't be listed
    """
    result = subprocess.run(
        ["rclone", "lsf", s3_remote(path), "--recursive", "--files-only"],
        env=get_s3_env(),
        stdout=subprocess.PIPE,
        text=True,
        check=True,
    )
    return result.stdout.splitlines()


def s3_folder_exists(path: str) -> bool:
    """
    Check whether an S3 folder exists and contains anything.

    Args:
        path: S3 path in format 'bucket/path/to/folder', without any remote prefix

    Raises:
        subprocess.CalledProcessError: If the folder can't be listed for any reason other than not
            being found
    """
    result = subprocess.run(
        ["rclone", "lsf", s3_remote(path)],
        env=get_s3_env(),
        stdout=subprocess.PIPE,
        text=True,
    )
    # Depending on its version, rclone reports a missing S3 folder as either empty or not found
    if result.returncode == RCLONE_DIR_NOT_FOUND:
        return False
    result.check_returncode()
    return bool(result.stdout.strip())


def unzip_and_delete(zip_path: str, extract_dir: str) -> None:
    """
    Extract a zip file into a directory, then delete the zip file to save space.

    Args:
        zip_path: Path to the zip file
        extract_dir: Directory to extract to. Created if it does not exist.

    Raises:
        subprocess.CalledProcessError: If extraction fails
    """
    print(f"[unzip] Extracting {zip_path} -> {extract_dir}", flush=True)
    os.makedirs(extract_dir, exist_ok=True)
    # -o: overwrite without prompting, -q: quiet mode (errors are still shown)
    subprocess.run(["unzip", "-o", "-q", zip_path, "-d", extract_dir], check=True)
    os.remove(zip_path)
    print(f"[unzip] Deleted zip: {zip_path}", flush=True)
