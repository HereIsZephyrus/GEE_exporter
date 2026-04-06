"""FileSinkStep — copy the current artifact to an output directory.

Supports both GeoTIFF pass-through (for download-only pipelines) and Parquet
/ CSV copy (after zonal sampling).  The artifact is copied, not moved, so
intermediate files remain available for subsequent steps.

Usage in pipeline YAML::

    postprocess:
      - step: file_sink
        params:
          output_dir: ./results
          format: parquet   # "parquet", "csv", or "geotiff" (pass-through)
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Any

from gee_exporter.core.postprocess import Artifact

log = logging.getLogger(__name__)

_VALID_FORMATS = frozenset({"parquet", "csv", "geotiff"})


class FileSinkStep:
    """Copy the pipeline artifact to *output_dir*.

    When *format* is ``"csv"`` and the artifact is a Parquet file the step
    converts it on the fly.  When *format* matches the artifact format (or is
    ``"geotiff"`` for a GeoTIFF pass-through) the file is copied as-is.

    Args:
        output_dir: Destination directory (created if absent).
        format: Desired output format.  Defaults to ``"parquet"``.
    """

    name = "file_sink"

    def __init__(self, output_dir: str, format: str = "parquet") -> None:  # pylint: disable=redefined-builtin
        if format not in _VALID_FORMATS:
            raise ValueError(f"FileSinkStep format must be one of {sorted(_VALID_FORMATS)}")
        self._output_dir = Path(output_dir)
        self._format = format

    def run(self, artifact: Artifact, job_context: dict[str, Any]) -> Artifact:
        """Copy *artifact* to the configured output directory.

        Args:
            artifact: Current pipeline artifact.
            job_context: Unused; present for protocol compliance.

        Returns:
            The same artifact (path unchanged) — downstream steps still see
            the intermediate file.
        """
        self._output_dir.mkdir(parents=True, exist_ok=True)

        src = artifact.path

        if self._format == "csv" and artifact.format == "parquet":
            dest = self._output_dir / src.with_suffix(".csv").name
            import pandas as pd  # pylint: disable=import-outside-toplevel
            pd.read_parquet(str(src)).to_csv(str(dest), index=False)
            log.info("FileSinkStep: converted parquet → CSV at %s", dest)
        else:
            dest = self._output_dir / src.name
            shutil.copy2(src, dest)
            log.info("FileSinkStep: copied %s → %s", src.name, dest)

        return artifact  # pass artifact unchanged to next step


__all__ = ["FileSinkStep"]
