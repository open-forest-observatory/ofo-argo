# Tree Detection and Attribute Prediction
The `species-prediction-workflow.yaml` workflow detects individual trees from drone photogrammetry products and predicts the species and live/dead status of each one. Like the training workflows, the models operate on each individual view of a tree taken from the raw drone images, rather than on the orthomosaic. Per-view predictions are then aggregated by majority vote into one prediction per tree. This workflow requires that photogrammetry and post-processing have been run on the corresponding datasets, and that species and live/dead classification models have been trained (for example with `train-classification-model.yaml`).

Each dataset listed in the datasets file is processed independently and in parallel (up to 24 at once, set by `spec.parallelism` in the workflow file; this must be edited directly since Argo does not support parameter substitution for it). If one dataset fails, the others continue.

## Inputs
### Workflow-level inputs
- **Which datasets to run**: A text file on the mounted volume with one dataset name per line and no header. Blank lines are ignored. This file is pointed to by the `DATASETS_FILE` workflow parameter. Each dataset name is the ID the photogrammetry products are stored under on S3: either a single `ofo_drone_mission_id` padded to six digits (e.g. `000001`), or a mission composite ID of two such IDs joined by an `_` (e.g. `000001_000002`). The name is split on `_` to find the raw imagery of each constituent mission. An example file:
  ```
  000001_000002
  001439_001440
  ```
- **Classification models**: Two `MMPretrain` models, each consisting of a weights file and a matching config file on the mounted volume. The species model is set by `SPECIES_MODEL_PATH` and `SPECIES_CONFIG_PATH`, and the live/dead model by `LD_MODEL_PATH` and `LD_CONFIG_PATH`. The predicted values written to the outputs are the class names defined by each model.

### Per-dataset inputs
- **Photogrammetry products**: The cameras file, mesh, CHM, DTM and photogrammetry log must be at `s3:{S3_BUCKET_PUBLIC}/{S3_DATA_FOLDER}/{dataset_name}/{PHOTOGRAMMETRY_SUBFOLDER}/full/`, named `{dataset_name}_cameras.xml`, `{dataset_name}_mesh.ply`, `{dataset_name}_chm-mesh.tif`, `{dataset_name}_dtm-ptcloud.tif` and `{dataset_name}_log.txt`. The dataset fails (i.e. the pod errors with a task-specific error) if any of these is missing.
- **Raw images**: The zipped images of each constituent mission, at `s3:{S3_BUCKET_PUBLIC}/{S3_IMAGERY_FOLDER}/{ofo_drone_mission_id}/images/{ofo_drone_mission_id}_images.zip`.
- **Image subset list**: A text file at `s3:{S3_BUCKET_PUBLIC}/{S3_DATA_FOLDER}/{dataset_name}/{dataset_name}_images_subset.txt` listing the image IDs (filenames without extension) that were used for photogrammetry, one per line. Downloaded images not in this list are deleted. This file is produced during photogrammetry config prep (`photogrammetry-config-prep/create-derived-configs-paired-mission.py`).
- **Values read from the photogrammetry products**: Two values are read from each dataset's photogrammetry files, so they don't need to be supplied and can differ between datasets in the same run:
  - The **mesh CRS** is the EPSG code in the log's `project_crs` (e.g. `EPSG::32610` gives `32610`). This assumes the mesh was exported in the project CRS, the same assumption made by `multiview-training-data-prep.yaml`.
  - The **original image location** is taken from the first camera's `label` in the cameras file, up to and including `downloaded-raw-imagery`. Each label is the absolute path the image had when photogrammetry was run, and the workflow needs this location to match rendered views back to the downloaded images. The cameras file is used rather than the log's `photo_path`, because runs resumed from a saved project have no `photo_path`, and their images keep the paths from the run that first added them.

  The dataset fails (i.e. the pod errors with a task-specific error) if either value can't be parsed.

