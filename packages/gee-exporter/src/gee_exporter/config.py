"""Environment configuration loading for gee_exporter.

All runtime settings are read from environment variables (optionally via a
.env file).  Every variable is prefixed with ``GEE_EXPORTER_`` to avoid
collisions.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

_dotenv_loaded: bool = False


def load_env(env_file: str | Path | None = None) -> None:
    """Load .env file once.  Pass ``env_file`` to override the default location."""
    global _dotenv_loaded  # pylint: disable=global-statement
    if not _dotenv_loaded:
        if env_file is not None:
            load_dotenv(Path(env_file).expanduser().resolve())
        else:
            load_dotenv()
        _dotenv_loaded = True


def _require(key: str) -> str:
    """Return the value of an environment variable or raise ``ValueError``."""
    value = os.environ.get(key, "").strip()
    if not value:
        raise ValueError(
            f"Required environment variable {key!r} is not set. "
            "Add it to your .env file or export it before running gee-exporter."
        )
    return value


def get_gee_project() -> str:
    """GEE cloud project ID (``GEE_EXPORTER_GEE_PROJECT``)."""
    load_env()
    return _require("GEE_EXPORTER_GEE_PROJECT")


def get_credentials_file() -> Path:
    """Path to the Google API OAuth2 client-secrets JSON (``GEE_EXPORTER_CREDENTIALS_FILE``)."""
    load_env()
    raw = _require("GEE_EXPORTER_CREDENTIALS_FILE")
    path = Path(raw).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(
            f"GEE_EXPORTER_CREDENTIALS_FILE does not exist: {path}\n"
            "Download OAuth client credentials from Google Cloud Console."
        )
    return path


def get_token_file() -> Path:
    """Path for the saved OAuth2 token JSON (``GEE_EXPORTER_TOKEN_FILE``).

    The file is created automatically after the first browser-based consent flow.
    """
    load_env()
    raw = os.environ.get("GEE_EXPORTER_TOKEN_FILE", "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return Path.home() / ".gee_exporter" / "token.json"


def get_drive_folder_name() -> str | None:
    """Google Drive folder name for GEE exports (``GEE_EXPORTER_DRIVE_FOLDER``).

    Returns ``None`` when unset (GEE uses the default root).
    """
    load_env()
    raw = os.environ.get("GEE_EXPORTER_DRIVE_FOLDER", "").strip()
    return raw or None


def get_job_dir() -> Path:
    """Directory that stores serialised job records (``GEE_EXPORTER_JOB_DIR``)."""
    load_env()
    raw = os.environ.get("GEE_EXPORTER_JOB_DIR", "").strip()
    path = Path(raw).expanduser().resolve() if raw else Path.cwd() / "gee_exporter_jobs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_raw_dir() -> Path:
    """Directory for downloaded raw GeoTIFF files (``GEE_EXPORTER_RAW_DIR``)."""
    load_env()
    raw = os.environ.get("GEE_EXPORTER_RAW_DIR", "").strip()
    path = Path(raw).expanduser().resolve() if raw else Path.cwd() / "gee_exporter_raw"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_sample_dir() -> Path:
    """Directory for sampled outputs (``GEE_EXPORTER_SAMPLE_DIR``)."""
    load_env()
    raw = os.environ.get("GEE_EXPORTER_SAMPLE_DIR", "").strip()
    path = Path(raw).expanduser().resolve() if raw else Path.cwd() / "gee_exporter_sample"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_max_concurrent() -> int:
    """Maximum concurrent GEE export tasks (``GEE_EXPORTER_MAX_CONCURRENT``, default 5)."""
    load_env()
    raw = os.environ.get("GEE_EXPORTER_MAX_CONCURRENT", "5").strip()
    try:
        value = int(raw)
    except ValueError as err:
        raise ValueError(
            f"GEE_EXPORTER_MAX_CONCURRENT must be an integer, got {raw!r}"
        ) from err
    if value < 1:
        raise ValueError("GEE_EXPORTER_MAX_CONCURRENT must be >= 1")
    return value


def get_poll_interval() -> float:
    """Seconds between status-check polls (``GEE_EXPORTER_POLL_INTERVAL``, default 15)."""
    load_env()
    raw = os.environ.get("GEE_EXPORTER_POLL_INTERVAL", "15").strip()
    try:
        value = float(raw)
    except ValueError as err:
        raise ValueError(
            f"GEE_EXPORTER_POLL_INTERVAL must be a number, got {raw!r}"
        ) from err
    if value <= 0:
        raise ValueError("GEE_EXPORTER_POLL_INTERVAL must be positive")
    return value


def get_db_params() -> dict:
    """Return a dict of psycopg connection keyword arguments.

    Reads the following environment variables:

    * ``GEE_EXPORTER_DB_HOST``     – default ``"localhost"``
    * ``GEE_EXPORTER_DB_PORT``     – default ``5432``
    * ``GEE_EXPORTER_DB``          – **required**
    * ``GEE_EXPORTER_DB_USER``     – **required**
    * ``GEE_EXPORTER_DB_PASSWORD`` – **required**
    """
    load_env()

    dbname = _require("GEE_EXPORTER_DB")
    user = _require("GEE_EXPORTER_DB_USER")
    password = _require("GEE_EXPORTER_DB_PASSWORD")

    host = os.environ.get("GEE_EXPORTER_DB_HOST", "localhost").strip() or "localhost"

    port_raw = os.environ.get("GEE_EXPORTER_DB_PORT", "5432").strip()
    try:
        port = int(port_raw)
    except ValueError as err:
        raise ValueError(
            f"GEE_EXPORTER_DB_PORT must be an integer, got {port_raw!r}"
        ) from err

    return {
        "host": host,
        "port": port,
        "dbname": dbname,
        "user": user,
        "password": password,
    }


__all__ = [
    "load_env",
    "get_gee_project",
    "get_credentials_file",
    "get_token_file",
    "get_drive_folder_name",
    "get_job_dir",
    "get_raw_dir",
    "get_sample_dir",
    "get_max_concurrent",
    "get_poll_interval",
    "get_db_params",
]
