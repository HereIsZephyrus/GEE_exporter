"""PostprocessStep Protocol, Artifact dataclass, and StepRegistry.

A :class:`PostprocessStep` is one node in the post-export processing chain.
Each step receives an :class:`Artifact` describing the current output file and
returns a (possibly updated) :class:`Artifact` for the next step.

Built-in steps (registered via entry points):
    ``zonal_sample`` – :class:`~gee_exporter.steps.zonal_sample.ZonalSampleStep`
    ``file_sink``    – :class:`~gee_exporter.steps.file_sink.FileSinkStep`
    ``db_sink``      – :class:`~gee_exporter.steps.db_sink.DbSinkStep`

Third-party steps can be registered via the ``gee_exporter.steps`` entry point
group, or programmatically with :meth:`StepRegistry.register`.

Example (programmatic)::

    from gee_exporter.core.postprocess import StepRegistry, Artifact

    class S3UploadStep:
        name = "s3_upload"
        def __init__(self, bucket: str, prefix: str = ""):
            self._bucket = bucket
            self._prefix = prefix
        def run(self, artifact, job_context):
            import boto3
            s3 = boto3.client("s3")
            key = f"{self._prefix}/{artifact.path.name}"
            s3.upload_file(str(artifact.path), self._bucket, key)
            return artifact   # pass artifact unchanged to the next step

    StepRegistry.register("s3_upload", S3UploadStep)
"""

from __future__ import annotations

import importlib.metadata
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

log = logging.getLogger(__name__)


@dataclass
class Artifact:
    """Describes the current output file flowing through the postprocess chain.

    Attributes:
        path: Local filesystem path to the current output file.
        format: Logical format string: ``"geotiff"``, ``"parquet"``, or
            ``"csv"``.  Steps may change the format as they transform the file.
        metadata: Arbitrary key/value metadata passed between steps (e.g.
            ``band_names``, ``time_start``, ``id_column``).
    """

    path: Path
    format: str
    metadata: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class PostprocessStep(Protocol):
    """Protocol for one step in the post-export processing chain.

    A step must be idempotent where possible — the pipeline may re-run a step
    after a restart.
    """

    name: str

    def run(self, artifact: Artifact, job_context: dict[str, Any]) -> Artifact:
        """Execute this step and return the resulting :class:`Artifact`.

        Args:
            artifact: Current pipeline artifact (input file + metadata).
            job_context: Read-only dict with job-level metadata:
                ``job_id``, ``export_name``, ``time_start``, ``time_end``,
                ``tile_id``, ``work_dir`` (scratch directory for this job).

        Returns:
            The (possibly updated) artifact for the next step.
        """
        ...


class StepRegistry:
    """Registry that maps string identifiers to :class:`PostprocessStep` classes.

    Entry points in the ``gee_exporter.steps`` group are loaded lazily on first
    access.  Programmatic registration is always available via :meth:`register`.
    """

    _steps: dict[str, type] = {}
    _loaded: bool = False

    @classmethod
    def register(cls, name: str, step_cls: type) -> None:
        """Register *step_cls* under *name*.

        Args:
            name: Identifier used in pipeline config (e.g. ``"zonal_sample"``).
            step_cls: Class whose constructor accepts the ``params`` dict keys
                as keyword arguments and whose instance satisfies
                :class:`PostprocessStep`.
        """
        cls._steps[name] = step_cls
        log.debug("StepRegistry: registered %r → %s", name, step_cls.__qualname__)

    @classmethod
    def get(cls, name: str, params: dict | None = None) -> PostprocessStep:
        """Return a :class:`PostprocessStep` instance for *name*.

        Args:
            name: Step identifier (e.g. ``"zonal_sample"``).
            params: Dict of keyword arguments forwarded to the step's
                constructor.  ``None`` is treated as an empty dict.

        Raises:
            KeyError: If *name* is not registered.
        """
        cls._load_entry_points()
        if name not in cls._steps:
            available = sorted(cls._steps)
            raise KeyError(
                f"Unknown postprocess step {name!r}. Available: {available}"
            )
        return cls._steps[name](**(params or {}))

    @classmethod
    def available(cls) -> list[str]:
        """Return sorted list of registered step names."""
        cls._load_entry_points()
        return sorted(cls._steps)

    @classmethod
    def _load_entry_points(cls) -> None:
        if cls._loaded:
            return
        cls._loaded = True
        for ep in importlib.metadata.entry_points(group="gee_exporter.steps"):
            cls._steps.setdefault(ep.name, ep.load())
            log.debug("StepRegistry: loaded entry-point %r", ep.name)


__all__ = ["Artifact", "PostprocessStep", "StepRegistry"]