## Steps
The workflow completes the following steps for each dataset.
- **Downloading photogrammetry products**: Download the mesh, cameras, CHM, DTM and log from S3, and read the mesh CRS from the log and the original image location from the cameras file.
- **Downloading imagery**: Download and unzip the images of each constituent mission, then delete any image not in the image subset list. This runs in parallel with the steps below until chipping.
- **Tree detection**: Using the two-stage geometric detector from [tree-detection-framework](https://github.com/open-forest-observatory/tree-detection-framework), first detect tree tops from the CHM and then segment the crowns with watershed. This produces a tree tops file and a tree crowns file, linked by the crown's `treetop_unique_ID` field. Detector settings other than `CHIP_SIZE` and `CHIP_STRIDE` (resolution of 0.12 m, raster blur sigma of 0.333, 10 m edge suppression, and the tree top detector's `b` and `c` coefficients) are fixed in the workflow file.
- **Instance ID rendering**: Using [geograypher](https://github.com/open-forest-observatory/geograypher), render the `unique_ID` field of the tree crowns to the perspective of each image, using the mesh, cameras and DTM, with a 2 m ground height threshold. These renders are saved in a folder structure that parallels the input imagery.
- **Chipping**: Crop out the view of each tree from each image and mask the background. The output has one folder of chips per input image, and within that folder each chip is named by the `unique_ID` of the tree crown that generated it.
- **Prediction**: Classify every chip with the species model and, separately and in parallel, with the live/dead model, using `MMPretrain`. Each produces a `.json` file mapping chip path to predicted class. These steps run on a full GPU node `nvidia.com/gpu`, since using multiple MIG slices across processes was found to reduce throughput and and 7-slice MIG (full sliced node) did not work well with MMPretrain.
- **Aggregation and merging**: For each tree, take the most common prediction across all of its chips, breaking ties randomly. The result is merged into the tree crowns by `unique_ID` and into the tree tops by way of the crowns' `treetop_unique_ID`. This is done first for species and then for live/dead. This step is fast, and is separate from prediction only because the `MMPretrain` container does not have the dependencies needed to read geospatial files.
- **Upload and cleanup**: Upload the final tree tops and tree crowns files to S3, then delete all of the dataset's local temporary files.

## Outputs
For each dataset, two files are uploaded to `s3:{S3_BUCKET_PUBLIC}/{S3_DATA_FOLDER}/{dataset_name}/{PHOTOGRAMMETRY_SUBFOLDER}/{DETECTED_TREES_SUBFOLDER}/`:
- `{dataset_name}_detected-tree-crowns_classified.gpkg`: the detected crown polygons.
- `{dataset_name}_detected-tree-tops_classified.gpkg`: the detected tree top points.

In addition to the detector's own fields, both files contain the following columns:
- `species_prediction` and `live_dead_prediction`: the class with the most votes across all views of the tree.
- `species_prediction_frac_matching_mode` and `live_dead_prediction_frac_matching_mode`: the fraction of views that agreed with that class, which can be used as a rough confidence.
- `species_prediction_n_preds` and `live_dead_prediction_n_preds`: the number of views of the tree that were classified.

Trees that were not visible in any image have empty values in these columns. The intermediate products (renders, chips and per-chip predictions) are not uploaded; they are saved under `{TEMP_FOLDER}/{workflow_name}/{dataset_name}/` while the workflow runs and deleted once the dataset's upload succeeds. If a dataset fails, its intermediate files are left in place.

## Parameters

- **`DATASETS_FILE`** (required): Path to the datasets file on the mounted volume, as described above.

- **`SPECIES_MODEL_PATH`** (required): Path to the trained `MMPretrain` species model weights on the mounted volume.

- **`SPECIES_CONFIG_PATH`** (required): Path to the `MMPretrain` config file that matches `SPECIES_MODEL_PATH`.

- **`LD_MODEL_PATH`** (required): Path to the trained `MMPretrain` live/dead model weights on the mounted volume.

- **`LD_CONFIG_PATH`** (required): Path to the `MMPretrain` config file that matches `LD_MODEL_PATH`.

- **`S3_BUCKET_PUBLIC`** (default: `"ofo-public"`): S3 bucket that inputs are read from and outputs are written to.

- **`S3_DATA_FOLDER`** (default: `"drone/mission-composites_01"`): Folder within `S3_BUCKET_PUBLIC` containing the mission composite photogrammetry products and image subset lists. Outputs are also written under this folder.

- **`S3_IMAGERY_FOLDER`** (default: `"drone/missions_03"`): Folder within `S3_BUCKET_PUBLIC` containing the zipped raw imagery for each individual mission.

- **`PHOTOGRAMMETRY_SUBFOLDER`** (default: `"photogrammetry_01"`): Which photogrammetry run to use. Products are downloaded from, and outputs uploaded to, this subfolder of each dataset.

- **`DETECTED_TREES_SUBFOLDER`** (default: `"detected-trees_0001"`): Subfolder that the output tree files are uploaded to. Change this to avoid overwriting the outputs of a previous run.

- **`TEMP_FOLDER`** (default: `"/data/argo-output/temp-dir"`): Base directory for temporary products. All temp outputs for a dataset are saved under `TEMP_FOLDER/<workflow-name>/<dataset-name>/`.

- **`CHIP_SIZE`** (default: `4000`): Size, in pixels, of the tiles the CHM is split into for tree detection.

- **`CHIP_STRIDE`** (default: `3600`): Stride, in pixels, between CHM tiles for tree detection. Should be smaller than `CHIP_SIZE` so tiles overlap.

- **`N_WORKERS`** (default: `12`): Number of parallel workers used when chipping the images.

- **`CHIPPING_IMAGE_RES_MIN_SIZE`** (default: `250`): Chips with a height or width smaller than this many pixels are not saved, as in the training data prep workflow. Trees with no chips left get empty prediction values.

- **`OFO_ARGO_UTILS_IMAGE_TAG`** (default: `"main"`): Version tag for the argo-workflow-utils Docker image, used to download the imagery and upload the outputs.

- **`TREE_DETECTION_FRAMEWORK_IMAGE_TAG`** (default: `"main"`): Version tag for the tree-detection-framework Docker image, used for tree detection.

- **`GEOGRAYPHER_IMAGE_TAG`** (default: `"main"`): Version tag for the geograypher Docker image, used to render the tree IDs.

- **`MMPRETRAIN_IMAGE_TAG`** (default: `"main"`): Version tag for the mmpretrain Docker image, used to classify the chips.

- **`TCF_IMAGE_TAG`** (default: `"main"`): Version tag for the tree-classification-framework Docker image, used to chip the images and to aggregate the per-chip predictions to trees.

## Running the workflow

```
argo submit -n argo argo-workflows/species-prediction-workflow.yaml \
  -p DATASETS_FILE="/data/argo-input/derek-species-20261201/datasets-to-process.txt" \
  -p SPECIES_MODEL_PATH="/data/argo-input/derek-species-20261201/models-and-configs/baseline_composite_species_prediction_8_classes_model.pth" \
  -p SPECIES_CONFIG_PATH="/data/argo-input/derek-species-20261201/models-and-configs/baseline_species_prediction_8_classes_config.py" \
  -p LD_MODEL_PATH="/data/argo-input/derek-species-20261201/models-and-configs/dead_live_classifier_model.pth" \
  -p LD_CONFIG_PATH="/data/argo-input/derek-species-20261201/models-and-configs/dead_live_classifier_config.py" \
  -p S3_BUCKET_PUBLIC="ofo-public" \
  -p S3_IMAGERY_FOLDER="drone/missions_03" \
  -p S3_DATA_FOLDER="drone/mission-composites_01" \
  -p PHOTOGRAMMETRY_SUBFOLDER="photogrammetry_01" \
  -p DETECTED_TREES_SUBFOLDER="detected-trees_0002"
```

# Registring Field Trees to Drone Products
There may be a spatial miss-alignment between the field reference data and the drone products. This is primarily driven by differences in the GPS bias between the surveys. The `register-field-trees-to-CHM.yaml` workflow can be used to estimate a shift which best aligns the field data with the drone products, specifically by using the CHM. This approach determines the shift which produces the best correlation between the field trees heights and the corresponding locations on the CHM. This is done in a two-stage coarse-to-fine manner.

The workflow takes as input field trees and field plot bounds from the shared data drive and downloads drone mission metadata and CHM products from `S3`. For each overlapping pair of field plot and drone mission, the output is a `.csv` file containing the shift which would best align the field trees to the corresponding CHM, with associated quality metrics. This file is uploaded to S3 and follows the convention `{missions dir}/{mission ID}/{photogrammetry ID}/ground-reference-shifts/{mission ID}_{plot ID}_ground-reference-shift.csv`. This means it can be uploaded into the processed data folder tree if desired.

For each paired drone mission ID and ground reference plot ID, the following steps are performed:
- The ground reference data is subset to the specified ground reference plot ID. The trees are validated to ensure each one is live, has height information, and is taller than a minimum height. If there are fewer than two trees meeting these criteria the step fails, causing the pod to error and print the log.
- The drone mission CHM derived from photogrammetry data is downloaded from S3.
- The registration step is run using the [register_trees_to_CHM.py](https://github.com/open-forest-observatory/tree-registration-and-matching/blob/main/tree_registration_and_matching/entrypoints/register_trees_to_CHM.py) entrypoint.
- The registration quality score is compared against a threshold value.
- If the shift is predicted to be high quality, the file defining the computed shift is uploaded to S3. In this case, all temporary data associated with this pair is removed from `per-pair-data`, a temporary folder associated with the current workflow run.
- If the shift does not meet the high quality criteria, a visualization is produced in the `shifts-to-validate` subfolder of the temp directory. Similarly, the raw data and computed shift is retained in the `per-pair-data` subfolder. In many cases, the computed shift is correct despite failing to meet the criteria for automatic inclusion. Therefore, it is suggested to manually inspect the `shifts-to-validate` visualizations and manually upload the subset of shifts that look correct. The data remaining in `per-pair-data` can be used to compute manual shifts. The standalone script `compute-shifts-from-manual/compute_shift_from_manual.py` can be used to compute the shifts corresponding to the manual adjustments. This script depends on the [tree-registration-and-matching](https://github.com/open-forest-observatory/tree-registration-and-matching/tree/main) project and should be run in the corresponding environment.

### Parameters

- **`DATASETS_FILE`** (required): Path to a `.csv` file on the mounted volume specifying the (drone mission, field plot) pairs to run on. It should have no header and one line per pair, with three columns ordered: drone mission ID, field plot ID, photogrammetry ID. Drone mission IDs should be zero-padded to six digits and field plot IDs to four. The photogrammetry ID is the photogrammetry run to use for that pair (e.g. `photogrammetry_03`). Each pair may only be given one photogrammetry ID; repeated lines for the same pair are ignored, and the workflow fails if a pair is listed with two different photogrammetry IDs.

- **`GROUND_REFERENCE_TREES_FILE`** (required): Path to the file of ground reference trees for all plots, with a `plot_id` column.

- **`GROUND_REFERENCE_PLOTS_FILE`** (required): Path to the file of ground reference plot boundaries for all plots, with a `plot_id` column.

- **`RATIO_QUALITY_METRIC_THRESHOLD`** (default: `"0.4887"`): Pairs whose registration `ratio_quality_metric` is at or below this value are trusted automatically, and their shift file is uploaded to `S3`. Pairs above it require manual assessment: their shift file is not uploaded, and an image to support the assessment is saved to `TEMP_FOLDER/<workflow-name>/shifts-to-validate/<mission_id>_<plot_id>.png`.

- **`MIN_TREE_HEIGHT`** (default: `"5.0"`): The minimum height of a tree to use in registration. Ground reference trees below this height are dropped, and a pair fails if fewer than two trees remain.

- **`S3_BUCKET_PUBLIC`** (default: `"ofo-public"`): `S3` bucket to download the CHM files from.

- **`S3_DATA_FOLDER`** (default: `"drone/missions_03"`): Folder within `S3_BUCKET_PUBLIC` holding the drone mission products. The CHM for each pair is read from `<S3_BUCKET_PUBLIC>/<S3_DATA_FOLDER>/<mission_id>/<photogrammetry_id>/full/<mission_id>_chm-mesh.tif`.

- **`TEMP_FOLDER`** (default: `"/data/argo-output/temp-dir"`): Base directory for temporary products. All temp outputs for a run are saved under `TEMP_FOLDER/<workflow-name>`.

- **`TRAM_IMAGE_TAG`** (default: `"main"`): Version tag for the tree-registration-and-matching Docker image.

- **`S3_UPLOAD_PATH`** (default: `"ofo-internal/species-project/registration"`): Where on `S3` the shift files are uploaded, including the bucket name and no trailing slash. Each file is saved to `<S3_UPLOAD_PATH>/<mission_id>/<photogrammetry_id>/ground-reference-shifts/<mission_id>_<plot_id>_ground-reference-shift.csv`.

# Tree Detection and Evaluation
The `tree-detection-and-eval.yaml` workflow benchmarks one or more tree detectors against field reference data across a set of drone missions and field plots. It fans out over all `(mission, plot)` pairs in a datasets file and all detector configurations in a detection config file, running each combination in parallel.

The workflow performs the following steps for each `(mission, plot, detector config)` combination:
- **Download**: Pulls the orthomosaic, CHM, and ground-reference shift file from S3.
- **Preprocess**: Applies the spatial shift to field trees and plot bounds, filters by minimum tree height, and crops rasters to the shifted plot boundary.
- **Detect**: Runs the specified detector (geometric on CPU; all others on GPU) to produce raw detections.
- **Postprocess**: Applies the postprocessing chain for the config (or just a height filter for the geometric detector).
- **Evaluate**: Matches predicted tree points to ground truth and computes precision, recall, and F1.
- **Upload**: Writes per-run `eval_results.json` and `detections.gpkg` to S3. After all datasets finish, merges all results into a single summary CSV and uploads it.

## Input file structure examples

**`datasets.csv`** - one row per `(mission, plot)` pair to process:
```
mission_id,plot_id
000001,0052
000091,0040
000113,0028
```

**`detection_config.csv`** - one row per detector configuration to benchmark. `postprocessing_id` references a key in `postprocessing_config.yaml`; leave it empty for the geometric detector.
```
config_id,detector,chip_size,chip_stride,chip_overlap_percentage,resolution,batch_size,postprocessing_id
geometric_01,geometric,2000,1900,,0.2,1,
deepforest_01,deepforest,500,500,,0.2,4,postprocessing_01
detectree2_01,detectree2,500,500,,0.2,4,postprocessing_02
```

**`postprocessing_config.yaml`** - maps each `postprocessing_id` to an ordered list of postprocessor steps:
```yaml
postprocessing_01:
  - name: multi_region_NMS
    args:
      threshold: 0.5
      min_confidence: 0.3
      intersection_method: IOU
  - name: filter_by_chm
    args:
      min_height: 5.0
postprocessing_02:
  - name: suppress_tile_boundary_with_NMS
  - name: single_region_hole_suppression
    args:
      min_area_threshold: 25.0
```

## Creating chips for model training
The `multiview-training-data-prep.yaml` workflow is used to produce training data for tree-level attribute prediction tasks, such as predicting tree species. Specifically, the model operates (both for training and inference) on each individual view of a given tree, taken from the raw drone images captured by the survey. This process begins with manually collected field reference data and predicted tree crowns detected from drone-derived photogrammetry products. Then, the drone and field trees are matched and the matched drone crowns are rendered to the perspective of each image. These renders are then chipped to provided one image per view of each matched trees. These chips can be linked back to the attributes of the field tree and used to train a model for any attribute which was surveyed. Additionally, this workflow predicts a live/dead status for each view and adds the predicted status to the tree-level metadata. All data is uploaded to `S3` and can be downloaded to train models. A publication summarizing this workflow can be found [here](https://ecoevorxiv.org/repository/view/13675).

### Inputs
#### Workflow level-inputs
- **Which datasets to run**
You directly specifies which field-drone pairs to process in a two column csv file. The file should not contain a header. The first field represents which drone dataset to use. This can either be the `ofo_drone_mission_id` (padded to six digits) or a concatenation of two `id`s separated by an `_`, such as when nadir and oblique data is processed together. Note that concatenated IDs should always have the nadir ID first. The second field is the `ofo_plot_id` (padded to four digits). This file is pointed to by the `DATASETS_FILE` workflow parameter. An example row of the file for a paired mission is `001439_001440, 0045` and for a single mission,`001439, 0045`. In almost all cases, the file should only contain one format of missions (either paired or single) since this workflow expects all photogrammetry products to be uploaded to the same `S3_PROCESSED_MISSIONS_FOLDER` folder, which has only one format of mission.
- **Ground reference information**: You must provide two files on the `ofo-share` describing the field-surveyed tree points and the corresponding bounds of the surveyed plots. These files should both contain the `plot_id` key, which describes which surveyed plot they correspond to. The workflow parameters that control these inputs are `GROUND_REFERENCE_TREES_FILE` and `GROUND_REFERENCE_PLOTS_FILE`.
- **Live/dead classification model**: This generates predictions from individual cropped views of each tree of whether it is alive or not. This information can be later used to filter the training data only to live trees. The workflow parameters that control this are `LD_MODEL_PATH` and `LD_CONFIG_PATH`.

#### Per-pairing inputs:
- **Photogrammetry products**: The mesh file representing the 3D geometry of the scene and the cameras file representing the location and orientation of each camera is used for rendering and the CHM is used for tree detection. One set of photogrammetry data must be provided per drone mission. The photogrammetry files should be at the following path `s3:{S3_PROCESSED_MISSIONS_FOLDER}/{PROCESSED_DRONE_DATASET_ID}/{PHOTOGRAMMETRY_ID}/full/`. In this path, `PROCESSED_DRONE_DATASET_ID` represents the `ofo_drone_mission_id` or concatenation thereof provided as the first input column and `S3_PROCESSED_MISSIONS_FOLDER` and `PHOTOGRAMMETRY_ID` are workflow-level parameters.
- **Plot-drone spatial registration**: The spatial shift which aligns the photogrammetry data to the field survey data. This is represented as an x-y shift associated with a specific projected CRS. The shift file should be at `s3:{S3_PROCESSED_MISSIONS_FOLDER}/{PROCESSED_DRONE_DATASET_ID}/{PHOTOGRAMMETRY_ID}/ground-reference-shifts/{PAIR_NAME}_ground-reference-shift.csv`. In this path, `PROCESSED_DRONE_DATASET_ID` represents the `ofo_drone_mission_id` or concatenation thereof provided as the first input column and `S3_PROCESSED_MISSIONS_FOLDER` and `PHOTOGRAMMETRY_ID` are workflow-level parameters. The `PAIR_NAME` represents the concatenation of the `PROCESSED_DRONE_DATASET_ID` and `ofo_plot_id`.
- **Raw images**: The multiview drone images. The zipped folders of images should be found at `s3:{S3_IMAGERY_FOLDER}/{ofo_drone_mission_id}/images/{ofo_drone_mission_id}_images.zip`. The `S3_IMAGERY_FOLDER` is a workflow-level parameter and the `ofo_drone_mission_id` is parsed (potentially split) from the input file.

### Steps
The workflow completes the following steps.
- Downloads the photogrammetry products, drone mission boundary, and the shift between the photogrammetry and field data. This step will fail if any files are missing or fail to download.
- Detect the tree tops and tree crowns from the drone CHM.
- Shifts the field trees to match the tree tops. This step will fail if an invalid shift file is provided.
- Matches the field trees to the tree tops. This in turn links to the tree crowns by way of the crown's `tree_top_unique_id` and the tree top's `unique_id`. This step will fail if insufficient matches are identified.
- Download the zipped drone images and extract them.
- Renders the crown's `unique_id` to the perspective of each image.
- Crops out each individual tree. This step also masks the background with gray.
- Generate per-view predictions of live vs. dead with the provided pretrained computer vision model.
- Aggregate predictions at the tree level to determine which trees are dead by a majority vote across all views of it.
- Finally, the masked crops and the matched crowns (now with all information from the field trees and predicted live/dead status) are uploaded to S3.

### Outputs
For each line in the input, a separate training dataset is uploaded. In the following lines, the `pair_name` parameter represents the concatenation of the two columns in the input file. The `S3_TRAINING_OUTPUT_FOLDER` is a workflow-level parameter.
- The geospatial crown delineations can be found at `s3:{S3_TRAINING_OUTPUT_FOLDER}/{pair_name}/{pair_name}_matched-trees.gpkg`. The `unique_ID` field matches to the rendered chips in the next bullet and the `live_dead` field represents whether it was predicted as live or dead based on the multiview crops and provided model. This file contains all the columns from the field reference trees that were matched to the crowns.
- The chips can be found at `s3:{S3_TRAINING_OUTPUT_FOLDER}/{pair_name}/chips/` in a nested folder structure. The folders structure represents the structure of the input images, with the leaf folders corresponding to an individual image (minus the suffix). Within each folder, the individual images are named based on the `unique_ID` from the bullet above, padded to five digits. Using this linking, a model could be trained for any attribute provided in the initial field reference data.

## Ingest under canopy data
This workflow (`ingest-under-canopy-imagery-workflow.yaml`) is designed to standardize undercanopy GoPro imagery. A folder of all the imagery is provided and the first step is to subset the data into individual collects. This is done through a combination of filename prefix matching and date matching. Then, the imagery is reorganized into a standardized format. Per-image metadata is extracted and uploaded to S3. Then, the reorganized images are zipped and uploaded to S3 as well. After both complete, all temporary data is deleted from local storage. This process is repeated independently for each collect.

The input arguments are described in comments in detail in the `arguments -> parameters` section of the workflow file. An important one is `COLLECTS_FILE`. This is a `.csv` that contains the per-collect information required to perform the standardization. As described in the workflow file, this input file should have at least the following four columns (others will be ignored):
- `collect_id` is an integer representing the newly-assigned collect ID. All outputs contain this value.
- `file_prefixes` is a string that contains one or more space-separated file prefix strings to include in this collect.
- `collect_start_datetime` is a `YYYY-MM-DD HH:MM` string (e.g. `2026-08-15 09:30`) specifying the start of the inclusive datetime range of images to include for this collect.
- `collect_end_datetime` is a `YYYY-MM-DD HH:MM` string (e.g. `2026-08-15 11:30`) specifying the end of the inclusive datetime range.
In many cases for internal users, the collects file should be downloaded from Baserow (table `datasets-imagery-under-canopy`) and subset to the appropriate rows. To do this, go to `export view -> Export to CSV -> Download`.

The other important parameter is `INPUT_DATA_FOLDER`. This is a path, relative to the mounted filesystem in `Argo`, where all the images are located. There are no requirements for how this data is organized.

The current testing command is:
```
argo submit -n argo argo-workflows/ingest-under-canopy-workflow.yaml \
  -p COLLECTS_FILE="/data/argo-input/under-canopy-imagery-organization/missions_file_subset.csv" \
  -p S3_OUTPUT_FOLDER="ofo-public/under-canopy-imagery-test" \
  -p INGEST_IMAGE_TAG="feature-DR-ingest-under-canopy" \
  -p INPUT_DATA_FOLDER="/data/argo-input/under-canopy-imagery-organization/0_raw"
```

The processing will fail for a given collect if no images both match the specified file prefixes and the specified time bounds. If there is a gap in image timestamps, this will be logged as a warning, but will not cause the dataset to fail. These warnings can be viewed in the `report-warnings` step in the Argo UI. This step will only be run after all datasets finish.

## Train classification model on pre-chipped imagery
The `Create chips for model training` workflow creates training data consisting of masked views of individual trees. This workflow (`train-classification-model.yaml`) downloads this data from S3 and uses it to train a classificaiton model that can be used to perform species prediction on unseen data. This model is then uploaded to S3 and all intermediate local data is deleted.

This workflow runs by first downloading all the required chipped data and the tree-level metadata saved as a `.gpkg` data format. At this stage, there is the option to filter based on whether the data comes from oblique or nadir views, but only in the cases where the data is generated from paired missions. These datasets are organized into train and test folders based on the user specification, but all files retain their original naming. Then, using the tree-level metadata, these files are reorganzed to be sequentially numbered in class-level folders. The user can optionally specify a class-level remapping to update and optionally merge classes contained in the metadata.

From there, a model is trained using the `MMPretrain` framework. Once trained, this model is uploaded to S3 along with the associated config file and training logs. Finally, the downloaded data is all removed from local storage.

### Parameters

- **`DATASETS_FILE`** (required): Path to a file on the mounted volume specifying what data to train on. This should be a text file with two columns (comma-separated; no column headers). The first column specifies each dataset in the format it appears on S3 — either `<drone_mission_id>_<plot_id>` or `<drone_mission_id_nadir>_<drone_mission_id_oblique>_<plot_id>` for the single or paired mission case. The second column should be either `"train"` or `"val"`.

- **`MODEL_CONFIG_PATH`** (required): Path to an MMPretrain config file on `/ofo-share`. All fields should be finalized except `data_root`, which is overridden automatically to point to the downloaded training data.

- **`CLASS_REMAPPING_FILE`** (default: `""`): A `.json` file specifying how to remap input attribute values to final class names, as a flat object, e.g. `{"CADE27": "incense_cedar", "PIPO": "pine", "PILA": "pine"}`. The set of output classes is the set of values. Trees whose attribute value is not a key are dropped. If not provided (empty string), an identity mapping is used and every observed class is kept.

- **`MODEL_UPLOAD_DIR_S3`** (required): Where on S3 the trained model should be uploaded. Should include the bucket name.

- **`ATTRIBUTE_TO_TRAIN_ON`** (default: `"species_code"`): The column of the downloaded geopackages to use as the training class label.

- **`FILTER_DEAD_TREES`** (default: `"true"`): Whether to exclude trees predicted as dead from the training data. Any value other than `"true"` (case-sensitive) is treated as false. Live/dead status is predicted during the chipping workflow and included in the per-tree metadata file downloaded from S3.

- **`MISSION_TYPE`** (default: `"all"`): Which imagery to use for training. Options are `"all"`, `"nadir"`, or `"oblique"`. Only applies to paired datasets; all data is used for single-mission datasets.

- **`TEMP_FOLDER`** (default: `"/data/argo-output/temp-dir"`): Base directory for temporary products. All temp outputs for a run are saved under `TEMP_FOLDER/<workflow-name>`.

- **`TRAINING_DATA_PATH_S3`** (default: `"ofo-public/drone/training-data_01"`): S3 path where the chipped training data is stored. Should include the bucket name and no trailing slash.

- **`MATCHED_TREES_FILE_SUFFIX`** (required): End of the name of each dataset's per-tree metadata file on S3, after the dataset ID. Use `"_matched-trees.gpkg"` for the original labels, or the suffix of another version stored next to them, e.g. `"_matched-trees_noisylabels-1.gpkg"`. Needs an `argo-workflow-utils` image whose `download_chipped_dataset.py` has `--matched-trees-file-suffix`.

- **`TRAINING_EPOCHS`** (default: `"100"`): Number of epochs to train for. Overrides `max_epochs` in the model config.

- **`DATALOADER_WORKERS`** (default: `"24"`): Number of processes that load chips, for training and for validation. Overrides `num_workers` in the model config. If `data_time` is most of `time` in the training log, the GPU is waiting for chips, and more workers may help.

- **`MMPRETRAIN_IMAGE_TAG`** (default: `"main"`): Version tag for the mmpretrain Docker image.

- **`TCF_IMAGE_TAG`** (default: `"main"`): Version tag for the tree-classification-framework Docker image, used to reorganize the chips and compute the image statistics.

- **`OFO_ARGO_UTILS_IMAGE_TAG`** (default: `"main"`): Version tag for the argo-workflow-utils Docker image, used to download the training data and upload the model.

## Evaluate classification model on pre-chipped imagery
This workflow (`evaluate-classification-model.yaml`) measures how well a trained species classification model predicts the species recorded in the field. It uses the same pre-chipped data as the `Train classification model` workflow, created by the `Create chips for model training` workflow, so it should be run on datasets that were held out from training.

### Steps
The workflow completes the following steps for each dataset in parallel.
- **Download**: Download the chips and the per-tree metadata (`{dataset_id}_matched-trees.gpkg`, always the original labels) from S3. The metadata contains the drone-detected crowns that were matched to a field tree, with the field attributes added. Each chip is named by the `unique_ID` of the crown it shows, which links it to these attributes. As in training, `MISSION_TYPE` can restrict paired datasets to nadir or oblique chips.
- **Prediction**: Classify every chip with the model, using `MMPretrain` on a GPU node.
- **Aggregation**: For each tree, take the most common prediction across all of its chips, breaking ties randomly. The result is added to the matched crowns as `species_prediction`.
- **Evaluation**: Compare each tree's predicted class with its field reference class (`ATTRIBUTE_TO_EVALUATE`). Every matched tree must have a reference value, and every chip must belong to a matched tree; otherwise the step fails rather than silently dropping data. The trees are then filtered, matching the filtering used in training:
  - The reference values are remapped with `REFERENCE_CLASS_REMAPPING_FILE`, and trees whose value is not in the remapping are dropped.
  - If `PREDICTION_CLASS_REMAPPING_FILE` is set, the predictions are remapped with it, and trees whose predicted class is not in the remapping are dropped.
  - If `FILTER_DEAD_TREES` is `"true"`, trees not predicted as `Live` are dropped.
  - Trees that were not visible in any chip have no prediction and are dropped.

  Precision, recall and F1 are computed per class with `compare_field_drone_attributes` from [tree-registration-and-matching](https://github.com/open-forest-observatory/tree-registration-and-matching), along with overall accuracy and the macro and weighted averages.
- **Cleanup**: Delete the downloaded chips and per-chip predictions. The evaluation results are kept. If a dataset fails, its intermediate files are left in place for debugging.

### Outputs
For each dataset, the following files are written to `{RESULTS_FOLDER}/{workflow_name}/{dataset_id}/`. Nothing is uploaded to S3.
- `{dataset_id}_tree-predictions.gpkg`: the matched crowns with the field attributes and the `species_prediction`, `species_prediction_frac_matching_mode` and `species_prediction_n_preds` columns. This file is written before any filtering, so it contains every matched tree.
- `{dataset_id}_species-metrics.json`: the evaluation results, with the following keys:
  - `classification_report`: the output of `sklearn.metrics.classification_report`.
  - `tree_counts`: the number of trees removed by each filter, and the number evaluated.
  - `unmapped_reference_values`: included in `tree_counts` when a remapping file is used. It gives the count of each dropped reference value.
  - `no_prediction_unique_IDs`: included in `tree_counts`. It lists the `unique_ID` of each tree dropped because it had no prediction.
  - The settings used: `reference_attribute`, `class_remap_file` and `filter_dead_trees`.
- `{dataset_id}_confusion-matrix.png`: confusion matrix of the reference (rows) against predicted (columns) classes.

### Parameters

- **`DATASETS_FILE`** (required): Path to a file on the mounted volume listing the datasets to evaluate. This should be a text file with two columns (comma-separated; no column headers). The first column is the drone mission ID, either `<drone_mission_id>` or `<drone_mission_id_nadir>_<drone_mission_id_oblique>` for paired missions. The second is the ID of the plot it was paired with. For example, `000004_000005, 0010` evaluates the dataset stored on S3 as `000004_000005_0010`.

- **`MODEL_PATH`** (required): Path to the trained `MMPretrain` model weights (`.pth`) on the mounted volume.

- **`MODEL_CONFIG_PATH`** (required): Path to the `MMPretrain` config file that matches `MODEL_PATH`, for example the config saved alongside the model by the training workflow.

- **`RESULTS_FOLDER`** (default: `"/data/argo-output/species-model-eval"`): Base directory for the evaluation results. Results are saved under `RESULTS_FOLDER/<workflow-name>/<dataset-id>/`.

- **`REFERENCE_CLASS_REMAPPING_FILE`** (default: `""`): A `.json` file mapping reference attribute values to the class names the model predicts, in the same format as for training. This should normally be the file the model was trained with. Trees whose attribute value is not a key are dropped. If not provided (empty string), the reference values are compared to the predictions as-is.
- **`PREDICTION_CLASS_REMAPPING_FILE`** (default: `""`): A `.json` file, in the same format, mapping the classes the model predicts to the classes to evaluate at. Use it with a matching `REFERENCE_CLASS_REMAPPING_FILE` to evaluate a model at coarser classes than it was trained on. Trees whose predicted class is not a key are dropped. If not provided (empty string), the predictions are used as-is.

- **`ATTRIBUTE_TO_EVALUATE`** (default: `"species_code"`): The column of the per-tree metadata to use as the reference class.

- **`FILTER_DEAD_TREES`** (default: `"true"`): Whether to exclude trees predicted as dead from the evaluation. Any value other than `"true"` (case-sensitive) is treated as false.

- **`MISSION_TYPE`** (default: `"all"`): Which imagery to use. Options are `"all"`, `"nadir"`, or `"oblique"`. Only applies to paired datasets; all data is used for single-mission datasets.

- **`TRAINING_DATA_PATH_S3`** (default: `"ofo-public/drone/training-data_01"`): S3 path where the chipped data is stored. Should include the bucket name and no trailing slash.

- **`TEMP_FOLDER`** (default: `"/data/argo-output/temp-dir"`): Base directory for temporary products. Temp outputs for a dataset are saved under `TEMP_FOLDER/<workflow-name>/<dataset-id>/` and deleted once its evaluation succeeds.

- **`OFO_ARGO_UTILS_IMAGE_TAG`**, **`MMPRETRAIN_IMAGE_TAG`**, **`TCF_IMAGE_TAG`**, **`TRAM_IMAGE_TAG`** (default: `"main"`): Version tags for the argo-workflow-utils (download and cleanup), mmpretrain (prediction), tree-classification-framework (aggregation) and tree-registration-and-matching (evaluation) Docker images.

# Segmenent under canopy meshes

We have collected data from the forest understory (under canopy) using a GoPro360 action camera. This captures spherical panoramas representing data from all directions. The same photogrammetry workflow as used for over-canopy drone data can be run on these images to build a 3D model of the scene. From there, this workflow segments the mesh model into regions of different functional types.

First, the photogrammetry products (mesh, mesh metadata, cameras, and log file) are downloaded from S3 along with the original images of the scene. Then, each image is resampled into six "perspective" views, representing a virtual camera that observes only one face of a cube, centered at the image location. Each of these perspective views is segmented using a computer vision model, which assigns a predicted class to each pixel. Each class represents a functional type of vegetation. Finally, these predictions are projected to the mesh using functionality from Geograypher.

## Parameters

- **`COLLECT_LIST_FILE`** (required): Path to a text file on the mounted volume listing the collects to process, one `collect_id` per line, zero-padded to six digits (e.g. `000031`). Blank lines are ignored. Each collect is processed independently and in parallel; if one fails, the others continue.

- **`MODEL_PATH`** (required): Path to the trained MMSegmentation model weights (`.pth`) on the mounted volume.

- **`CONFIG_PATH`** (required): Path to the MMSegmentation model config file (`.py`) on the mounted volume that matches `MODEL_PATH`.

- **`S3_PHOTOGRAMMETRY_FOLDER`** (default: `"ofo-internal/photogrammetry-outputs-under-canopy-imagery"`): S3 folder holding the under-canopy photogrammetry products, including the bucket name and no trailing slash. It must contain `<collect_id>_cameras.xml`, `<collect_id>_mesh.ply`, `<collect_id>_mesh-metadata.xml` and `<collect_id>_log.txt` for each collect, in a single flat folder. The collect fails if any of these are missing.

- **`S3_IMAGERY_FOLDER`** (default: `"ofo-public/under-canopy-imagery"`): S3 folder holding the ingested under-canopy imagery, including the bucket name and no trailing slash. Images are read from `<S3_IMAGERY_FOLDER>/<collect_id>/images/<collect_id>_images.zip`, the layout produced by the ingest under canopy data workflow.

- **`TEMP_FOLDER`** (default: `"/data/argo-output/temp-dir"`): Base directory for temporary products. All temp outputs for a run are saved under `TEMP_FOLDER/<workflow-name>/<collect_id>/`.

- **`OFO_ARGO_UTILS_IMAGE_TAG`** (default: `"main"`): Version tag for the argo-workflow-utils Docker image, used to download and unzip the imagery.

- **`GEOGRAYPHER_IMAGE_TAG`** (default: `"main"`): Version tag for the geograypher Docker image, used to resample the equirectangular images into cube-map views and to project the segmentations onto the mesh.

- **`MMSEGMENTATION_IMAGE_TAG`** (default: `"main"`): Version tag for the mmsegmentation Docker image, used to segment the resampled images.
