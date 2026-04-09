"""Job specification and runtime record models.

``JobSpec`` captures *what* to do; ``JobRecord`` extends it with *where we are*
at runtime.  Both are fully JSON-serialisable so recovery across process
restarts requires no pickle or in-memory object reconstruction.

Key changes from the original predecessor:
- ``date_iso`` replaced by ``gee.time_start`` + ``gee.time_end`` (supports any
  temporal granularity, not just daily).
- ``SampleParams`` + ``WriteParams`` replaced by ``PostprocessConfig`` (ordered
  list of ``StepConfig`` objects — fully open to extension via registry).
- ``GeeExportParams`` now holds ``builder_id`` + ``builder_config`` instead of
  inline asset/band fields (dataset logic belongs in the builder, not the job).
- No ``hylak_id`` or ERA5-specific names anywhere in the model.
- ``JobState.POSTPROCESS`` replaces ``SAMPLE`` + ``WRITE``.
"""

from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

_KEEP = object()


class JobState(str, Enum):
    """Ordered states of a gee-exporter job.

    Pipeline order::

        HOLD → EXPORT → DOWNLOAD → POSTPROCESS → CLEANUP → COMPLETED
    """

    HOLD = "hold"
    EXPORT = "export"
    DOWNLOAD = "download"
    POSTPROCESS = "postprocess"
    CLEANUP = "cleanup"
    COMPLETED = "completed"
    FAILED = "failed"

    @property
    def is_terminal(self) -> bool:
        """Return True for states that will never advance further."""
        return self in (JobState.COMPLETED, JobState.FAILED)

    @property
    def is_active(self) -> bool:
        """Return True for states that hold a concurrency slot."""
        return self not in (JobState.HOLD, JobState.COMPLETED, JobState.FAILED)


# ---------------------------------------------------------------------------
# GEE export parameters
# ---------------------------------------------------------------------------


@dataclass
class GeeExportParams:
    """Parameters for the GEE Export.image.toDrive step.

    Attributes:
        builder_id: Registered :class:`~gee_exporter.core.builder.ImageBuilder`
            name (e.g. ``"era5_daily"``).
        builder_config: Keyword arguments forwarded to the builder's
            constructor (e.g. ``{"catalog": "era5_land_daily_image.json"}``).
        time_start: Inclusive start of the export time window (ISO date string).
        time_end: Exclusive end of the export time window (ISO date string).
        region_geojson: Optional GeoJSON Feature or Geometry dict used to clip
            the image.  ``None`` = full global extent.
        drive_folder: Target Google Drive folder name.  ``None`` = GEE default.
        tile_id: Spatial tile identifier (empty string for single-tile runs).
    """

    builder_id: str
    builder_config: dict[str, Any]
    time_start: str
    time_end: str
    region_geojson: dict[str, Any] | None = None
    drive_folder: str | None = None
    tile_id: str = ""


# ---------------------------------------------------------------------------
# Postprocess configuration
# ---------------------------------------------------------------------------


@dataclass
class StepConfig:
    """Configuration for one postprocess step.

    Attributes:
        step_id: Registered :class:`~gee_exporter.core.postprocess.PostprocessStep`
            name (e.g. ``"zonal_sample"``, ``"file_sink"``, ``"db_sink"``).
        params: Keyword arguments forwarded to the step's constructor.
    """

    step_id: str
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class PostprocessConfig:
    """Ordered list of postprocess steps to execute after download.

    An empty ``steps`` list means the pipeline downloads the GeoTIFF and
    stops after cleanup — useful for download-only workflows.
    """

    steps: list[StepConfig] = field(default_factory=list)


@dataclass
class ArtifactSnapshot:
    """JSON-serialisable snapshot of a postprocess artifact."""

    path: str
    format: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class PostprocessProgress:
    """Persisted progress for step-by-step postprocess recovery."""

    step_index: int = -1
    current_artifact: ArtifactSnapshot | None = None


