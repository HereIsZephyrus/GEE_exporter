"""Tests for logger env var configuration."""

from __future__ import annotations

import logging

from gee_exporter.utils import logger as logger_mod


def test_logger_uses_gee_exporter_log_level(monkeypatch):
    monkeypatch.delenv("GEE_EXPORTER_LOG_LEVEL", raising=False)
    monkeypatch.setenv("HYDROFETCH_LOG_LEVEL", "DEBUG")

    assert logger_mod._resolve_log_level(verbose=False) == logging.INFO

    monkeypatch.setenv("GEE_EXPORTER_LOG_LEVEL", "DEBUG")
    assert logger_mod._resolve_log_level(verbose=False) == logging.DEBUG


def test_logger_uses_gee_exporter_log_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("GEE_EXPORTER_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("HYDROFETCH_LOG_DIR", str(tmp_path / "ignored"))

    assert logger_mod._file_log_dir() == tmp_path.resolve()
