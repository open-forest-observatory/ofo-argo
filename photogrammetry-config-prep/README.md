## `create-derived-configs.py`
This script generates one derived automate-metashape config file per drone mission. Each derived config is a copy of a base config with a few mission-specific values overridden:

- `project.photo_path`: one `__DOWNLOADED__/{mission_id}_images/{sub_mission_id}` entry per sub-mission listed for the mission
- `project.project_crs`: the UTM zone EPSG code (e.g. `EPSG::32610`) computed from the centroid of the mission polygon
- `argo.s3_imagery_zip_download`: the S3 path of the mission's zipped imagery, `{S3_DRONE_MISSIONS_PATH}/{mission_id}/images/{mission_id}_images.zip`. If the unzipped images are also on S3, in `{mission_id}/images/full/`, the workflow downloads those instead

### Usage
Edit the constants at the top of the script, then run it with no arguments:

```bash
python create-derived-configs.py
```

Dependencies: `geopandas`, `pyyaml`, and `shapely`.

### Configuration constants and input files
| Constant | Description |
| --- | --- |
| `MISSIONS_GPKG_PATH` | **Required input.** GeoPackage of mission polygons and metadata, one row per mission. It must have a `mission_id` column and a `sub_mission_ids` column (comma-separated, e.g. `000002-01, 000002-02`). The script raises an error if `sub_mission_ids` is empty for any mission. See below for how to create it. |
| `BASE_CONFIG_PATH` | **Required input.** The base automate-metashape config YAML that is copied and overridden for each mission. |
| `PRIORITY_AREA_KML_PATH` | Optional KML file defining a priority area. Missions whose centroid falls within the area (buffered by `PRIORITY_BUFFER_DEGREES`) are listed first in `config-list.txt`. Set to `None` to disable. |
| `PRIORITY_BUFFER_DEGREES` | Buffer around the priority area, in degrees (0.1 is roughly 10 km at mid-latitudes). |
| `OUTPUT_DIR` | Directory where the derived configs are written. Created if it does not exist. |
| `S3_DRONE_MISSIONS_PATH` | S3 `bucket/path` prefix under which each mission's `{mission_id}/images/{mission_id}_images.zip` is stored. No rclone remote prefix is needed; credentials come from the cluster's `s3-credentials` Kubernetes secret. |

### Creating the missions GeoPackage
The file at `MISSIONS_GPKG_PATH` can be created with [`deploy/drone-imagery-ingestion/10_drone-mission-web-catalog/05_get-all-mission-metadata.R`](https://github.com/open-forest-observatory/ofo-catalog-data-prep/blob/main/deploy/drone-imagery-ingestion/10_drone-mission-web-catalog/05_get-all-mission-metadata.R) in the [ofo-catalog-data-prep](https://github.com/open-forest-observatory/ofo-catalog-data-prep) repository. That script uses `rclone` to download every `*_mission-metadata.gpkg` file from the object store and compiles them into a single mission-polygon GeoPackage (it also compiles the image-point metadata into a second one, which is not needed here). It requires an rclone remote already configured on the machine (or S3 credentials set via environment variables), and is run from the root of that repository. The output location is set by the constants in `deploy/drone-imagery-ingestion/00_set-constants.R`.

### Outputs
- One `{mission_id}.yml` config per mission in `OUTPUT_DIR`.
- `config-list.txt` in `OUTPUT_DIR`, listing the config filenames under a `# High-priority missions` section followed by a `# Standard-priority missions` section.

## `create-derived-configs-paired-mission.py`
This script generates config files to run photogrammetry on pairs of missions. Much of the logic is similar to the the `created-derived-config.py` script, except that images from two datasets are used. Additionally, an altitude offset (config value `paired_altitude_offset`) is provided. Since the altitude is determined barometrically, there can be substantial variations between missions. To correct for this, the altitude above ground is computed for each single mission using the single-mission photogrammetry results. The photogrammetry-optimized locations of the images are compared to the DTM, and each camera is assigned an altitude. Then, the mean altitude for images included in the pair is computed per dataset. The difference between these two altitudes is provided to automate-metashape, along which which images correspond to each dataset. Automate-metashape then corrects the altitudes of the images such that the mean difference between the altitudes of the two sets matches what is specified. This functionality is specific to automate-metashape and not provided in the stand-alone version of Agisoft Metashape.

This script reads the composite image metadata (`selected-composites-images.gpkg`) from `S3_COMPOSITE_MISSIONS_PATH`, where `pair_missions.py` saves it if run with `--s3-upload-composites-folder`. It then reads the mission metadata (`metadata-missions-compiled.gpkg`) from the folder that the images came from. It prints the date each file was last modified, so check that they are current. To use local files instead, provide `--local-images` and/or `--local-missions`. The path to the base config and output directory must be provided as well. The composite image metadata must have a `source_mission_set` column (e.g. `missions_03`), carried through from the individual missions' metadata by `compile_metadata.py` and `pair_missions.py`, which determines the S3 folder that the raw imagery is downloaded from.

The composite images metadata should already have been subset to the images included within the paired mission polygons. Note, the low oblique polygon may be larger than that of the high nadir one to account for images looking inward to the central area. The configs point to each composite's image metadata on S3 (`{composite_id}/metadata-images/{composite_id}_image-metadata.gpkg`), which defines the images to use when the raw imagery is downloaded. Before running photogrammetry, upload it with `docker-workflow-utils/manually-run-utilities/generate_mission_pairs/upload_paired_metadata_by_project.py`. (This script previously uploaded a separate `{composite_id}_images_subset.txt` file for this purpose.)

Reading from S3 uses the `js2s3` rclone remote (set by `RCLONE_REMOTE`), configured through the `RCLONE_CONFIG_JS2S3_*` environment variables with `RCLONE_CONFIG_JS2S3_ENV_AUTH=true` and the `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` credentials, the same setup used by the scripts in `docker-workflow-utils/manually-run-utilities`.

To create configs only for composites that have not been processed, run the script with `--skip-existing`. This skips composites that already have photogrammetry outputs on S3, in the subfolder set by `PHOTOGRAMMETRY_SUBFOLDER`. Composites whose configs were created but not yet run are not skipped. Set `OUTPUT_DIR_CONFIGS` to a new folder first; the script stops if that folder already contains a `config-list.txt`, to avoid replacing it with a partial list.

The newly-created derived configs are saved locally in the folder specified by `OUTPUT_DIR_CONFIGS`. This folder will also contain a `config-list.txt` file, which records the names of all generated configs.