# Migrating from hydrofetch → gee-exporter

This document summarises the changes needed if you are migrating from the
original `hydrofetch` monorepo package.

## Environment variables

All `HYDROFETCH_*` env vars are renamed to `GEE_EXPORTER_*`.
The runtime now hard-cuts to the new names; old variable names are no longer read.

| Old variable | New variable |
|---|---|
| `HYDROFETCH_GEE_PROJECT` | `GEE_EXPORTER_GEE_PROJECT` |
| `HYDROFETCH_DRIVE_FOLDER` | `GEE_EXPORTER_DRIVE_FOLDER` |
| `HYDROFETCH_CREDENTIALS_FILE` | `GEE_EXPORTER_CREDENTIALS_FILE` |
| `HYDROFETCH_TOKEN_FILE` | `GEE_EXPORTER_TOKEN_FILE` |
| `HYDROFETCH_JOB_DIR` | `GEE_EXPORTER_JOB_DIR` |
| `HYDROFETCH_RAW_DIR` | `GEE_EXPORTER_RAW_DIR` |
| `HYDROFETCH_SAMPLE_DIR` | `GEE_EXPORTER_SAMPLE_DIR` |
| `HYDROFETCH_MAX_CONCURRENT` | `GEE_EXPORTER_MAX_CONCURRENT` |
| `HYDROFETCH_POLL_INTERVAL` | `GEE_EXPORTER_POLL_INTERVAL` |
| `HYDROFETCH_DB_DSN` | `GEE_EXPORTER_DB_DSN` |
| `HYDROFETCH_DASHBOARD_*` | `GEE_EXPORTER_DASHBOARD_*` |

## Job state machine

`SAMPLE` and `WRITE` states are replaced by a single `POSTPROCESS` state.
Existing job JSON files with `"state": "sample"` or `"state": "write"` will
be migrated through the current recovery contract on startup. Recovery is now
state-aware and persists finer-grained progress for `POSTPROCESS` and `CLEANUP`.

## CLI commands

| Old | New |
|---|---|
| `hydrofetch era5 --run` | `gee-exporter era5 --run` |
| `hydrofetch status` | `gee-exporter status` |
| `hydrofetch retry --job-id X` | `gee-exporter retry --job-id X` |
| `hydrofetch auth` | `gee-exporter auth` |

The new `run` sub-command accepts a declarative YAML file (see `examples/`).

The dashboard control plane now launches generic `gee-exporter run` commands
against pipeline YAML files instead of relying on the ERA5 shortcut path.

## Data directories

| Old | New |
|---|---|
| `data/hydrofetch_full_file_db_jobs/` | `data/gee_exporter_jobs/` |
| `data/hydrofetch_raw/` | `data/gee_exporter_raw/` |
| `data/hydrofetch_sample/` | `data/gee_exporter_sample/` |

## PostprocessConfig vs SampleParams + WriteParams

Old `JobSpec` held:
```json
{
  "sample": {"geometry_path": "...", "id_column": "hylak_id"},
  "write": {"sinks": ["db"], "db_table": "era5_forcing"}
}
```

New `JobSpec` holds:
```json
{
  "postprocess": {
    "steps": [
      {"step_id": "zonal_sample", "params": {"geometry_path": "...", "id_column": "hylak_id"}},
      {"step_id": "db_sink", "params": {"table": "era5_forcing", "id_column": "hylak_id"}}
    ]
  }
}
```

## GeeExportParams

Old fields `asset_id`, `bands`, `date_iso` are replaced by:
- `builder_id` (string) — references a registered `ImageBuilder`
- `builder_config` (dict) — constructor kwargs forwarded to the builder
- `time_start`, `time_end` (ISO date strings) — temporal window

## Dashboard API

Set `GEE_EXPORTER_ROOT` to the absolute path of the `GEE_exporter` repo root
when running the dashboard API from outside the workspace.
