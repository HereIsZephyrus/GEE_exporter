# GEE Exporter

A scalable, pluggable pipeline for large-scale Google Earth Engine image exports.

```
GEE ImageCollection → Export → Drive Download → Postprocess (sample / write) → Completed
```

## Features

- **Pluggable ImageBuilders** – define how to build an `ee.Image` from any collection and time window. ERA5-Land daily is built-in; extend via entry points or direct registration.
- **Composable Postprocess steps** – chain zonal sampling, file sinks, database sinks, or any custom step. Steps are registered by name and configured per pipeline.
- **Resumable state machine** – every job is serialised as a JSON file. A crash mid-run re-enters at the last stable state on next startup.
- **Dashboard** – optional FastAPI + React dashboard for monitoring job progress, DB ingest metrics, and launching generic pipeline runs.

## Quick start

```bash
# 1. Clone and install
git clone https://github.com/your-org/GEE_exporter
cd GEE_exporter
uv sync

# 2. Configure
cp .env.example .env
# Edit .env with your GEE project and credentials path

# 3. Authenticate Drive (first time only)
uv run gee-exporter auth

# 4. Run a pipeline
uv run gee-exporter run examples/era5_lakes.yaml \
    --start 2020-01-01 --end 2020-02-01
```

## Pipeline configuration

Pipelines are declared as YAML files:

```yaml
version: "1"

builder:
  id: era5_daily
  config:
    catalog: era5_land_daily_image.json

tiles:
  manifest: continents_manifest.json

time:
  start: "2020-01-01"
  end: "2020-02-01"
  granularity: daily

export:
  drive_folder: gee_exporter_exports
  max_concurrent: 8

postprocess:
  - step: zonal_sample
    params:
      id_column: hylak_id
  - step: file_sink
    params:
      output_dir: ./results
      format: parquet
  - step: db_sink
    params:
      table: era5_forcing
```

See `examples/` for more patterns (download-only, custom steps, etc.).

## Project layout

```
packages/
  gee-exporter/                   # Core engine (Python)
  gee-exporter-dashboard-api/     # FastAPI monitoring API
  gee-exporter-dashboard-web/     # React dashboard
examples/                         # Sample pipeline YAML files
tests/                            # Core integration tests
```

## Dashboard projects

Dashboard-managed projects are pipeline-driven. Each project stores:

- a server-local `pipeline_path` pointing to a YAML pipeline
- runtime credentials and GEE project settings
- a start/end override used when launching `gee-exporter run`

The dashboard no longer shells out through the ERA5 shortcut path.

## Testing

Repo-level tests can be run directly from the repository root:

```bash
pytest -q
```

Or target individual package suites:

```bash
pytest -q packages/gee-exporter/tests
pytest -q packages/gee-exporter-dashboard-api/tests
```

## Extending with custom builders or steps

Register a custom `ImageBuilder`:

```python
# my_package/builders.py
from gee_exporter.core.builder import BuilderRegistry

class Sentinel2MedianBuilder:
    @property
    def bands(self): return ["B4", "B8"]
    @property
    def export_params(self): return {"scale": 10, "crs": "EPSG:4326", "maxPixels": 1e13}
    def build(self, *, time_start, time_end, region=None):
        import ee
        col = ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED")
        col = col.filterDate(str(time_start), str(time_end)).select(self.bands)
        if region:
            col = col.filterBounds(ee.Geometry(region.get("geometry", region)))
        return col.median()

BuilderRegistry.register("s2_median", Sentinel2MedianBuilder)
```

Or via `pyproject.toml` entry point:

```toml
[project.entry-points."gee_exporter.builders"]
s2_median = "my_package.builders:Sentinel2MedianBuilder"
```

## Environment variables

| Variable | Description | Default |
|----------|-------------|---------|
| `GEE_EXPORTER_GEE_PROJECT` | GEE Cloud project ID | required |
| `GEE_EXPORTER_CREDENTIALS_FILE` | OAuth client secrets JSON path | required |
| `GEE_EXPORTER_TOKEN_FILE` | OAuth token cache path | `~/.gee_exporter/token.json` |
| `GEE_EXPORTER_DRIVE_FOLDER` | Drive folder for exports | GEE default |
| `GEE_EXPORTER_JOB_DIR` | Job JSON directory | `./gee_exporter_jobs` |
| `GEE_EXPORTER_RAW_DIR` | Raw GeoTIFF directory | `./gee_exporter_raw` |
| `GEE_EXPORTER_SAMPLE_DIR` | Sample output directory | `./gee_exporter_sample` |
| `GEE_EXPORTER_MAX_CONCURRENT` | Max concurrent GEE tasks | `5` |
| `GEE_EXPORTER_POLL_INTERVAL` | Poll interval (seconds) | `15` |
| `GEE_EXPORTER_DB` | PostgreSQL database name | — |
| `GEE_EXPORTER_DB_USER` | PostgreSQL user | — |
| `GEE_EXPORTER_DB_PASSWORD` | PostgreSQL password | — |
| `GEE_EXPORTER_DB_HOST` | PostgreSQL host | `localhost` |
| `GEE_EXPORTER_DB_PORT` | PostgreSQL port | `5432` |
| `GEE_EXPORTER_LOG_LEVEL` | Root log level | `INFO` |
| `GEE_EXPORTER_LOG_DIR` | Session log directory | `./logs` |

## License

MIT
