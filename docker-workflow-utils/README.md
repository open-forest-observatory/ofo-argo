# OFO Argo Workflow Utilities

Docker container with utility scripts used by OFO Argo workflows.

## Container Image

**Image:** `ghcr.io/open-forest-observatory/argo-workflow-utils:latest`

Built automatically via GitHub Actions and published to GitHub Container Registry.

## Scripts

### `determine_datasets.py`

Preprocessing script for the step-based photogrammetry workflow. Reads mission config files and generates mission parameters with enabled step flags.

**Purpose:**
- Parse mission config files from config list
- Extract project names and configuration paths
- Validate project names are shell/filesystem-safe
- Determine which processing steps are enabled
- Determine GPU vs CPU node scheduling for GPU-capable steps
- Filter out already-completed projects based on completion log (skip-if-complete feature)
- Gate on required phases (e.g., only include projects with completed metashape phase)

**Usage:**
```bash
python3 /app/determine_datasets.py <config_list_path> [output_file] \
  [--completion-log LOG_PATH] \
  [--phase {metashape,postprocess}] \
  [--skip-if-complete {true,false}] \
  [--require-phase {metashape,postprocess}]
```

**Arguments:**
- `config_list_path`: Path to text file listing config files (relative to `/data`)
- `output_file`: Optional output file for full configs JSON. If omitted, no full configs are written.
- `--completion-log`: Path to config-specific completion log file (e.g., `completion-log-default.jsonl`)
- `--phase`: Which phase this workflow runs (`metashape` or `postprocess`). Required when `--skip-if-complete true`.
- `--skip-if-complete`: Skip projects that already completed the given `--phase` (default: `false`)
- `--require-phase`: Only include projects that have completed the given phase

**Output:**
- Always outputs minimal refs to stdout: `[{"project_name": "..."}]`
- If `output_file` provided: also writes full configs JSON to that file

**Example:**
```bash
# Metashape workflow: write full configs, skip completed
python3 /app/determine_datasets.py /data/config_list.txt /data/output/configs.json \
  --completion-log /data/completion-log-default.jsonl \
  --phase metashape --skip-if-complete true

# Postprocessing workflow: no output file, require metashape phase
python3 /app/determine_datasets.py /data/config_list.txt \
  --completion-log /data/completion-log-default.jsonl \
  --phase postprocess --skip-if-complete true \
  --require-phase metashape

# No skip, no output file
python3 /app/determine_datasets.py /data/config_list.txt
```

**Output Format (stdout):**
```json
[
  {"project_name": "mission_001"},
  {"project_name": "mission_002"}
]
```

**Full configs file format (when output_file provided):**
```json
{
  "mission_001": {
    "project_name": "mission_001",
    "config": "/data/argo-input/configs/mission_001.yml",
    "match_photos_enabled": true,
    "match_photos_use_gpu": true,
    "align_cameras_enabled": true,
    "build_depth_maps_enabled": true,
    "build_point_cloud_enabled": true,
    "build_mesh_enabled": false,
    "build_dem_orthomosaic_enabled": true,
    ...
  }
}
```

### `download_imagery.py`

Script to download the images of one or more missions from S3, given the paths of the mission folders (e.g. `ofo-public/drone/missions_03/000001`). The images in each mission's `images/full/` folder are downloaded to `{DOWNLOAD_DIR}/{mission_id}_images/`, optionally filtered to a subset. It relies exclusively on environment variables to pass parameters to the script. These include the following variables.

- `IMAGERY_PATHS`: JSON array of S3 paths of mission folders (e.g., '["ofo-public/drone/missions_03/000001"]'), without a remote prefix. The S3 connection is configured via the credentials below.
- `DOWNLOAD_DIR`: Directory for downloads (e.g., '{TEMP_WORKING_DIR}/{workflow_name}/{iteration_id}/photogrammetry/downloaded-raw-imagery')
- `S3_PROVIDER`: S3 provider for rclone (e.g., 'Ceph', 'AWS')
- `S3_ENDPOINT`: S3 endpoint URL
- `S3_ACCESS_KEY`: S3 access key ID
- `S3_SECRET_KEY`: S3 secret access key
- `S3_IMAGERY_SUBSET_PATH`: A path on the same S3 provider to a file listing the images to include, by image ID (the filename without its extension). This can be an image metadata GeoPackage (`.gpkg`) with an `image_id` column, or a text file with one ID per line. If set, only these images are downloaded, or if they are in a zip file, all other images are removed after unzipping it. If unset, all files will be retained.

For backward compatibility, `IMAGERY_PATHS` can also contain paths of zip files (e.g. `ofo-public/drone/missions_03/000001/images/000001_images.zip`). If there is a `full/` folder alongside the zip file, its images are downloaded instead; otherwise the zip file is downloaded and extracted. The previous name of the variable, `IMAGERY_ZIP_URLS`, is used if `IMAGERY_PATHS` is not set.

The rclone transfer and unzip logic is shared with the other download/upload scripts through `rclone_utils.py`.

### `rclone_utils.py`

