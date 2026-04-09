"""CleanupState: delete intermediate artefacts, release the concurrency slot,
and mark the job as COMPLETED.

This is the **final active state** in the pipeline::

    HOLD → EXPORT → DOWNLOAD → POSTPROCESS → CLEANUP → COMPLETED

All cleanup operations are idempotent so a restart mid-cleanup simply
re-runs them without side-effects.

The raw GeoTIFF is always deleted.  The intermediate sample / postprocess
output (``local_sample_path``) is deleted unless any of the configured
postprocess steps is a ``file_sink`` (which already copied the output to the
user's output directory).
"""

from __future__ import annotations

import logging
import os

from gee_exporter.jobs.models import CleanupProgress, JobRecord, JobState
from gee_exporter.state_machine.base import StateContext, TaskState

log = logging.getLogger(__name__)


class CleanupState(TaskState):
    """Delete Drive export, local intermediate files, and release the throttle."""

    def handle(
        self,
        record: JobRecord,
        context: StateContext,
    ) -> tuple[JobRecord, TaskState | None]:
        progress = record.cleanup_progress

        # 1. Delete the temporary Drive export file (non-fatal).
        file_id = record.drive_file_id
        if not progress.drive_deleted and file_id:
            try:
                context.drive.delete_file(file_id)
                log.info("Job %s: deleted Drive file %s", record.spec.job_id, file_id)
            except Exception as exc:  # pylint: disable=broad-except
                log.warning(
                    "Job %s: Drive delete failed (non-fatal): %s",
                    record.spec.job_id,
                    exc,
                )
            return record.advance(
                JobState.CLEANUP,
                cleanup_progress=CleanupProgress(
                    drive_deleted=True,
                    raw_deleted=progress.raw_deleted,
                    sample_deleted=progress.sample_deleted,
                    throttle_released=progress.throttle_released,
                ),
            ), None
        if not progress.drive_deleted:
            log.debug("Job %s: no drive_file_id to delete", record.spec.job_id)
            return record.advance(
                JobState.CLEANUP,
                cleanup_progress=CleanupProgress(
                    drive_deleted=True,
                    raw_deleted=progress.raw_deleted,
                    sample_deleted=progress.sample_deleted,
                    throttle_released=progress.throttle_released,
                ),
            ), None

        # 2. Delete local raw GeoTIFF.
        if not progress.raw_deleted:
            _delete_file(record.local_raw_path, record.spec.job_id, "raw GeoTIFF")
            return record.advance(
                JobState.CLEANUP,
                cleanup_progress=CleanupProgress(
                    drive_deleted=progress.drive_deleted,
                    raw_deleted=True,
                    sample_deleted=progress.sample_deleted,
                    throttle_released=progress.throttle_released,
                ),
            ), None

        # 3. Delete intermediate postprocess output unless a file_sink step
        #    was configured (which already persisted it to the output dir).
        if not progress.sample_deleted:
            step_ids = [s.step_id for s in record.spec.postprocess.steps]
            if "file_sink" not in step_ids:
                _delete_file(
                    record.local_sample_path, record.spec.job_id, "postprocess output"
                )
            return record.advance(
                JobState.CLEANUP,
                cleanup_progress=CleanupProgress(
                    drive_deleted=progress.drive_deleted,
                    raw_deleted=progress.raw_deleted,
                    sample_deleted=True,
                    throttle_released=progress.throttle_released,
                ),
            ), None

        # 4. Release the concurrency slot.
        if not progress.throttle_released:
            context.throttle.release()
            return record.advance(
                JobState.CLEANUP,
                cleanup_progress=CleanupProgress(
                    drive_deleted=progress.drive_deleted,
                    raw_deleted=progress.raw_deleted,
                    sample_deleted=progress.sample_deleted,
                    throttle_released=True,
                ),
            ), None

        updated = record.advance(JobState.COMPLETED)
        log.info("Job %s: completed successfully", record.spec.job_id)
        return updated, None


def _delete_file(path: str | None, job_id: str, label: str) -> None:
    if not path:
        return
    try:
        os.unlink(path)
        log.debug("Job %s: deleted %s at %s", job_id, label, path)
    except FileNotFoundError:
        log.debug("Job %s: %s already absent at %s", job_id, label, path)
    except OSError as exc:
        log.warning("Job %s: could not delete %s at %s: %s", job_id, label, path, exc)


__all__ = ["CleanupState"]
