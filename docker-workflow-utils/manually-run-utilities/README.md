# Manually-Run Utilities

Scripts that are run manually (outside of Argo workflows) to prepare data or manage workflow state.

## Paired photogrammetry pipeline

These four scripts are run in sequence to set up a paired photogrammetry run, where high-nadir (hn) and low-oblique (lo) drone missions are processed together.

```
add_agl_summary_to_mission_metadata.py
            |
            v
    compile_metadata.py
            |
            v
      pair_missions.py
            |
            v
  upload_paired_metadata_by_project.py
```

### Dependencies
```
pip install boto3 numpy geopandas
```

### 1. `add_agl_summary_to_mission_metadata.py`

**Prerequisite for pairing.** For each mission, downloads the photogrammetry camera-locations file, computes per-mission AGL summary statistics (`agl_mean`, `agl_fidelity`), and backfills those columns onto the mission metadata GeoPackages on S3. These columns are required by `pair_missions.py` to classify missions as hn or lo.

- **Input:** Per-mission metadata files on S3 (`{missions_prefix}/{mission_id}/`)
- **Output:** Updated mission and image metadata GeoPackages re-uploaded to the same S3 paths
- **Auth:** boto3 (`S3_ENDPOINT`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`)

### 2. `compile_metadata.py`

Iterates over all missions in S3, downloads their per-mission metadata GeoPackages, and concatenates them into two monolithic files covering all missions. Every file must have a `source_mission_set` column naming the folder its images come from (e.g. `missions_03`), which is written when missions are ingested. If any files lack it, the script lists them and stops; add it with `one-offs/add_source_mission_set_to_metadata.py`.

- **Input:** Per-mission metadata files on S3 (`{missions_prefix}/{mission_id}/metadata-mission/` and `metadata-images/`)
- **Output:** `metadata-missions-compiled.gpkg` and `metadata-images-compiled.gpkg` uploaded to `{missions_prefix}/` on S3
- **Auth:** rclone `js2s3` remote (`RCLONE_CONFIG_JS2S3_*`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`)

### 3. `pair_missions.py`

Reads the compiled metadata and identifies valid hn/lo mission pairs based on spatial overlap, date proximity, altitude range, pitch range, and terrain-follow fidelity. Applies filters to prefer within-year pairings and drop redundant subset pairs. For each valid pair, produces cropped footprint polygons and selects the images that fall within them. Use `--s3-upload-composites-folder` to save the outputs to S3, because the scripts that follow (step 4, and `photogrammetry-config-prep/create-derived-configs-paired-mission.py`) read them from there by default. The compiled metadata must have the `source_mission_set` column, which is carried through to both outputs; if it is missing, rerun step 2.

- **Input:** `metadata-missions-compiled.gpkg` and `metadata-images-compiled.gpkg` (from S3 or local)
- **Output:**
  - `selected-composites-polygons.gpkg` — one polygon per mission per pair (two rows per pair)
  - `selected-composites-images.gpkg` — images falling within each pair's footprint
- **Auth:** boto3 (`S3_ENDPOINT`, `AWS_ACCESS_KEY_ID` / `S3_ACCESS_KEY`, `AWS_SECRET_ACCESS_KEY` / `S3_SECRET_KEY`)

### 4. `upload_paired_metadata_by_project.py`

Splits the monolithic composite outputs from `pair_missions.py` into per-composite metadata folders, mirroring the per-mission structure used for single-mission photogrammetry. Each composite's folder is uploaded to S3.

- **Input:** `selected-composites-images.gpkg` and `selected-composites-polygons.gpkg` (from `{S3_COMPOSITE_MISSIONS_PATH}/` on S3, or local with `--local-images` and `--local-polygons`)
- **Output:** Per-composite metadata folders uploaded to `{S3_COMPOSITE_MISSIONS_PATH}/{composite_id}/metadata-images/` and `.../metadata-mission/`
- **Auth:** rclone `js2s3` remote (`RCLONE_CONFIG_JS2S3_*`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`)

### `add_agl_summary_to_composite_metadata.py`

**Run after composite photogrammetry.** Composite equivalent of step 1. For each composite, downloads the camera-locations file from the composite's own photogrammetry run, replaces the per-image `photogrammetry_*` columns in the composite image metadata with the composite-run values, and writes `agl_mean` and `agl_fidelity` for each component mission (the hn and lo rows of the composite mission metadata). Safe to re-run.

- **Input:** Per-composite metadata and camera-locations files on S3 (`{composites_prefix}/{composite_id}/`)
- **Output:** Updated composite mission and image metadata GeoPackages re-uploaded to the same S3 paths
- **Auth:** boto3 (`S3_ENDPOINT`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`)
- **Usage:** `python add_agl_summary_to_composite_metadata.py --bucket ofo-public --composites-prefix drone/mission-composites_01 --photogrammetry-subfolder photogrammetry_03 [--dry-run] [--composites ID ...]`

---

## Workflow management utilities

These scripts are independent of the paired photogrammetry pipeline and can be used with any photogrammetry run.

### `generate_retroactive_log.py`

One-time bootstrap utility. Scans S3 for completed-run sentinel files (PDF reports) and generates a JSONL completion log for projects that finished before the logging feature was implemented. The output log can be used by `generate_remaining_configs.py` and by Argo's skip-if-complete logic. `--internal-prefix` may be repeated to scan multiple internal prefixes; projects found under more than one are logged once (latest timestamp) and the overlaps are printed to the terminal.

- **Input:** S3 prefixes for internal (metashape) and public (postprocessed) products
- **Output:** A JSONL completion log file

### `generate_remaining_configs.py`

Given a config list file and a completion log, outputs only the configs whose projects have not yet reached the specified completion phase (`metashape` or `postprocess`). Useful for restarting a partially-completed batch.

- **Input:** A config list file and a JSONL completion log
- **Output:** A filtered config list (stdout or file)
