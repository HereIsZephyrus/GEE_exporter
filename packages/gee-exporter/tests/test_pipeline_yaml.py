"""Tests for pipeline YAML loader."""

import textwrap
from pathlib import Path

import pytest

from gee_exporter.pipeline.loader import load_pipeline


def _write_yaml(tmp_path: Path, content: str) -> Path:
    p = tmp_path / "pipeline.yaml"
    p.write_text(textwrap.dedent(content))
    return p


def _write_geojson(tmp_path: Path, name: str = "lakes.geojson") -> Path:
    p = tmp_path / name
    p.write_text('{"type":"FeatureCollection","features":[]}')
    return p


def test_load_minimal(tmp_path):
    gj = _write_geojson(tmp_path)
    p = _write_yaml(tmp_path, f"""
        version: "1"
        builder:
          id: era5_daily
        tiles:
          geometry: {gj.name}
        time:
          start: "2020-01-01"
          end: "2020-02-01"
        postprocess: []
    """)
    cfg = load_pipeline(p)
    assert cfg.builder_id == "era5_daily"
    assert cfg.time_start == "2020-01-01"
    assert cfg.time_end == "2020-02-01"
    assert len(cfg.tiles) == 1
    assert cfg.tiles[0].tile_id == ""
    assert cfg.postprocess_steps == []


def test_load_with_postprocess_steps(tmp_path):
    gj = _write_geojson(tmp_path)
    out = tmp_path / "results"
    p = _write_yaml(tmp_path, f"""
        version: "1"
        builder:
          id: era5_daily
        tiles:
          geometry: {gj.name}
        time:
          start: "2021-01-01"
          end: "2021-02-01"
        postprocess:
          - step: zonal_sample
            params:
              id_column: hylak_id
          - step: file_sink
            params:
              output_dir: {out}
              format: parquet
    """)
    cfg = load_pipeline(p)
    assert len(cfg.postprocess_steps) == 2
    assert cfg.postprocess_steps[0]["step_id"] == "zonal_sample"
    assert cfg.postprocess_steps[1]["step_id"] == "file_sink"
    assert cfg.postprocess_steps[1]["params"]["format"] == "parquet"


def test_missing_builder_id_raises(tmp_path):
    gj = _write_geojson(tmp_path)
    p = _write_yaml(tmp_path, f"""
        version: "1"
        builder: {{}}
        tiles:
          geometry: {gj.name}
        time:
          start: "2020-01-01"
          end: "2020-02-01"
    """)
    with pytest.raises(ValueError, match="builder.id"):
        load_pipeline(p)


def test_missing_time_raises(tmp_path):
    gj = _write_geojson(tmp_path)
    p = _write_yaml(tmp_path, f"""
        version: "1"
        builder:
          id: era5_daily
        tiles:
          geometry: {gj.name}
        time: {{}}
    """)
    with pytest.raises(ValueError, match="time.start"):
        load_pipeline(p)


def test_export_defaults(tmp_path):
    gj = _write_geojson(tmp_path)
    p = _write_yaml(tmp_path, f"""
        version: "1"
        builder:
          id: era5_daily
        tiles:
          geometry: {gj.name}
        time:
          start: "2020-01-01"
          end: "2020-02-01"
        postprocess: []
    """)
    cfg = load_pipeline(p)
    assert cfg.drive_folder is None
    assert cfg.max_concurrent == 5


def test_file_not_found_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_pipeline(tmp_path / "nonexistent.yaml")


def test_both_geometry_and_manifest_raises(tmp_path):
    gj = _write_geojson(tmp_path)
    p = _write_yaml(tmp_path, f"""
        version: "1"
        builder:
          id: era5_daily
        tiles:
          geometry: {gj.name}
          manifest: manifest.json
        time:
          start: "2020-01-01"
          end: "2020-02-01"
        postprocess: []
    """)
    with pytest.raises(ValueError, match="not both"):
        load_pipeline(p)
