"""PostprocessState: run the configured postprocess step chain on the downloaded GeoTIFF.

Replaces the separate SampleState + WriteState from the hydrofetch origin.  The
step chain is fully dynamic — each step is resolved from
:class:`~gee_exporter.core.postprocess.StepRegistry` at runtime.

The entire chain runs in the shared thread pool so the poll loop is not
blocked.  On completion the job advances to CLEANUP.
"""

from __future__ import annotations

import logging
from pathlib import Path

from gee_exporter.core.postprocess import Artifact, StepRegistry
from gee_exporter.jobs.models import JobRecord, JobState
from gee_exporter.state_machine.base import StateContext, TaskState

log = logging.getLogger(__name__)


def _run_postprocess_chain(
    record: JobRecord,
    sample_dir: Path,
) -> str:
    """Execute the full step chain in a worker thread.

    Returns the path of the final artifact (used as ``local_sample_path``).
    """
    gee = record.spec.gee
    raw_path = Path(record.local_raw_path)  # type: ignore[arg-type]

    artifact = Artifact(
        path=raw_path,
        format="geotiff",
        metadata={
            "bands": gee.builder_config.get("bands", []),
            "time_start": gee.time_start,
            "time_end": gee.time_end,
            "tile_id": gee.tile_id,
        },
    )

    job_context = {
        "job_id": record.spec.job_id,
        "export_name": record.spec.export_name,
        "time_start": gee.time_start,
        "time_end": gee.time_end,
        "tile_id": gee.tile_id,
        "work_dir": str(sample_dir),
    }

    for step_cfg in record.spec.postprocess.steps:
        step = StepRegistry.get(step_cfg.step_id, step_cfg.params)
        log.debug(
            "Job %s: running step %r",
            record.spec.job_id,
            step_cfg.step_id,
        )
        artifact = step.run(artifact, job_context)

    return str(artifact.path)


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

        if not record.local_raw_path:
            log.error("Job %s: local_raw_path missing in PostprocessState", job_id)
            return record.fail("local_raw_path missing in PostprocessState"), None

        raw_path = Path(record.local_raw_path)
        if not raw_path.is_file():
            log.error("Job %s: raw file not found at %s", job_id, raw_path)
            return record.fail(f"Raw file not found: {raw_path}"), None

        future = context.futures.get(job_id)

        if future is None:
            log.info(
                "Job %s: submitting postprocess chain (%d step(s))",
                job_id,
                len(record.spec.postprocess.steps),
            )
            context.futures[job_id] = context.executor.submit(
                _run_postprocess_chain,
                record,
                context.sample_dir,
            )
            return record, None

        if not future.done():
            return record, None

        context.futures.pop(job_id, None)
        exc = future.exception()
        if exc:
            log.error("Job %s: postprocess chain failed: %s", job_id, exc)
            return record.fail(f"Postprocess error: {exc}"), None

        final_path: str = future.result()
        log.info("Job %s: postprocess chain done → %s", job_id, final_path)
        updated = record.advance(JobState.CLEANUP, local_sample_path=final_path)
        return updated, CleanupState()


__all__ = ["PostprocessState"]
