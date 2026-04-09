"""Repo-level pytest path bootstrap for workspace packages."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

for rel in (
    "packages/gee-exporter/src",
    "packages/gee-exporter-dashboard-api/src",
):
    path = str((ROOT / rel).resolve())
    if path not in sys.path:
        sys.path.insert(0, path)
