"""PostprocessState: run the configured postprocess step chain on the downloaded GeoTIFF.

Replaces the separate SampleState + WriteState from the earlier pipeline design.  The
step chain is fully dynamic — each step is resolved from
:class:`~gee_exporter.core.postprocess.StepRegistry` at runtime.

The entire chain runs in the shared thread pool so the poll loop is not
blocked.  On completion the job advances to CLEANUP.
"""

from __future__ import annotations

import logging
from pathlib import Path

from gee_exporter.core.postprocess import Artifact, StepRegistry
from gee_exporter.jobs.models import (
    ArtifactSnapshot,
    JobRecord,
    JobState,
    PostprocessProgress,
)
from gee_exporter.state_machine.base import StateContext, TaskState

log = logging.getLogger(__name__)


def _job_context(record: JobRecord, sample_dir: Path) -> dict[str, str]:
    gee = record.spec.gee
    return {
        "job_id": record.spec.job_id,
        "export_name": record.spec.export_name,
        "time_start": gee.time_start,
        "time_end": gee.time_end,
        "tile_id": gee.tile_id,
        "work_dir": str(sample_dir),
    }


def _starting_artifact(record: JobRecord) -> Artifact:
    progress = record.postprocess_progress.current_artifact
    if progress is not None:
        return Artifact(
            path=Path(progress.path),
            format=progress.format,
            metadata=dict(progress.metadata),
        )

    raw_path = Path(record.local_raw_path)  # type: ignore[arg-type]
    gee = record.spec.gee
    return Artifact(
        path=raw_path,
        format="geotiff",
        metadata={
            "bands": gee.builder_config.get("bands", []),
            "time_start": gee.time_start,
            "time_end": gee.time_end,
            "tile_id": gee.tile_id,
        },
    )


def _run_postprocess_step(
    *,
    step_id: str,
    params: dict,
    artifact: Artifact,
    job_context: dict[str, str],
) -> ArtifactSnapshot:
    """Execute exactly one postprocess step in a worker thread."""
    step = StepRegistry.get(step_id, params)
    out = step.run(artifact, job_context)
    return ArtifactSnapshot(
        path=str(out.path),
        format=out.format,
        metadata=dict(out.metadata),
    )


class PostprocessState(TaskState):
    """Execute the postprocess step chain asynchronously.

    The step chain runs in the shared thread pool.  Each poll cycle checks
    whether the background future has completed.  On success, the job advances
    to CLEANUP.  On failure the job is failed (with retry via :meth:`fail`).
    """

    def handle(
        self,
        record: JobRecord,
        context: StateContext,
    ) -> tuple[JobRecord, TaskState | None]:
        from gee_exporter.state_machine.cleanup import (  # pylint: disable=import-outside-toplevel
            CleanupState,
        )

        job_id = record.spec.job_id

        current_artifact = record.postprocess_progress.current_artifact

        if not record.local_raw_path and current_artifact is None:
            log.error("Job %s: local_raw_path missing in PostprocessState", job_id)
            context.throttle.release()
            return record.fail("local_raw_path missing in PostprocessState"), None

        if current_artifact is None:
            raw_path = Path(record.local_raw_path)  # type: ignore[arg-type]
            if not raw_path.is_file():
                log.error("Job %s: raw file not found at %s", job_id, raw_path)
                context.throttle.release()
                return record.fail(f"Raw file not found: {raw_path}"), None
        else:
            artifact_path = Path(current_artifact.path)
            if not artifact_path.is_file():
                log.error("Job %s: resumable artifact missing at %s", job_id, artifact_path)
                context.throttle.release()
                return record.fail(f"Resumable artifact missing: {artifact_path}"), None

        steps = record.spec.postprocess.steps
        next_step_index = record.postprocess_progress.step_index + 1

        if not steps:
            updated = record.advance(
                JobState.CLEANUP,
                local_sample_path=record.local_raw_path,
            )
            return updated, CleanupState()

        if next_step_index >= len(steps):
            final_path = (
                current_artifact.path
                if current_artifact is not None
                else record.local_raw_path
            )
            updated = record.advance(
                JobState.CLEANUP,
                local_sample_path=final_path,
            )
            return updated, CleanupState()

        future = context.futures.get(job_id)

        if future is None:
            step_cfg = steps[next_step_index]
            log.info(
                "Job %s: submitting postprocess step %d/%d (%s)",
                job_id,
                next_step_index + 1,
                len(steps),
                step_cfg.step_id,
            )
            context.futures[job_id] = context.executor.submit(
                _run_postprocess_step,
                step_id=step_cfg.step_id,
                params=step_cfg.params,
                artifact=_starting_artifact(record),
                job_context=_job_context(record, context.sample_dir),
            )
            return record, None

        if not future.done():
            return record, None

        context.futures.pop(job_id, None)
        exc = future.exception()
        if exc:
            log.error("Job %s: postprocess step failed: %s", job_id, exc)
            context.throttle.release()
            return record.fail(f"Postprocess error: {exc}"), None

        snapshot: ArtifactSnapshot = future.result()
        progress = PostprocessProgress(
            step_index=next_step_index,
            current_artifact=snapshot,
        )
        log.info(
            "Job %s: postprocess step %d done → %s",
            job_id,
            next_step_index,
            snapshot.path,
        )
        if next_step_index + 1 >= len(steps):
            updated = record.advance(
                JobState.CLEANUP,
                local_sample_path=snapshot.path,
                postprocess_progress=progress,
            )
            return updated, CleanupState()
        return record.advance(
            JobState.POSTPROCESS,
            postprocess_progress=progress,
        ), None


__all__ = ["PostprocessState"]
