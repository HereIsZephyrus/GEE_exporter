"""HoldState: fast-track recovery, deduplication, and concurrency-slot acquisition.

On acquiring a slot the state submits a GEE export task by:
1. Looking up the :class:`~gee_exporter.core.builder.ImageBuilder` for
   ``record.spec.gee.builder_id`` via :class:`~gee_exporter.core.builder.BuilderRegistry`.
2. Calling ``builder.build(time_start=..., time_end=..., region=...)`` to get an ``ee.Image``.
3. Submitting ``ee.batch.Export.image.toDrive`` with ``builder.export_params``.

Fast-track shortcuts avoid re-submitting when artefacts already exist:
  * ``local_sample_path`` on disk → skip to POSTPROCESS (step chain already done)
  * ``local_raw_path`` on disk    → skip to POSTPROCESS (re-run step chain)
  * Drive file discoverable       → skip to DOWNLOAD
  * otherwise                     → fresh GEE export
"""

from __future__ import annotations

import logging
import os
from datetime import date

from gee_exporter.core.builder import BuilderRegistry
from gee_exporter.jobs.models import JobRecord, JobState
from gee_exporter.state_machine.base import StateContext, TaskState

log = logging.getLogger(__name__)


class HoldState(TaskState):
    """Wait for a concurrency slot, then start (or resume) the pipeline."""

    def handle(
        self,
        record: JobRecord,
        context: StateContext,
    ) -> tuple[JobRecord, TaskState | None]:
        from gee_exporter.state_machine.postprocess_state import (  # pylint: disable=import-outside-toplevel
            PostprocessState,
        )

        # ---- fast-track: sample already on disk → skip to POSTPROCESS -----
        if record.local_sample_path and os.path.isfile(record.local_sample_path):
            if not context.throttle.acquire():
                return record, None
            log.info(
                "Job %s: sample already exists at %s, fast-tracking to POSTPROCESS",
                record.spec.job_id,
                record.local_sample_path,
            )
            return record.advance(JobState.POSTPROCESS), PostprocessState()

        # ---- fast-track: raw raster already on disk → skip to POSTPROCESS --
        if record.local_raw_path and os.path.isfile(record.local_raw_path):
            if not context.throttle.acquire():
                return record, None
            log.info(
                "Job %s: raw file already exists at %s, fast-tracking to POSTPROCESS",
                record.spec.job_id,
                record.local_raw_path,
            )
            return record.advance(JobState.POSTPROCESS), PostprocessState()

        # ---- fast-track: Drive file known or discoverable → DOWNLOAD --------
        file_id = record.drive_file_id
        if not file_id:
            file_id = self._probe_drive(record, context)
        if file_id:
            if not context.throttle.acquire():
                return record, None
            log.info(
                "Job %s: Drive file %s found, fast-tracking to DOWNLOAD",
                record.spec.job_id,
                file_id,
            )
            from gee_exporter.state_machine.download import (  # pylint: disable=import-outside-toplevel
                DownloadState,
            )
            return record.advance(JobState.DOWNLOAD, drive_file_id=file_id), DownloadState()

        # ---- normal path: acquire slot and submit GEE export ----------------
        if not context.throttle.acquire():
            log.debug(
                "Job %s: no concurrency slot available (%s), staying in Hold",
                record.spec.job_id,
                context.throttle,
            )
            return record, None

        gee = record.spec.gee
        time_start = date.fromisoformat(gee.time_start)
        time_end = date.fromisoformat(gee.time_end)

        try:
            import ee  # pylint: disable=import-outside-toplevel,import-error

            builder = BuilderRegistry.get(gee.builder_id, gee.builder_config)
            image = builder.build(
                time_start=time_start,
                time_end=time_end,
                region=gee.region_geojson,
            )

            export_kwargs: dict = {
                "image": image,
                "description": record.spec.export_name,
                "fileNamePrefix": record.spec.export_name,
                **builder.export_params,
            }
            if gee.region_geojson is not None:
                export_kwargs["region"] = ee.Geometry(
                    gee.region_geojson.get("geometry", gee.region_geojson)
                )
            if gee.drive_folder:
                export_kwargs["folder"] = gee.drive_folder

            task = ee.batch.Export.image.toDrive(**export_kwargs)
            task.start()

            if not task.id:
                raise RuntimeError(
                    f"Submitted GEE task has no id for job={record.spec.job_id!r}"
                )

            task_id: str = task.id

        except Exception as exc:  # pylint: disable=broad-except
            context.throttle.release()
            log.error("Job %s: GEE submit failed: %s", record.spec.job_id, exc)
            return record.fail(str(exc)), None

        updated = record.advance(JobState.EXPORT, task_id=task_id)
        log.info("Job %s: submitted GEE task %s", record.spec.job_id, task_id)
        return updated, None

    @staticmethod
    def _probe_drive(record: JobRecord, context: StateContext) -> str | None:
        try:
            files = context.drive.find_files_by_name_prefix(
                record.spec.export_name,
                folder_name=record.spec.gee.drive_folder,
            )
        except Exception as exc:  # pylint: disable=broad-except
            log.debug(
                "Job %s: Drive probe failed (non-fatal): %s",
                record.spec.job_id,
                exc,
            )
            return None
        tif_files = [f for f in files if f["name"].endswith(".tif")]
        return tif_files[0]["id"] if tif_files else None


__all__ = ["HoldState"]
