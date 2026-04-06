"""Load and validate pipeline YAML configuration files.

Pipeline YAML schema (version ``"1"``)::

    version: "1"

    builder:
      id: era5_daily
      config:
        catalog: era5_land_daily_image.json   # optional, uses bundled default

    tiles:
      manifest: continents_manifest.json      # mutually exclusive with geometry
      # OR:
      geometry: lakes.geojson                 # single-tile mode

    time:
      start: "2020-01-01"
      end: "2020-02-01"
      granularity: daily    # only "daily" supported in v1

    export:
      drive_folder: gee_exporter_exports      # optional
      max_concurrent: 8                       # optional, default 5

    postprocess:
      - step: zonal_sample
        params:
          geometry_path: lakes.geojson
          id_column: hylak_id
      - step: file_sink
        params:
          output_dir: ./results
          format: parquet
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger(__name__)

_SUPPORTED_VERSIONS = frozenset({"1"})
_SUPPORTED_GRANULARITIES = frozenset({"daily"})


@dataclass
class TileEntry:
    tile_id: str
    geometry_path: str
    region_geojson: dict[str, Any] | None = None


@dataclass
class PipelineConfig:
    """Parsed, validated pipeline configuration."""

    builder_id: str
    builder_config: dict[str, Any]
    time_start: str
    time_end: str
    time_granularity: str
    tiles: list[TileEntry]
    drive_folder: str | None
    max_concurrent: int
    postprocess_steps: list[dict[str, Any]]  # [{step_id, params}, ...]
    source_path: Path | None = field(default=None, compare=False)


def load_pipeline(path: str | Path) -> PipelineConfig:
    """Parse a pipeline YAML file into a :class:`PipelineConfig`.

    All relative paths inside the YAML are resolved relative to the YAML
    file's directory.

    Args:
        path: Path to the pipeline ``.yaml`` / ``.yml`` file.

    Returns:
        Validated :class:`PipelineConfig`.

    Raises:
        FileNotFoundError: If *path* does not exist.
        ValueError: If the YAML is structurally invalid.
    """
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Pipeline file not found: {p}")

    base_dir = p.parent

    with p.open(encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)

    if not isinstance(raw, dict):
        raise ValueError("Pipeline YAML root must be a mapping")

    version = str(raw.get("version", "1"))
    if version not in _SUPPORTED_VERSIONS:
        raise ValueError(
            f"Unsupported pipeline version {version!r}. "
            f"Supported: {sorted(_SUPPORTED_VERSIONS)}"
        )

    # --- builder -------------------------------------------------------
    builder_raw = raw.get("builder") or {}
    builder_id = str(builder_raw.get("id", "")).strip()
    if not builder_id:
        raise ValueError("pipeline.builder.id is required")
    builder_config: dict[str, Any] = dict(builder_raw.get("config") or {})

    # --- time ----------------------------------------------------------
    time_raw = raw.get("time") or {}
    time_start = str(time_raw.get("start", "")).strip()
    time_end = str(time_raw.get("end", "")).strip()
    if not time_start or not time_end:
        raise ValueError("pipeline.time.start and pipeline.time.end are required")
    granularity = str(time_raw.get("granularity", "daily")).strip()
    if granularity not in _SUPPORTED_GRANULARITIES:
        raise ValueError(
            f"Unsupported granularity {granularity!r}. "
            f"Supported: {sorted(_SUPPORTED_GRANULARITIES)}"
        )

    # --- tiles ---------------------------------------------------------
    tiles_raw = raw.get("tiles") or {}
    tiles = _parse_tiles(tiles_raw, base_dir)

    # --- export --------------------------------------------------------
    export_raw = raw.get("export") or {}
    drive_folder: str | None = str(export_raw.get("drive_folder", "")).strip() or None
    max_concurrent = int(export_raw.get("max_concurrent", 5))

    # --- postprocess ---------------------------------------------------
    pp_raw = raw.get("postprocess") or []
    postprocess_steps = _parse_postprocess(pp_raw)

    log.debug(
        "Loaded pipeline: builder=%s tiles=%d steps=%d",
        builder_id,
        len(tiles),
        len(postprocess_steps),
    )
    return PipelineConfig(
        builder_id=builder_id,
        builder_config=builder_config,
        time_start=time_start,
        time_end=time_end,
        time_granularity=granularity,
        tiles=tiles,
        drive_folder=drive_folder,
        max_concurrent=max_concurrent,
        postprocess_steps=postprocess_steps,
        source_path=p,
    )


def _parse_tiles(tiles_raw: dict[str, Any], base_dir: Path) -> list[TileEntry]:
    manifest_path_raw: str = str(tiles_raw.get("manifest", "")).strip()
    geometry_path_raw: str = str(tiles_raw.get("geometry", "")).strip()

    if manifest_path_raw and geometry_path_raw:
        raise ValueError("pipeline.tiles: specify either 'manifest' or 'geometry', not both")

    if not manifest_path_raw and not geometry_path_raw:
        raise ValueError("pipeline.tiles: one of 'manifest' or 'geometry' is required")

    if manifest_path_raw:
        return _parse_manifest(base_dir / manifest_path_raw)

    # Legacy single-tile mode
    gp = base_dir / geometry_path_raw
    if not gp.is_file():
        raise FileNotFoundError(f"pipeline.tiles.geometry not found: {gp}")
    region_path_raw = str(tiles_raw.get("region", "")).strip()
    region_geojson = None
    if region_path_raw:
        rp = base_dir / region_path_raw
        if not rp.is_file():
            raise FileNotFoundError(f"pipeline.tiles.region not found: {rp}")
        with rp.open(encoding="utf-8") as fh:
            region_geojson = json.load(fh)
    return [TileEntry(tile_id="", geometry_path=str(gp), region_geojson=region_geojson)]


def _parse_manifest(manifest_path: Path) -> list[TileEntry]:
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Tile manifest not found: {manifest_path}")
    with manifest_path.open(encoding="utf-8") as fh:
        manifest = json.load(fh)
    tiles_raw = manifest.get("tiles")
    if not tiles_raw:
        raise ValueError(f"Tile manifest has no 'tiles' list: {manifest_path}")

    result: list[TileEntry] = []
    for entry in tiles_raw:
        tile_id = str(entry.get("tile_id", "")).strip()
        if not tile_id:
            raise ValueError("Each tile manifest entry must have a non-empty 'tile_id'")
        raw_gp = str(entry.get("geometry_path", "")).strip()
        if not raw_gp:
            raise ValueError(f"Tile '{tile_id}' has no 'geometry_path'")
        gp = Path(raw_gp)
        if not gp.is_absolute():
            gp = manifest_path.parent / gp
        gp = gp.resolve()
        if not gp.is_file():
            raise FileNotFoundError(f"geometry_path not found for tile '{tile_id}': {gp}")

        region_geojson = None
        raw_rp = str(entry.get("region_path", "")).strip()
        if raw_rp:
            rp = Path(raw_rp)
            if not rp.is_absolute():
                rp = manifest_path.parent / rp
            rp = rp.resolve()
            if not rp.is_file():
                raise FileNotFoundError(f"region_path not found for tile '{tile_id}': {rp}")
            with rp.open(encoding="utf-8") as fh:
                region_geojson = json.load(fh)
        result.append(TileEntry(tile_id=tile_id, geometry_path=str(gp), region_geojson=region_geojson))

    return result


def _parse_postprocess(pp_raw: list) -> list[dict[str, Any]]:
    if not isinstance(pp_raw, list):
        raise ValueError("pipeline.postprocess must be a list")
    result = []
    for i, item in enumerate(pp_raw):
        if not isinstance(item, dict):
            raise ValueError(f"pipeline.postprocess[{i}] must be a mapping")
        step_id = str(item.get("step", "")).strip()
        if not step_id:
            raise ValueError(f"pipeline.postprocess[{i}].step is required")
        params = dict(item.get("params") or {})
        result.append({"step_id": step_id, "params": params})
    return result


__all__ = ["PipelineConfig", "TileEntry", "load_pipeline"]
