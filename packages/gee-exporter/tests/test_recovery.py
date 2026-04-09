"""Recovery and restart behavior tests for the state machine."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from gee_exporter.core.postprocess import StepRegistry
from gee_exporter.jobs.models import (
    ArtifactSnapshot,
    CleanupProgress,
    DownloadProgress,
    GeeExportParams,
    JobRecord,
    JobSpec,
    JobState,
    PostprocessProgress,
    PostprocessConfig,
    StepConfig,
)
from gee_exporter.jobs.store import JobStore
from gee_exporter.monitor.runner import JobRunner
from gee_exporter.monitor.throttle import ConcurrencyThrottle
from gee_exporter.state_machine.base import StateContext
from gee_exporter.state_machine.cleanup import CleanupState
from gee_exporter.state_machine.download import DownloadState
from gee_exporter.state_machine.postprocess_state import PostprocessState


def _make_spec(job_id: str, *, steps: list[StepConfig] | None = None) -> JobSpec:
    return JobSpec(
        job_id=job_id,
        export_name=f"era5_daily_{job_id}",
        gee=GeeExportParams(
            builder_id="era5_daily",
            builder_config={},
            time_start="2020-01-01",
            time_end="2020-01-02",
            drive_folder="exports",
        ),
        postprocess=PostprocessConfig(steps=steps or []),
    )


class _FakeDrive:
    def find_files_by_name_prefix(self, prefix: str, folder_name: str | None = None):
        return []

    def download_file(self, file_id: str, dest: Path) -> None:
        dest.write_bytes(b"fake")

    def delete_file(self, file_id: str) -> None:
        return None


class _FakeDriveWithPayload(_FakeDrive):
    def __init__(self, payload: bytes = b"downloaded") -> None:
        self.payload = payload
        self.download_calls: list[tuple[str, str]] = []

    def download_file(self, file_id: str, dest: Path) -> None:
        self.download_calls.append((file_id, str(dest)))
        dest.write_bytes(self.payload)


class _CountingThrottle(ConcurrencyThrottle):
    def __init__(self, max_concurrent: int, initial_count: int = 0) -> None:
        super().__init__(max_concurrent=max_concurrent, initial_count=initial_count)
        self.release_calls = 0

    def release(self) -> None:
        self.release_calls += 1
        super().release()


def test_runner_recovery_preserves_active_states(tmp_path):
    job_dir = tmp_path / "jobs"
    raw_dir = tmp_path / "raw"
    sample_dir = tmp_path / "sample"
    store = JobStore(job_dir)

    hold = JobRecord(spec=_make_spec("hold"))
    download = JobRecord(
        spec=_make_spec("download"),
        state=JobState.DOWNLOAD,
        drive_file_id="drive-123",
    )
    cleanup = JobRecord(
        spec=_make_spec("cleanup"),
        state=JobState.CLEANUP,
        local_raw_path=str(raw_dir / "era5_daily_cleanup.tif"),
    )
    completed = JobRecord(spec=_make_spec("completed"), state=JobState.COMPLETED)

    for record in (hold, download, cleanup, completed):
        store.save(record)

    runner = JobRunner.from_config(
        job_dir=job_dir,
        raw_dir=raw_dir,
        sample_dir=sample_dir,
        drive=_FakeDrive(),
        max_concurrent=4,
        poll_interval=0.01,
    )

    assert list(runner._hold_queue) == ["hold"]  # pylint: disable=protected-access
    assert runner._active_ids == {"download", "cleanup"}  # pylint: disable=protected-access
    assert runner._context.throttle.current == 2  # pylint: disable=protected-access
    assert store.load("download").state == JobState.DOWNLOAD
    assert store.load("cleanup").state == JobState.CLEANUP


def test_download_state_skips_to_postprocess_when_raw_file_exists(tmp_path):
    raw_dir = tmp_path / "raw"
    sample_dir = tmp_path / "sample"
    raw_dir.mkdir()
    sample_dir.mkdir()
    existing = raw_dir / "era5_daily_download.tif"
    existing.write_bytes(b"done")

    record = JobRecord(
        spec=_make_spec("download"),
        state=JobState.DOWNLOAD,
        drive_file_id="drive-123",
    )
    context = StateContext(
        drive=_FakeDrive(),
        throttle=ConcurrencyThrottle(max_concurrent=1, initial_count=1),
        raw_dir=raw_dir,
        sample_dir=sample_dir,
    )

    updated, next_handler = DownloadState().handle(record, context)

    assert updated.state == JobState.POSTPROCESS
    assert updated.local_raw_path == str(existing)
    assert next_handler is None


def test_download_state_persists_target_and_tmp_paths_on_submit(tmp_path):
    raw_dir = tmp_path / "raw"
    sample_dir = tmp_path / "sample"
    raw_dir.mkdir()
    sample_dir.mkdir()

    record = JobRecord(
        spec=_make_spec("download-progress"),
        state=JobState.DOWNLOAD,
        drive_file_id="drive-123",
    )
    context = StateContext(
        drive=_FakeDrive(),
        throttle=ConcurrencyThrottle(max_concurrent=1, initial_count=1),
        raw_dir=raw_dir,
        sample_dir=sample_dir,
        executor=ThreadPoolExecutor(max_workers=1),
        futures={},
    )

    try:
        updated, next_handler = DownloadState().handle(record, context)
    finally:
        context.executor.shutdown(wait=False)

    assert updated.state == JobState.DOWNLOAD
    assert updated.download_progress.target_path == str(raw_dir / "era5_daily_download-progress.tif")
    assert updated.download_progress.tmp_path == str(raw_dir / "era5_daily_download-progress.tif.tmp")
    assert updated.download_progress.completed is False
    assert next_handler is None


def test_runner_restart_from_download_progress_with_tmp_file_completes_download(tmp_path):
    job_dir = tmp_path / "jobs"
    raw_dir = tmp_path / "raw"
    sample_dir = tmp_path / "sample"
    raw_dir.mkdir()
    sample_dir.mkdir()

    target = raw_dir / "custom-export.tif"
    tmp_target = raw_dir / "custom-export.tif.tmp"
    tmp_target.write_bytes(b"partial")

    store = JobStore(job_dir)
    store.save(
        JobRecord(
            spec=_make_spec("download-tmp", steps=[]),
            state=JobState.DOWNLOAD,
            drive_file_id="drive-123",
            download_progress=DownloadProgress(
                target_path=str(target),
                tmp_path=str(tmp_target),
                completed=False,
            ),
        )
    )

    drive = _FakeDriveWithPayload(b"final-payload")
    runner = JobRunner.from_config(
        job_dir=job_dir,
        raw_dir=raw_dir,
        sample_dir=sample_dir,
        drive=drive,
        max_concurrent=2,
        poll_interval=0.0,
    )

    try:
        first_changed = runner.step_once()
        assert first_changed == 1
        assert "download-tmp" in runner._context.futures  # pylint: disable=protected-access

        runner._context.futures["download-tmp"].result(timeout=5)  # pylint: disable=protected-access

        second_changed = runner.step_once()
        recovered = store.load("download-tmp")

        assert second_changed == 1
        assert recovered is not None
        assert recovered.state == JobState.POSTPROCESS
        assert recovered.local_raw_path == str(target)
        assert recovered.download_progress.completed is True
        assert target.read_bytes() == b"final-payload"
        assert not tmp_target.exists()
        assert drive.download_calls == [("drive-123", str(tmp_target))]
    finally:
        runner._context.executor.shutdown(wait=False)  # pylint: disable=protected-access


def test_postprocess_missing_raw_path_releases_throttle(tmp_path):
    context = StateContext(
        drive=_FakeDrive(),
        throttle=ConcurrencyThrottle(max_concurrent=1, initial_count=1),
        raw_dir=tmp_path / "raw",
        sample_dir=tmp_path / "sample",
    )
    record = JobRecord(
        spec=_make_spec("postprocess"),
        state=JobState.POSTPROCESS,
    )

    updated, _ = PostprocessState().handle(record, context)

    assert updated.state == JobState.HOLD
    assert context.throttle.current == 0


def test_postprocess_future_failure_releases_throttle(tmp_path):
    raw_dir = tmp_path / "raw"
    sample_dir = tmp_path / "sample"
    raw_dir.mkdir()
    sample_dir.mkdir()
    raw_path = raw_dir / "era5_daily_postprocess.tif"
    raw_path.write_bytes(b"fake")

    class FailingStep:
        name = "failing"

        def run(self, artifact, job_context):
            raise RuntimeError("step should not run in this test")

    StepRegistry.register("test_recovery_failing", FailingStep)

    failing_future = Future()
    failing_future.set_exception(RuntimeError("boom"))

    context = StateContext(
        drive=_FakeDrive(),
        throttle=ConcurrencyThrottle(max_concurrent=1, initial_count=1),
        raw_dir=raw_dir,
        sample_dir=sample_dir,
        executor=ThreadPoolExecutor(max_workers=1),
        futures={"postprocess": failing_future},
    )
    record = JobRecord(
        spec=_make_spec("postprocess", steps=[StepConfig("test_recovery_failing", {})]),
        state=JobState.POSTPROCESS,
        local_raw_path=str(raw_path),
    )

    try:
        updated, _ = PostprocessState().handle(record, context)
    finally:
        context.executor.shutdown(wait=False)

    assert updated.state == JobState.HOLD
    assert context.throttle.current == 0


def test_postprocess_can_resume_from_completed_step(tmp_path):
    raw_dir = tmp_path / "raw"
    sample_dir = tmp_path / "sample"
    raw_dir.mkdir()
    sample_dir.mkdir()
    raw_path = raw_dir / "era5_daily_resume.tif"
    raw_path.write_bytes(b"fake")
    artifact_path = sample_dir / "step1.parquet"

    calls: list[str] = []

    class StepOne:
        name = "step_one"

        def run(self, artifact, job_context):
            calls.append("step_one")
            artifact_path.write_text("ok", encoding="utf-8")
            return type(artifact)(path=artifact_path, format="parquet", metadata={"step": 1})

    class StepTwo:
        name = "step_two"

        def run(self, artifact, job_context):
            calls.append("step_two")
            return artifact

    StepRegistry.register("test_recovery_step_one", StepOne)
    StepRegistry.register("test_recovery_step_two", StepTwo)

    context = StateContext(
        drive=_FakeDrive(),
        throttle=ConcurrencyThrottle(max_concurrent=1, initial_count=1),
        raw_dir=raw_dir,
        sample_dir=sample_dir,
        executor=ThreadPoolExecutor(max_workers=1),
        futures={},
    )
    record = JobRecord(
        spec=_make_spec(
            "resume",
            steps=[
                StepConfig("test_recovery_step_one", {}),
                StepConfig("test_recovery_step_two", {}),
            ],
        ),
        state=JobState.POSTPROCESS,
        local_raw_path=str(raw_path),
    )

    try:
        first, _ = PostprocessState().handle(record, context)
        assert first.state == JobState.POSTPROCESS
        assert first.postprocess_progress.step_index == -1

        submitted = context.futures["resume"]
        submitted.result(timeout=5)

        second, _ = PostprocessState().handle(first, context)
        assert second.state == JobState.POSTPROCESS
        assert second.postprocess_progress.step_index == 0
        assert second.postprocess_progress.current_artifact.path == str(artifact_path)

        third, _ = PostprocessState().handle(second, context)
        assert third.state == JobState.POSTPROCESS

        submitted = context.futures["resume"]
        submitted.result(timeout=5)

        fourth, _ = PostprocessState().handle(third, context)
        assert fourth.state == JobState.CLEANUP
    finally:
        context.executor.shutdown(wait=False)

    assert calls == ["step_one", "step_two"]


def test_cleanup_does_not_release_throttle_twice_after_restart(tmp_path):
    raw_dir = tmp_path / "raw"
    sample_dir = tmp_path / "sample"
    raw_dir.mkdir()
    sample_dir.mkdir()

    throttle = _CountingThrottle(max_concurrent=1, initial_count=0)
    context = StateContext(
        drive=_FakeDrive(),
        throttle=throttle,
        raw_dir=raw_dir,
        sample_dir=sample_dir,
    )
    record = JobRecord(
        spec=_make_spec("cleanup-done"),
        state=JobState.CLEANUP,
        cleanup_progress=CleanupProgress(
            drive_deleted=True,
            raw_deleted=True,
            sample_deleted=True,
            throttle_released=True,
        ),
    )

    updated, next_handler = CleanupState().handle(record, context)

    assert updated.state == JobState.COMPLETED
    assert updated.cleanup_progress.throttle_released is True
    assert next_handler is None
    assert throttle.release_calls == 0
    assert throttle.current == 0


def test_postprocess_resume_does_not_rerun_completed_file_sink(tmp_path):
    raw_dir = tmp_path / "raw"
    sample_dir = tmp_path / "sample"
    raw_dir.mkdir()
    sample_dir.mkdir()

    sink_artifact = sample_dir / "already-copied.parquet"
    sink_artifact.write_text("ready", encoding="utf-8")

    calls = {"file_sink": 0, "db_sink": 0}

    class FakeFileSink:
        name = "file_sink"

        def run(self, artifact, job_context):
            calls["file_sink"] += 1
            return artifact

    class FakeDbSink:
        name = "db_sink"

        def run(self, artifact, job_context):
            calls["db_sink"] += 1
            return artifact

    StepRegistry.register("file_sink", FakeFileSink)
    StepRegistry.register("db_sink", FakeDbSink)

    context = StateContext(
        drive=_FakeDrive(),
        throttle=ConcurrencyThrottle(max_concurrent=1, initial_count=1),
        raw_dir=raw_dir,
        sample_dir=sample_dir,
        executor=ThreadPoolExecutor(max_workers=1),
        futures={},
    )
    record = JobRecord(
        spec=_make_spec(
            "resume-file-sink",
            steps=[
                StepConfig("file_sink", {}),
                StepConfig("db_sink", {}),
            ],
        ),
        state=JobState.POSTPROCESS,
        local_raw_path=str(raw_dir / "unused.tif"),
        postprocess_progress=PostprocessProgress(
            step_index=0,
            current_artifact=ArtifactSnapshot(
                path=str(sink_artifact),
                format="parquet",
                metadata={"copied": True},
            ),
        ),
    )

    try:
        first, _ = PostprocessState().handle(record, context)
        assert first.state == JobState.POSTPROCESS
        context.futures["resume-file-sink"].result(timeout=5)

        second, _ = PostprocessState().handle(first, context)
        assert second.state == JobState.CLEANUP
    finally:
        context.executor.shutdown(wait=False)

    assert calls == {"file_sink": 0, "db_sink": 1}


def test_postprocess_restart_after_completed_db_sink_skips_sink_side_effects(tmp_path):
    raw_dir = tmp_path / "raw"
    sample_dir = tmp_path / "sample"
    raw_dir.mkdir()
    sample_dir.mkdir()

    final_artifact = sample_dir / "already-sunk.parquet"
    final_artifact.write_text("done", encoding="utf-8")

    calls = {"file_sink": 0, "db_sink": 0}

    class FakeFileSink:
        name = "file_sink"

        def run(self, artifact, job_context):
            calls["file_sink"] += 1
            return artifact

    class FakeDbSink:
        name = "db_sink"

        def run(self, artifact, job_context):
            calls["db_sink"] += 1
            return artifact

    StepRegistry.register("file_sink", FakeFileSink)
    StepRegistry.register("db_sink", FakeDbSink)

    context = StateContext(
        drive=_FakeDrive(),
        throttle=ConcurrencyThrottle(max_concurrent=1, initial_count=1),
        raw_dir=raw_dir,
        sample_dir=sample_dir,
        executor=ThreadPoolExecutor(max_workers=1),
        futures={},
    )
    record = JobRecord(
        spec=_make_spec(
            "resume-db-sink",
            steps=[
                StepConfig("file_sink", {}),
                StepConfig("db_sink", {}),
            ],
        ),
        state=JobState.POSTPROCESS,
        local_raw_path=str(raw_dir / "unused.tif"),
        postprocess_progress=PostprocessProgress(
            step_index=1,
            current_artifact=ArtifactSnapshot(
                path=str(final_artifact),
                format="parquet",
                metadata={"upserted": True},
            ),
        ),
    )

    try:
        updated, _ = PostprocessState().handle(record, context)
    finally:
        context.executor.shutdown(wait=False)

    assert updated.state == JobState.CLEANUP
    assert updated.local_sample_path == str(final_artifact)
    assert calls == {"file_sink": 0, "db_sink": 0}
