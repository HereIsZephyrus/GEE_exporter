"""ZonalSampleStep — area-weighted zonal mean sampling of a GeoTIFF.

Reads the downloaded GeoTIFF and a GeoJSON polygon file, then computes
an area-weighted mean pixel value for each polygon / feature.  Writes the
result to a Parquet file adjacent to the input and passes the Parquet artifact
to the next step.

Usage in pipeline YAML::

    postprocess:
      - step: zonal_sample
        params:
          geometry_path: lakes.geojson   # GeoJSON FeatureCollection
          id_column: hylak_id            # property identifying each feature
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from gee_exporter.core.postprocess import Artifact

log = logging.getLogger(__name__)


class ZonalSampleStep:
    """Sample a GeoTIFF by polygon geometries using area-weighted mean.

    Args:
        geometry_path: Path to a GeoJSON FeatureCollection with
            Polygon / MultiPolygon features.
        id_column: Name of the feature-identifier property in the GeoJSON
            (default ``"feature_id"``).
    """

    name = "zonal_sample"

    def __init__(self, geometry_path: str, id_column: str = "feature_id") -> None:
        self._geometry_path = Path(geometry_path)
        self._id_column = id_column

    def run(self, artifact: Artifact, job_context: dict[str, Any]) -> Artifact:
        """Sample *artifact.path* (GeoTIFF) and return a Parquet artifact.

        The output Parquet file is written to the same directory as the input
        with ``_sampled.parquet`` appended to the stem.

        Args:
            artifact: Must have ``format == "geotiff"``.
            job_context: Used for ``time_start`` metadata on the output.

        Returns:
            Artifact pointing to the Parquet file with format ``"parquet"``.
        """
        from gee_exporter.steps._raster import (  # pylint: disable=import-outside-toplevel
            sample_raster_by_polygons_weighted,
        )

        raster_path = artifact.path
        date_iso: str = job_context.get("time_start", "")

        sample_out = raster_path.parent / f"{raster_path.stem}_sampled.parquet"

        if sample_out.is_file() and sample_out.stat().st_size > 0:
            log.info("ZonalSampleStep: output already exists at %s, skipping", sample_out)
        else:
            df = sample_raster_by_polygons_weighted(
                raster_path=raster_path,
                geometry_path=self._geometry_path,
                id_column=self._id_column,
                date_iso=date_iso,
            )
            sample_out.parent.mkdir(parents=True, exist_ok=True)
            df.to_parquet(str(sample_out), index=False)
            log.info(
                "ZonalSampleStep: sampled %d features → %s",
                len(df),
                sample_out,
            )

        new_metadata = {
            **artifact.metadata,
            "id_column": self._id_column,
            "geometry_path": str(self._geometry_path),
        }
        return Artifact(path=sample_out, format="parquet", metadata=new_metadata)


__all__ = ["ZonalSampleStep"]
