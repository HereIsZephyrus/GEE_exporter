"""Tests for job models and serialisation round-trip."""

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
    record_from_dict,
    record_from_json,
    record_to_dict,
    record_to_json,
)


def _make_spec(job_id: str = "test-001") -> JobSpec:
    return JobSpec(
        job_id=job_id,
        export_name=f"era5_daily_{job_id}",
        gee=GeeExportParams(
            builder_id="era5_daily",
            builder_config={},
            time_start="2020-01-01",
            time_end="2020-01-02",
        ),
        postprocess=PostprocessConfig(
            steps=[
                StepConfig("zonal_sample", {"id_column": "hylak_id"}),
                StepConfig("file_sink", {"output_dir": "/tmp/out", "format": "parquet"}),
            ]
        ),
    )


def test_default_state_is_hold():
    rec = JobRecord(spec=_make_spec())
    assert rec.state == JobState.HOLD


def test_advance_changes_state():
    rec = JobRecord(spec=_make_spec())
    updated = rec.advance(JobState.EXPORT, task_id="abc123")
    assert updated.state == JobState.EXPORT
    assert updated.task_id == "abc123"
    assert rec.state == JobState.HOLD  # original immutable


def test_advance_can_clear_optional_fields():
    rec = JobRecord(
        spec=_make_spec(),
        task_id="task-123",
        drive_file_id="drive-123",
        local_raw_path="/tmp/raw.tif",
        local_sample_path="/tmp/out.parquet",
    )
    updated = rec.advance(
        JobState.HOLD,
        task_id=None,
        drive_file_id=None,
        local_raw_path=None,
        local_sample_path=None,
    )

    assert updated.task_id is None
    assert updated.drive_file_id is None
    assert updated.local_raw_path is None
    assert updated.local_sample_path is None


def test_fail_retries():
    rec = JobRecord(spec=_make_spec(), max_attempts=3)
    failed = rec.fail("some error")
    assert failed.state == JobState.HOLD
    assert failed.attempt == 1
    assert failed.last_error == "some error"


def test_fail_exhausts_retries():
    rec = JobRecord(spec=_make_spec(), max_attempts=2, attempt=1)
    failed = rec.fail("terminal error")
    assert failed.state == JobState.FAILED
    assert failed.attempt == 2


def test_round_trip_json():
    rec = JobRecord(spec=_make_spec())
    json_str = record_to_json(rec)
    restored = record_from_json(json_str)
    assert restored.spec.job_id == rec.spec.job_id
    assert restored.spec.gee.builder_id == "era5_daily"
    assert restored.spec.postprocess.steps[0].step_id == "zonal_sample"
    assert restored.state == JobState.HOLD


def test_round_trip_dict():
    rec = JobRecord(spec=_make_spec())
    d = record_to_dict(rec)
    restored = record_from_dict(d)
    assert restored.spec.postprocess.steps[1].params["format"] == "parquet"


def test_round_trip_progress_fields():
    rec = JobRecord(
        spec=_make_spec(),
        postprocess_progress=PostprocessProgress(
            step_index=1,
            current_artifact=ArtifactSnapshot(
                path="/tmp/sample.parquet",
                format="parquet",
                metadata={"step": 1},
            ),
        ),
        cleanup_progress=CleanupProgress(
            drive_deleted=True,
            raw_deleted=False,
            sample_deleted=True,
            throttle_released=False,
        ),
        download_progress=DownloadProgress(
            target_path="/tmp/raw.tif",
            tmp_path="/tmp/raw.tif.tmp",
            completed=True,
        ),
    )

    restored = record_from_dict(record_to_dict(rec))

    assert restored.download_progress.target_path == "/tmp/raw.tif"
    assert restored.download_progress.tmp_path == "/tmp/raw.tif.tmp"
    assert restored.download_progress.completed is True
    assert restored.postprocess_progress.step_index == 1
    assert restored.postprocess_progress.current_artifact is not None
    assert restored.postprocess_progress.current_artifact.path == "/tmp/sample.parquet"
    assert restored.cleanup_progress.drive_deleted is True
    assert restored.cleanup_progress.sample_deleted is True


def test_job_state_terminal():
    assert JobState.COMPLETED.is_terminal
    assert JobState.FAILED.is_terminal
    assert not JobState.HOLD.is_terminal
    assert not JobState.POSTPROCESS.is_terminal


def test_postprocess_replaces_sample_write():
    """The new model has no SAMPLE/WRITE states."""
    state_values = {s.value for s in JobState}
    assert "postprocess" in state_values
    assert "sample" not in state_values
    assert "write" not in state_values
