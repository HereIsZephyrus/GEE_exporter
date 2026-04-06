"""Tests for job models and serialisation round-trip."""

from gee_exporter.jobs.models import (
    GeeExportParams,
    JobRecord,
    JobSpec,
    JobState,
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