Shared helper module (not run directly) for transferring data to and from S3 with rclone. S3 paths are given as `bucket/path/to/object` and accessed through rclone's on-the-fly `:s3:` backend, so no rclone config file is needed. The connection is configured from the `S3_PROVIDER`, `S3_ENDPOINT`, `S3_ACCESS_KEY` and `S3_SECRET_KEY` environment variables. These are passed to rclone as `RCLONE_S3_*` environment variables rather than command-line flags, so credentials do not appear in logs or error messages.

Provides `rclone()` (runs a transfer with standard retry and logging flags), `s3_remote()`, `get_s3_env()`, `unzip_and_delete()` and the `UPLOAD_FLAGS` used for large uploads.

### `download_chipped_dataset.py`

Downloads one pre-chipped dataset, as created by the `multiview-training-data-prep.yaml` workflow, from S3. The per-tree metadata (`{dataset_id}_matched-trees.gpkg`) links each drone tree ID, which is the chip filename, to the attributes of the matched field tree. The chips are stored as one zip per mission and are extracted and then deleted.

**Usage:**
```bash
python3 /app/download_chipped_dataset.py \
  --s3-folder ofo-public/drone/training-data_01 \
  --dataset-id 000004_000005_0010 \
  --chips-dir /data/.../chips \
  --metadata-file /data/.../matched-trees.gpkg \
  --matched-trees-file-suffix _matched-trees.gpkg \
  [--mission-type {all,nadir,oblique}]
```

**Arguments:**
- `--s3-folder`: S3 folder, starting with the bucket name, containing one subfolder per dataset. The expected files are `{s3-folder}/{dataset-id}/{dataset-id}_matched-trees.gpkg` and `{s3-folder}/{dataset-id}/chips/{mission_id}_images.zip`.
- `--dataset-id`: Either `<drone_mission_id>_<plot_id>` (single mission) or `<drone_mission_id_nadir>_<drone_mission_id_oblique>_<plot_id>` (paired missions).
- `--chips-dir`: Local folder the chips are extracted into.
- `--metadata-file`: Local path the metadata `.gpkg` is written to.
- `--mission-type` (default `all`): Download only the `nadir` or `oblique` chips of a paired dataset. All chips are always downloaded for single-mission datasets.
- `--matched-trees-file-suffix` (required): End of the metadata file's name on S3, after the dataset ID. Use `_matched-trees.gpkg` for the original, or the suffix of another version stored next to it.

S3 credentials are read from the same environment variables as `download_imagery.py`. Fails if the metadata is missing or no chips are found.

### `upload_to_s3.py`

Uploads a local file or folder to S3, then optionally deletes a local folder.

**Usage:**
```bash
python3 /app/upload_to_s3.py <local_path> <s3_dest> \
  [--include PATTERN ...] [--sync] [--cleanup-dir DIR]
```

**Arguments:**
- `local_path`: File or folder to upload. A folder's contents are copied into `s3_dest`. A file is copied to the exact path `s3_dest`.
- `s3_dest`: Destination on S3, starting with the bucket name.
- `--include`: rclone filter pattern selecting which files to upload; may be repeated. Folders only.
- `--sync`: Use `rclone sync`, which also deletes files at the destination that are not present locally. Folders only.
- `--cleanup-dir`: Local folder to delete, only after a successful upload.

S3 credentials are read from the same environment variables as `download_imagery.py`.

### `generate_remaining_configs.py`

Utility script to generate a new config list containing only projects that have not yet completed processing. Useful after a workflow is cancelled or fails partway through.

**Purpose:**
- Read original config list and completion log
- Filter out projects that are already complete
- Generate a new config list with only remaining projects

**Usage:**
```bash
python3 /app/generate_remaining_configs.py <config_list> <completion_log> \
  [--phase {metashape,postprocess}] \
  [--output OUTPUT_FILE]
```

**Arguments:**
- `config_list`: Original config list file path
- `completion_log`: Config-specific completion log file path (e.g., `completion-log-default.jsonl`)
- `--phase`: Completion phase to check (default: `postprocess`)
- `--output, -o`: Output file (default: stdout)

**Example:**
```bash
# Generate list of projects that haven't completed postprocessing
# Note: Use config-specific completion log file
python3 /app/generate_remaining_configs.py \
  /data/argo-input/configs/batch1.txt \
  /data/argo-input/config-lists/completion-log-default.jsonl \
  --phase postprocess \
  -o /data/argo-input/configs/batch1-remaining.txt
```

### `generate_retroactive_log.py`

Utility script to generate a completion log by scanning S3 buckets for existing products. Useful for bootstrapping completion tracking from projects processed before the feature existed.

**Purpose:**
- Scan S3 buckets for Metashape and postprocessed products
- Detect project completion based on sentinel files
- Generate a completion log compatible with skip-if-complete feature

**Requirements:**
- `boto3` Python package (see updated `requirements.txt`)
- S3 credentials configured (environment variables or AWS credentials file)

