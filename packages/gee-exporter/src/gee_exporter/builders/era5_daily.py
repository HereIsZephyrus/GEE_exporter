"""Era5DailyImageBuilder — ImageBuilder for ECMWF/ERA5_LAND/DAILY_AGGR.

Builds a single-day, pre-aggregated ERA5-Land image from the GEE catalog.
The image is optionally clipped to a region and selects the bands declared
in the catalog spec.

Usage in pipeline YAML::

    builder:
      id: era5_daily
      config:
        catalog: era5_land_daily_image.json   # path or omit for bundled default
        bands: [temperature_2m, total_precipitation_sum]  # optional subset
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from gee_exporter.catalog.parser import ImageExportSpec, load_image_spec

log = logging.getLogger(__name__)


def _bundled_spec_path() -> Path:
    return Path(__file__).resolve().parent.parent / "catalog" / "era5_land_daily_image.json"


class Era5DailyImageBuilder:
    """Build one ERA5-Land daily pre-aggregated image per time window.

    The builder expects ``time_start == time_end - 1 day`` (i.e. a single
    calendar day).  It filters the ``ECMWF/ERA5_LAND/DAILY_AGGR`` collection
    to a 1-day window, selects the configured bands, and optionally clips to
    *region*.

    Args:
        catalog: Path to a catalog JSON file.  Defaults to the bundled
            ``era5_land_daily_image.json``.
        bands: Optional list of band names to select (subset of catalog bands).
            If omitted all catalog bands are used.
    """

    def __init__(
        self,
        catalog: str | None = None,
        bands: list[str] | None = None,
    ) -> None:
        catalog_path = Path(catalog) if catalog else _bundled_spec_path()
        self._spec: ImageExportSpec = load_image_spec(catalog_path)
        self._band_override: list[str] | None = bands

    @property
    def bands(self) -> list[str]:
        if self._band_override is not None:
            return list(self._band_override)
        return self._spec.band_names()

    @property
    def export_params(self) -> dict[str, Any]:
        return {
            "scale": self._spec.native_scale_m,
            "crs": self._spec.crs,
            "fileFormat": self._spec.file_format,
            "maxPixels": self._spec.max_pixels,
        }

    def build(
        self,
        *,
        time_start: date,
        time_end: date,
        region: dict[str, Any] | None = None,
    ) -> Any:
        """Return an ``ee.Image`` for the ERA5-Land daily window.

        Args:
            time_start: Inclusive start date.
            time_end: Exclusive end date (should be ``time_start + 1 day``).
            region: Optional GeoJSON Feature or Geometry to clip.

        Returns:
            An ``ee.Image`` with the configured bands.
        """
        import ee  # pylint: disable=import-outside-toplevel,import-error

        start_str = time_start.isoformat()
        end_str = time_end.isoformat()

        image = (
            ee.ImageCollection(self._spec.asset_id)
            .filterDate(start_str, end_str)
            .select(self.bands)
            .first()
        )

        if region is not None:
            geom_obj = ee.Geometry(region.get("geometry", region))
            image = image.clip(geom_obj)

        log.debug(
            "Era5DailyImageBuilder.build: asset=%s bands=%s window=[%s, %s)",
            self._spec.asset_id,
            self.bands,
            start_str,
            end_str,
        )
        return image


__all__ = ["Era5DailyImageBuilder"]
