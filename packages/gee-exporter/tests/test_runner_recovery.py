"""Recovery and failure-path tests for runner/state-machine behavior."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from gee_exporter.core.postprocess import Artifact, StepRegistry
from gee_exporter.jobs.models import (
    CleanupProgress,
    GeeExportParams,
    JobRecord,
    JobSpec,
    JobState,
    PostprocessConfig,
    StepConfig,
)
from gee_exporter.jobs.store import JobStore
from gee_exporter.monitor.runner import JobRunner
from gee_exporter.monitor.throttle import ConcurrencyThrottle
from gee_exporter.state_machine.base import StateContext
from gee_exporter.state_machine.postprocess_state import PostprocessState


def _make_spec(
    job_id: str = "job-001",
    export_name: str | None = None,
    steps: list[StepConfig] | None = None,
) -> JobSpec:
    return JobSpec(
        job_id=job_id,
        export_name=export_name or f"export_{job_id}",
        gee=GeeExportParams(
            builder_id="test_builder",
            builder_config={},
            time_start="2020-01-01",
            time_end="2020-01-02",
        ),
        postprocess=PostprocessConfig(steps=list(steps or [])),
    )


def _make_drive():
    return SimpleNamespace(
        find_files_by_name_prefix=lambda *args, **kwargs: [],
        download_file=lambda *args, **kwargs: None,
        delete_file=lambda *args, **kwargs: None,
    )


class _FakeDriveWithDownload:
    def __init__(self, payload: bytes = b"raw-data") -> None:
        self.payload = payload
        self.download_calls: list[tuple[str, str]] = []
        self.delete_calls: list[str] = []

    def find_files_by_name_prefix(self, *args, **kwargs):
        return []

    def download_file(self, file_id: str, dest: Path) -> None:
        self.download_calls.append((file_id, str(dest)))
        dest.write_bytes(self.payload)

    def delete_file(self, file_id: str) -> None:
        self.delete_calls.append(file_id)


def _make_context(
    tmp_path: Path,
    *,
    throttle: ConcurrencyThrottle | None = None,
) -> StateContext:
    raw_dir = tmp_path / "raw"
    sample_dir = tmp_path / "sample"
    raw_dir.mkdir()
    sample_dir.mkdir()
    return StateContext(
        drive=_make_drive(),
        throttle=throttle or ConcurrencyThrottle(max_concurrent=2),
        raw_dir=raw_dir,
        sample_dir=sample_dir,
        executor=ThreadPoolExecutor(max_workers=1),
    )


def test_job_runner_restart_from_export_with_task_id_keeps_polling_and_never_requeues(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
):
    job_dir = tmp_path / "jobs"
    raw_dir = tmp_path / "raw"
    sample_dir = tmp_path / "sample"
    raw_dir.mkdir()
    sample_dir.mkdir()

    store = JobStore(job_dir)
    store.save(
        JobRecord(
            spec=_make_spec("export-job"),
            state=JobState.EXPORT,
            task_id="task-123",
        )
    )

    statuses = iter([
        {"state": "RUNNING"},
        {"state": "COMPLETED"},
    ])
    hold_calls: list[str] = []

    monkeypatch.setattr(
        "gee_exporter.state_machine.export_state.check_task_status",
        lambda task_id: next(statuses),
    )

    def _unexpected_hold(*args, **kwargs):
        hold_calls.append("hold")
        raise AssertionError("Export recovery should not requeue to Hold when task_id exists")

    monkeypatch.setattr(
        "gee_exporter.state_machine.hold.HoldState.handle",
        _unexpected_hold,
    )

    runner = JobRunner.from_config(
        job_dir=job_dir,
        raw_dir=raw_dir,
        sample_dir=sample_dir,
        drive=_make_drive(),
        max_concurrent=2,
        poll_interval=0.0,
    )

    try:
        recovered = store.load("export-job")
        assert recovered is not None
        assert recovered.state == JobState.EXPORT
        assert recovered.task_id == "task-123"
        assert runner._active_ids == {"export-job"}
        assert list(runner._hold_queue) == []

        first_changed = runner.step_once()
        still_export = store.load("export-job")

        assert first_changed == 0
        assert still_export is not None
        assert still_export.state == JobState.EXPORT
        assert still_export.task_id == "task-123"
        assert runner._active_ids == {"export-job"}
        assert list(runner._hold_queue) == []

        second_changed = runner.step_once()
        moved_to_download = store.load("export-job")

        assert second_changed == 1
        assert moved_to_download is not None
        assert moved_to_download.state == JobState.DOWNLOAD
        assert moved_to_download.task_id == "task-123"
        assert runner._active_ids == {"export-job"}
        assert list(runner._hold_queue) == []
        assert hold_calls == []
    finally:
        runner._context.executor.shutdown(wait=False)


def test_job_runner_recovery_does_not_rewind_download_or_cleanup_to_hold(tmp_path):
    job_dir = tmp_path / "jobs"
    raw_dir = tmp_path / "raw"
    sample_dir = tmp_path / "sample"
    raw_dir.mkdir()
    sample_dir.mkdir()

    store = JobStore(job_dir)
    download_record = JobRecord(
        spec=_make_spec("download-job"),
        state=JobState.DOWNLOAD,
        task_id="task-123",
        drive_file_id="drive-download",
    )
    cleanup_record = JobRecord(
        spec=_make_spec("cleanup-job"),
        state=JobState.CLEANUP,
        drive_file_id="drive-cleanup",
        local_raw_path=str(raw_dir / "cleanup-job.tif"),
        local_sample_path=str(sample_dir / "cleanup-job.parquet"),
    )
    store.save(download_record)
    store.save(cleanup_record)

    runner = JobRunner.from_config(
        job_dir=job_dir,
        raw_dir=raw_dir,
        sample_dir=sample_dir,
        drive=_make_drive(),
        max_concurrent=2,
        poll_interval=0.0,
    )

    recovered_download = store.load("download-job")
    recovered_cleanup = store.load("cleanup-job")

    assert recovered_download is not None
    assert recovered_download.state == JobState.DOWNLOAD
    assert recovered_download.task_id == "task-123"
    assert recovered_download.drive_file_id == "drive-download"

    assert recovered_cleanup is not None
    assert recovered_cleanup.state == JobState.CLEANUP
    assert recovered_cleanup.drive_file_id == "drive-cleanup"
    assert recovered_cleanup.local_raw_path == str(raw_dir / "cleanup-job.tif")
    assert recovered_cleanup.local_sample_path == str(sample_dir / "cleanup-job.parquet")
    assert runner._active_ids == {"download-job", "cleanup-job"}
    assert list(runner._hold_queue) == []
    assert runner._context.throttle.current == 2

    runner._context.executor.shutdown(wait=False)


def test_job_runner_restart_from_download_uses_existing_raw_file_and_enters_postprocess(
    tmp_path,
):
    job_dir = tmp_path / "jobs"
    raw_dir = tmp_path / "raw"
    sample_dir = tmp_path / "sample"
    raw_dir.mkdir()
    sample_dir.mkdir()

    raw_path = raw_dir / "existing-export.tif"
    raw_path.write_bytes(b"raw-data")

    store = JobStore(job_dir)
    store.save(
        JobRecord(
            spec=_make_spec("download-job", export_name="existing-export"),
            state=JobState.DOWNLOAD,
            drive_file_id="drive-file",
        )
    )

    runner = JobRunner.from_config(
        job_dir=job_dir,
        raw_dir=raw_dir,
        sample_dir=sample_dir,
        drive=_make_drive(),
        max_concurrent=2,
        poll_interval=0.0,
    )

    changed = runner.step_once()
    recovered = store.load("download-job")

    assert changed == 1
    assert recovered is not None
    assert recovered.state == JobState.POSTPROCESS
    assert recovered.local_raw_path == str(raw_path)
    assert runner._context.throttle.current == 1
    assert runner._active_ids == {"download-job"}
    assert "download-job" not in runner._context.futures

    runner._context.executor.shutdown(wait=False)


def test_postprocess_failure_releases_throttle_when_raw_file_is_missing(tmp_path):
    throttle = ConcurrencyThrottle(max_concurrent=2, initial_count=1)
    context = _make_context(tmp_path, throttle=throttle)
    try:
        missing_raw = context.raw_dir / "missing.tif"
        record = JobRecord(
            spec=_make_spec("postprocess-missing-raw"),
            state=JobState.POSTPROCESS,
            local_raw_path=str(missing_raw),
            max_attempts=3,
        )

        updated, next_handler = PostprocessState().handle(record, context)

        assert updated.state == JobState.HOLD
        assert updated.attempt == 1
        assert updated.last_error == f"Raw file not found: {missing_raw}"
        assert next_handler is None
        assert throttle.current == 0
    finally:
        context.executor.shutdown(wait=False)


def test_job_runner_restart_from_cleanup_progress_continues_until_completed(tmp_path):
    job_dir = tmp_path / "jobs"
    raw_dir = tmp_path / "raw"
    sample_dir = tmp_path / "sample"
    raw_dir.mkdir()
    sample_dir.mkdir()

    sample_path = sample_dir / "cleanup-job.parquet"
    sample_path.write_text("done", encoding="utf-8")

    store = JobStore(job_dir)
    store.save(
        JobRecord(
            spec=_make_spec("cleanup-job"),
            state=JobState.CLEANUP,
            local_sample_path=str(sample_path),
            cleanup_progress=CleanupProgress(
                drive_deleted=True,
                raw_deleted=True,
                sample_deleted=False,
                throttle_released=False,
            ),
        )
    )

    runner = JobRunner.from_config(
        job_dir=job_dir,
        raw_dir=raw_dir,
        sample_dir=sample_dir,
        drive=_make_drive(),
        max_concurrent=2,
        poll_interval=0.0,
    )

    try:
        recovered = store.load("cleanup-job")
        assert recovered is not None
        assert recovered.state == JobState.CLEANUP
        assert recovered.cleanup_progress.drive_deleted is True
        assert recovered.cleanup_progress.raw_deleted is True
        assert recovered.cleanup_progress.sample_deleted is False
        assert recovered.cleanup_progress.throttle_released is False
        assert runner._context.throttle.current == 1

        first_changed = runner.step_once()
        after_sample = store.load("cleanup-job")

        assert first_changed == 1
        assert after_sample is not None
        assert after_sample.state == JobState.CLEANUP
        assert after_sample.cleanup_progress.sample_deleted is True
        assert after_sample.cleanup_progress.throttle_released is False
        assert not sample_path.exists()
        assert runner._context.throttle.current == 1

        second_changed = runner.step_once()
        after_release = store.load("cleanup-job")

        assert second_changed == 1
        assert after_release is not None
        assert after_release.state == JobState.CLEANUP
        assert after_release.cleanup_progress.throttle_released is True
        assert runner._context.throttle.current == 0

        third_changed = runner.step_once()
        completed = store.load("cleanup-job")

        assert third_changed == 1
        assert completed is not None
        assert completed.state == JobState.COMPLETED
        assert completed.cleanup_progress.throttle_released is True
        assert runner._context.throttle.current == 0
        assert "cleanup-job" not in runner._active_ids
    finally:
        runner._context.executor.shutdown(wait=False)


def test_cleanup_progress_does_not_double_release_throttle(tmp_path):
    throttle = ConcurrencyThrottle(max_concurrent=2, initial_count=0)
    context = _make_context(tmp_path, throttle=throttle)
    try:
        record = JobRecord(
            spec=_make_spec("cleanup-idempotent"),
            state=JobState.CLEANUP,
            cleanup_progress=CleanupProgress(
                drive_deleted=True,
                raw_deleted=True,
                sample_deleted=True,
                throttle_released=True,
            ),
        )

        from gee_exporter.state_machine.cleanup import CleanupState

        updated, next_handler = CleanupState().handle(record, context)

        assert updated.state == JobState.COMPLETED
        assert next_handler is None
        assert throttle.current == 0
    finally:
        context.executor.shutdown(wait=False)


def test_runner_restart_can_progress_from_export_to_completed(tmp_path, monkeypatch: pytest.MonkeyPatch):
    job_dir = tmp_path / "jobs"
    raw_dir = tmp_path / "raw"
    sample_dir = tmp_path / "sample"
    raw_dir.mkdir()
    sample_dir.mkdir()

    calls = {"sample_step": 0}

    class SampleStep:
        name = "sample_step"

        def run(self, artifact: Artifact, job_context):
            calls["sample_step"] += 1
            out = sample_dir / f"{Path(job_context['export_name']).name}_sample.parquet"
            out.write_text("sampled", encoding="utf-8")
            return Artifact(path=out, format="parquet", metadata={"sampled": True})

    StepRegistry.register("test_runner_e2e_sample", SampleStep)

    statuses = iter([{"state": "COMPLETED"}])
    monkeypatch.setattr(
        "gee_exporter.state_machine.export_state.check_task_status",
        lambda task_id: next(statuses),
    )

    store = JobStore(job_dir)
    store.save(
        JobRecord(
            spec=_make_spec(
                "e2e-job",
                export_name="e2e-export",
                steps=[StepConfig("test_runner_e2e_sample", {})],
            ),
            state=JobState.EXPORT,
            task_id="task-123",
            drive_file_id="drive-123",
        )
    )

    drive = _FakeDriveWithDownload()
    runner1 = JobRunner.from_config(
        job_dir=job_dir,
        raw_dir=raw_dir,
        sample_dir=sample_dir,
        drive=drive,
        max_concurrent=1,
        poll_interval=0.0,
    )

    try:
        first_changed = runner1.step_once()
        assert first_changed == 1
        assert "e2e-job" in runner1._active_ids
        assert "e2e-job" in runner1._context.futures

        runner1._context.futures["e2e-job"].result(timeout=5)
    finally:
        runner1._context.executor.shutdown(wait=False)

    runner2 = JobRunner.from_config(
        job_dir=job_dir,
        raw_dir=raw_dir,
        sample_dir=sample_dir,
        drive=drive,
        max_concurrent=1,
        poll_interval=0.0,
    )

    try:
        changed = []
        for _ in range(8):
            changed.append(runner2.step_once())
            current = store.load("e2e-job")
            if current is not None and current.state == JobState.COMPLETED:
                break
            future = runner2._context.futures.get("e2e-job")
            if future is not None:
                future.result(timeout=5)

        completed = store.load("e2e-job")

        assert completed is not None
        assert completed.state == JobState.COMPLETED
        assert completed.cleanup_progress.throttle_released is True
        assert completed.download_progress.completed is True
        assert completed.postprocess_progress.step_index == 0
        assert completed.local_sample_path == str(sample_dir / "e2e-export_sample.parquet")
        assert calls["sample_step"] == 1
        assert drive.download_calls == [("drive-123", str(raw_dir / "e2e-export.tif.tmp"))]
        assert drive.delete_calls == ["drive-123"]
        assert not (raw_dir / "e2e-export.tif").exists()
        assert not (sample_dir / "e2e-export_sample.parquet").exists()
    finally:
        runner2._context.executor.shutdown(wait=False)


def test_postprocess_failure_releases_throttle_when_future_errors(tmp_path):
    throttle = ConcurrencyThrottle(max_concurrent=2, initial_count=1)
    context = _make_context(tmp_path, throttle=throttle)
    try:
        raw_path = context.raw_dir / "ready.tif"
        raw_path.write_bytes(b"raw-data")
        record = JobRecord(
            spec=_make_spec(
                "postprocess-future-error",
                steps=[StepConfig("dummy_step", {})],
            ),
            state=JobState.POSTPROCESS,
            local_raw_path=str(raw_path),
            max_attempts=3,
        )
        future = Future()
        future.set_exception(RuntimeError("boom"))
        context.futures[record.spec.job_id] = future

        updated, next_handler = PostprocessState().handle(record, context)

        assert updated.state == JobState.HOLD
        assert updated.attempt == 1
        assert updated.last_error == "Postprocess error: boom"
        assert next_handler is None
        assert record.spec.job_id not in context.futures
        assert throttle.current == 0
    finally:
        context.executor.shutdown(wait=False)