**Usage:**
```bash
python3 /app/generate_retroactive_log.py \
  --internal-bucket BUCKET \
  --internal-prefix PREFIX \
  [--public-bucket BUCKET] \
  [--public-prefix PREFIX] \
  [--phase {metashape,postprocess,both}] \
  --output OUTPUT_FILE \
  [--append] \
  [--dry-run]
```

**Arguments:**
- `--internal-bucket`: S3 bucket for internal/Metashape products (required)
- `--internal-prefix`: S3 prefix for Metashape products, including any config-specific subdirectories (required). Can be repeated to scan multiple prefixes; a project completed under more than one prefix is logged once with the latest timestamp, and overlaps are printed to the terminal
- `--public-bucket`: S3 bucket for public/postprocessed products
- `--public-prefix`: S3 prefix for postprocessed products
- `--phase`: Which phases to detect (default: `both`)
- `--output, -o`: Output file path (required). **Use config-specific names** (e.g., `completion-log-default.jsonl`)
- `--append`: Append to existing log instead of overwriting
- `--dry-run`: Preview output without writing

**Example:**
```bash
# Set S3 credentials (for non-AWS S3)
export S3_ENDPOINT=https://s3.example.com
export AWS_ACCESS_KEY_ID=your-access-key
export AWS_SECRET_ACCESS_KEY=your-secret-key

# Generate completion log from existing S3 products for default config
python3 /app/generate_retroactive_log.py \
  --internal-bucket ofo-internal \
  --internal-prefix photogrammetry/default-run \
  --public-bucket ofo-public \
  --public-prefix postprocessed \
  --output /data/argo-input/config-lists/completion-log-default.jsonl

# Multiple internal prefixes (repeat --internal-prefix)
python3 /app/generate_retroactive_log.py \
  --internal-bucket ofo-internal \
  --internal-prefix photogrammetry/default-run \
  --internal-prefix photogrammetry/default-run-rerun \
  --phase metashape \
  --output /data/argo-input/config-lists/completion-log-default.jsonl

# Metashape only
python3 /app/generate_retroactive_log.py \
  --internal-bucket ofo-internal \
  --internal-prefix photogrammetry/default-run \
  --phase metashape \
  --output /data/argo-input/config-lists/completion-log-default.jsonl
```

**Sentinel files for completion detection:**
- **Metashape complete**: `*_report.pdf`
- **Postprocess complete**: `*_report.pdf` (now uses same sentinel as metashape)

### `db_logger.py`

Database logging script for tracking Argo workflow status in PostGIS.

**Note:** Currently disabled - being migrated to hosted Supabase solution.

## Dependencies

See `requirements.txt`:
- `pyyaml>=6.0` - YAML parsing for config files
- `psycopg2-binary>=2.9.6` - PostgreSQL database connectivity
- `sqlalchemy>=2.0.0` - Database ORM
- `argparse>=1.4.0` - Command-line argument parsing
- `boto3>=1.26.0` - S3 access for retroactive log generation

## Development

### Building Locally

```bash
cd docker-workflow-utils
docker build -t argo-workflow-utils:local .
```

### Testing Locally

```bash
# Test determine_datasets.py
docker run --rm -v /path/to/data:/data argo-workflow-utils:local \
  python3 /app/determine_datasets.py argo-input/config-lists/missions.txt
```

### Container Build

The container is built automatically via GitHub Actions when changes are pushed to the repository.

**Workflow file:** `.github/workflows/docker-workflow-utils.yml` (if exists)

## Usage in Workflows

This container is used by:
- `metashape-workflow.yaml` - Preprocessing step for mission parameters and imagery download
- `postprocessing-workflow.yaml` - Preprocessing step for project filtering
- `species-prediction-workflow.yaml` and `multiview-training-data-prep.yaml` - Imagery download (`download_imagery.py`); species prediction also uses `upload_to_s3.py`
- `train-classification-model.yaml` - Chip download (`download_chipped_dataset.py`) and model upload (`upload_to_s3.py`)
- `evaluate-classification-model.yaml` - Chip download (`download_chipped_dataset.py`) and cleanup

## Manual Utilities
The `manually-run-utilities` folder contains a variety of scripts that are run on the command line. For the case of paired photogrammetry missions, run the following steps:
- `add_agl_summary_to_mission_metadata.py` looks up the postprocessing-derived image photogrammetry_altitude_agl from S3, summarizes it at the mission level, and saves the summary values (agl_mean and terrain follow fidelity) back to the mission-level meatadata for each mission
- `compile_metadata.py` takes all mission-level polygons and image points metadata gpkgs and compiles them into a single polygons and single points gpkg.
- `pair_missions.py` Uses this compiled metadata (spatial and non) to determine which missions to pair. I had it save its outputs to a new S3 folder which will contain the photogrammetry products per "mission composite" at: ofo-public/drone/mission-composites_01/selected-composites-(images)(polygons).gpkg
- `upload_paired_metadata_by_project.py` Creates metadata files for each paired mission. This is done by subsetting the image-level metadata to the elements matching either of the composite mission IDs. And selecting the high-nadir as the mission polygon. This data is directly uploaded to the appropriate location on S3.