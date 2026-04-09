"""Tests for dashboard process-manager launch behavior."""

from __future__ import annotations

from pathlib import Path

from gee_exporter_dashboard_api.services.process_manager import ProcessManager


def test_process_manager_starts_generic_run_command(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".env").write_text("", encoding="utf-8")

    pipeline = tmp_path / "pipeline.yaml"
    pipeline.write_text("version: '1'\n", encoding="utf-8")

    project_dir = tmp_path / "project"
    job_dir = project_dir / "jobs"
    raw_dir = project_dir / "raw"
    sample_dir = project_dir / "sample"
    log_dir = project_dir / "logs"
    for path in (job_dir, raw_dir, sample_dir, log_dir):
        path.mkdir(parents=True, exist_ok=True)

    captured: dict[str, object] = {}

    class FakeProc:
        pid = 4321

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return FakeProc()

    monkeypatch.setattr(
        "gee_exporter_dashboard_api.services.process_manager._repo_root",
        lambda: repo,
    )
    monkeypatch.setattr(
        "gee_exporter_dashboard_api.services.process_manager.subprocess.Popen",
        fake_popen,
    )
    monkeypatch.setattr(
        "gee_exporter_dashboard_api.services.process_manager.os.getpgid",
        lambda pid: 9876,
    )
    monkeypatch.setattr(
        ProcessManager,
        "status",
        lambda self, project_id: "stopped",
    )

    manager = ProcessManager()
    manager.start(
        project_id="demo",
        gee_project="my-gee-project",
        credentials_file="/tmp/creds.json",
        pipeline_path=str(pipeline),
        start_date="2020-01-01",
        end_date="2020-01-10",
        job_dir=job_dir,
        raw_dir=raw_dir,
        sample_dir=sample_dir,
        log_dir=log_dir,
        max_concurrent=3,
    )

    cmd = captured["cmd"]
    kwargs = captured["kwargs"]

    assert cmd == [
        "uv",
        "run",
        "--package",
        "gee-exporter",
        "--env-file",
        str(repo / ".env"),
        "gee-exporter",
        "run",
        str(pipeline.resolve()),
        "--start",
        "2020-01-01",
        "--end",
        "2020-01-10",
    ]
    assert kwargs["cwd"] == str(repo)
    assert kwargs["env"]["GEE_EXPORTER_GEE_PROJECT"] == "my-gee-project"
    assert kwargs["env"]["GEE_EXPORTER_CREDENTIALS_FILE"] == "/tmp/creds.json"
    assert kwargs["env"]["GEE_EXPORTER_MAX_CONCURRENT"] == "3"