@dataclass
class CleanupProgress:
    """Persisted progress for idempotent cleanup recovery."""

    drive_deleted: bool = False
    raw_deleted: bool = False
    sample_deleted: bool = False
    throttle_released: bool = False


@dataclass
class DownloadProgress:
    """Persisted progress for resumable Drive downloads."""

    target_path: str = ""
    tmp_path: str = ""
    completed: bool = False


# ---------------------------------------------------------------------------
# Complete job specification
# ---------------------------------------------------------------------------


@dataclass
class JobSpec:
    """Immutable description of one gee-exporter export job."""

    job_id: str
    export_name: str
    gee: GeeExportParams
    postprocess: PostprocessConfig


# ---------------------------------------------------------------------------
# Runtime record
# ---------------------------------------------------------------------------


@dataclass
class JobRecord:
    """Mutable runtime state of one job, extending :class:`JobSpec`.

    All fields are JSON-serialisable so the record can be persisted to and
    recovered from a ``<job_id>.json`` file without pickling.
    """

    spec: JobSpec
    state: JobState = JobState.HOLD
    task_id: str | None = None
    drive_file_id: str | None = None
    local_raw_path: str | None = None
    local_sample_path: str | None = None
    attempt: int = 0
    max_attempts: int = 3
    last_error: str | None = None
    download_progress: DownloadProgress = field(default_factory=DownloadProgress)
    postprocess_progress: PostprocessProgress = field(default_factory=PostprocessProgress)
    cleanup_progress: CleanupProgress = field(default_factory=CleanupProgress)
    created_at: str = field(
        default_factory=lambda: datetime.now(tz=timezone.utc).isoformat()
    )
    updated_at: str = field(
        default_factory=lambda: datetime.now(tz=timezone.utc).isoformat()
    )

    def advance(
        self,
        new_state: JobState,
        *,
        task_id: str | None | object = _KEEP,
        drive_file_id: str | None | object = _KEEP,
        local_raw_path: str | None | object = _KEEP,
        local_sample_path: str | None | object = _KEEP,
        download_progress: DownloadProgress | object = _KEEP,
        postprocess_progress: PostprocessProgress | object = _KEEP,
        cleanup_progress: CleanupProgress | object = _KEEP,
    ) -> "JobRecord":
        """Return a new :class:`JobRecord` advanced to *new_state*."""
        return dataclasses.replace(
            self,
            state=new_state,
            task_id=self.task_id if task_id is _KEEP else task_id,
            drive_file_id=self.drive_file_id if drive_file_id is _KEEP else drive_file_id,
            local_raw_path=self.local_raw_path if local_raw_path is _KEEP else local_raw_path,
            local_sample_path=(
                self.local_sample_path if local_sample_path is _KEEP else local_sample_path
            ),
            download_progress=(
                self.download_progress
                if download_progress is _KEEP else download_progress
            ),
            postprocess_progress=(
                self.postprocess_progress
                if postprocess_progress is _KEEP else postprocess_progress
            ),
            cleanup_progress=(
                self.cleanup_progress
                if cleanup_progress is _KEEP else cleanup_progress
            ),
            updated_at=datetime.now(tz=timezone.utc).isoformat(),
        )

    def fail(self, error: str) -> "JobRecord":
        """Return a record in FAILED state (or HOLD if retries remain)."""
        new_attempt = self.attempt + 1
        if new_attempt < self.max_attempts:
            return dataclasses.replace(
                self,
                state=JobState.HOLD,
                attempt=new_attempt,
                last_error=error,
                task_id=None,
                drive_file_id=None,
                download_progress=DownloadProgress(),
                cleanup_progress=CleanupProgress(),
                updated_at=datetime.now(tz=timezone.utc).isoformat(),
            )
        return dataclasses.replace(
            self,
            state=JobState.FAILED,
            attempt=new_attempt,
            last_error=error,
            updated_at=datetime.now(tz=timezone.utc).isoformat(),
        )


