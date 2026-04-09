"""DownloadState: locate the Drive file and stream it to local raw storage.

Downloads are submitted to the shared thread pool so the runner's poll loop
is never blocked.  Each poll cycle checks whether the future has completed.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from gee_exporter.jobs.models import DownloadProgress, JobRecord, JobState
from gee_exporter.state_machine.base import StateContext, TaskState

log = logging.getLogger(__name__)


def _do_download(
    drive_download, file_id: str, tmp_dest, dest
) -> str:
    """Run in a worker thread — downloads the file and renames atomically."""
    tmp_dest.unlink(missing_ok=True)
    drive_download(file_id, tmp_dest)
    os.replace(tmp_dest, dest)
    return str(dest)


class DownloadState(TaskState):
    """Find the exported GeoTIFF on Google Drive and download it locally."""

    @staticmethod
    def _paths(record: JobRecord, context: StateContext) -> tuple[Path, Path]:
        progress = record.download_progress
        dest = (
            Path(progress.target_path)
            if progress.target_path
            else context.raw_dir / f"{record.spec.export_name}.tif"
        )
        tmp_dest = (
            Path(progress.tmp_path)
            if progress.tmp_path
            else dest.with_suffix(".tif.tmp")
        )
        return dest, tmp_dest

    def handle(
        self,
        record: JobRecord,
        context: StateContext,
    ) -> tuple[JobRecord, TaskState | None]:
        job_id = record.spec.job_id
        dest, tmp_dest = self._paths(record, context)

        if dest.is_file() and dest.stat().st_size > 0:
            log.info("Job %s: raw file already exists at %s, skipping download", job_id, dest)
            return record.advance(
                JobState.POSTPROCESS,
                local_raw_path=str(dest),
                download_progress=DownloadProgress(
                    target_path=str(dest),
                    tmp_path=str(tmp_dest),
                    completed=True,
                ),
            ), None

        future = context.futures.get(job_id)

        if future is None:
            file_id = record.drive_file_id
            if not file_id:
                file_id = self._find_drive_file(record, context)
                if not file_id:
                    return record, None

            log.info("Job %s: submitting download of Drive file %s", job_id, file_id)
            context.futures[job_id] = context.executor.submit(
                _do_download, context.drive.download_file, file_id, tmp_dest, dest,
            )
            return record.advance(
                record.state,
                drive_file_id=file_id,
                download_progress=DownloadProgress(
                    target_path=str(dest),
                    tmp_path=str(tmp_dest),
                    completed=False,
                ),
            ), None

        if not future.done():
            return record, None

        context.futures.pop(job_id, None)
        exc = future.exception()
        if exc:
            log.error("Job %s: download failed: %s", job_id, exc)
            context.throttle.release()
            failed = record.fail(f"Download error: {exc}")
            if not failed.state.is_terminal:
                failed = failed.advance(JobState.HOLD)
            return failed, None
        
        local_path = future.result()
        log.info("Job %s: downloaded to %s", job_id, local_path)
        return record.advance(
            JobState.POSTPROCESS,
            local_raw_path=local_path,
            download_progress=DownloadProgress(
                target_path=str(dest),
                tmp_path=str(tmp_dest),
                completed=True,
            ),
        ), None

    @staticmethod
    def _find_drive_file(record: JobRecord, context: StateContext) -> str | None:
        drive_folder = record.spec.gee.drive_folder
        try:
            files = context.drive.find_files_by_name_prefix(
                record.spec.export_name, folder_name=drive_folder,
            )
        except Exception as exc:  # pylint: disable=broad-except
            log.warning("Job %s: Drive file search error: %s – will retry", record.spec.job_id, exc)
            return None

        tif_files = [f for f in files if f["name"].endswith(".tif")]
        if not tif_files:
            log.debug("Job %s: no .tif files found for prefix %r yet", record.spec.job_id, record.spec.export_name)
            return None
        return tif_files[0]["id"]


__all__ = ["DownloadState"]
