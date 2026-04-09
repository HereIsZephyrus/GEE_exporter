"""Tests for dashboard project configuration persistence."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gee_exporter_dashboard_api.sources.projects import create_project, load_project


def _write_pipeline(tmp_path: Path) -> Path:
    geometry = tmp_path / "geometry.geojson"
    geometry.write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")
    pipeline = tmp_path / "pipeline.yaml"
    pipeline.write_text(
        "\n".join(
            [
                'version: "1"',
                "builder:",
                "  id: era5_daily",
                "tiles:",
                f"  geometry: {geometry.name}",
                "time:",
                '  start: "2020-01-01"',
                '  end: "2020-01-02"',
                "postprocess: []",
            ]
        ),
        encoding="utf-8",
    )
    return pipeline


def test_create_project_persists_absolute_pipeline_path(tmp_path):
    projects_dir = tmp_path / "projects"
    pipeline = _write_pipeline(tmp_path)

    cfg = create_project(
        projects_dir,
        {
            "project_name": "NDVI",
            "gee_project": "my-gee-project",
            "credentials_file": "/tmp/client-secret.json",
            "pipeline_path": str(pipeline),
            "start_date": "2020-01-01",
            "end_date": "2020-01-10",
            "max_concurrent": 4,
        },
    )

    loaded = load_project(projects_dir, cfg.project_id)

    assert loaded.pipeline_path == str(pipeline.resolve())
    config_json = json.loads((projects_dir / cfg.project_id / "config.json").read_text(encoding="utf-8"))
    assert config_json["pipeline_path"] == str(pipeline.resolve())


def test_create_project_rejects_missing_pipeline(tmp_path):
    with pytest.raises(ValueError, match="Pipeline file does not exist"):
        create_project(
            tmp_path / "projects",
            {
                "project_name": "Missing",
                "gee_project": "my-gee-project",
                "credentials_file": "/tmp/client-secret.json",
                "pipeline_path": str(tmp_path / "missing.yaml"),
                "start_date": "2020-01-01",
                "end_date": "2020-01-10",
            },
        )