# ---------------------------------------------------------------------------
# Serialisation helpers
# ---------------------------------------------------------------------------


def _spec_to_dict(spec: JobSpec) -> dict[str, Any]:
    return {
        "job_id": spec.job_id,
        "export_name": spec.export_name,
        "gee": dataclasses.asdict(spec.gee),
        "postprocess": {
            "steps": [
                {"step_id": s.step_id, "params": s.params}
                for s in spec.postprocess.steps
            ]
        },
    }


def _spec_from_dict(data: dict[str, Any]) -> JobSpec:
    gee_raw = data["gee"]
    pp_raw = data.get("postprocess", {})
    steps = [
        StepConfig(step_id=s["step_id"], params=s.get("params", {}))
        for s in pp_raw.get("steps", [])
    ]
    return JobSpec(
        job_id=data["job_id"],
        export_name=data["export_name"],
        gee=GeeExportParams(**gee_raw),
        postprocess=PostprocessConfig(steps=steps),
    )


def record_to_dict(record: JobRecord) -> dict[str, Any]:
    """Serialise a :class:`JobRecord` to a JSON-safe dict."""
    return {
        "spec": _spec_to_dict(record.spec),
        "state": record.state.value,
        "task_id": record.task_id,
        "drive_file_id": record.drive_file_id,
        "local_raw_path": record.local_raw_path,
        "local_sample_path": record.local_sample_path,
        "attempt": record.attempt,
        "max_attempts": record.max_attempts,
        "last_error": record.last_error,
        "download_progress": dataclasses.asdict(record.download_progress),
        "postprocess_progress": dataclasses.asdict(record.postprocess_progress),
        "cleanup_progress": dataclasses.asdict(record.cleanup_progress),
        "created_at": record.created_at,
        "updated_at": record.updated_at,
    }


def record_from_dict(data: dict[str, Any]) -> JobRecord:
    """Deserialise a :class:`JobRecord` from a dict."""
    return JobRecord(
        spec=_spec_from_dict(data["spec"]),
        state=JobState(data["state"]),
        task_id=data.get("task_id"),
        drive_file_id=data.get("drive_file_id"),
        local_raw_path=data.get("local_raw_path"),
        local_sample_path=data.get("local_sample_path"),
        attempt=data.get("attempt", 0),
        max_attempts=data.get("max_attempts", 3),
        last_error=data.get("last_error"),
        download_progress=DownloadProgress(**(data.get("download_progress") or {})),
        postprocess_progress=PostprocessProgress(
            step_index=(data.get("postprocess_progress") or {}).get("step_index", -1),
            current_artifact=(
                ArtifactSnapshot(**artifact_raw)
                if (artifact_raw := (data.get("postprocess_progress") or {}).get("current_artifact"))
                else None
            ),
        ),
        cleanup_progress=CleanupProgress(**(data.get("cleanup_progress") or {})),
        created_at=data.get("created_at", ""),
        updated_at=data.get("updated_at", ""),
    )


def record_to_json(record: JobRecord) -> str:
    """Serialise *record* to a JSON string."""
    return json.dumps(record_to_dict(record), indent=2)


def record_from_json(text: str) -> JobRecord:
    """Deserialise a :class:`JobRecord` from a JSON string."""
    return record_from_dict(json.loads(text))


def record_from_file(path: Path) -> JobRecord:
    """Load a :class:`JobRecord` from a JSON file."""
    with path.open(encoding="utf-8") as fh:
        return record_from_dict(json.load(fh))


__all__ = [
    "GeeExportParams",
    "ArtifactSnapshot",
    "CleanupProgress",
    "DownloadProgress",
    "JobRecord",
    "JobSpec",
    "JobState",
    "PostprocessProgress",
    "PostprocessConfig",
    "StepConfig",
    "record_from_dict",
    "record_from_file",
    "record_from_json",
    "record_to_dict",
    "record_to_json",
]
