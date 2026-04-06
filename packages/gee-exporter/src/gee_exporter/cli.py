"""GEE Exporter command-line interface.

Usage examples::

    # Generic pipeline run (recommended)
    gee-exporter run examples/era5_lakes.yaml \\
        --start 2020-01-01 --end 2020-02-01

    # ERA5 shortcut (equivalent to run with built-in era5_daily builder)
    gee-exporter era5 \\
        --start 2020-01-01 --end 2020-01-08 \\
        --tile-manifest tiles.json \\
        --sink zonal_sample file_sink \\
        --geometry-path lakes.geojson --id-column hylak_id \\
        --output-dir ./results \\
        --run

    gee-exporter status
    gee-exporter status --verbose
    gee-exporter retry --job-id era5_daily_20200103_europe
    gee-exporter auth
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import sys
from datetime import date, datetime, timezone
from pathlib import Path

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Top-level parser
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gee-exporter",
        description="Scalable GEE image export, Drive download, and pluggable post-processing.",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable DEBUG logging.")
    parser.add_argument(
        "--job-dir", metavar="DIR", help="Override GEE_EXPORTER_JOB_DIR."
    )
    parser.add_argument(
        "--env-file", metavar="FILE", help="Path to a .env file."
    )

    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = True

    _add_run_parser(sub)
    _add_era5_parser(sub)
    _add_status_parser(sub)
    _add_retry_parser(sub)
    _add_auth_parser(sub)

    return parser


# ---------------------------------------------------------------------------
# `run` sub-command  (pipeline YAML)
# ---------------------------------------------------------------------------


def _add_run_parser(sub: argparse._SubParsersAction) -> None:  # pylint: disable=protected-access
    p = sub.add_parser("run", help="Run a pipeline defined by a YAML file.")
    p.add_argument("pipeline", metavar="PIPELINE_YAML", help="Path to the pipeline YAML file.")
    p.add_argument("--start", metavar="YYYY-MM-DD", help="Override pipeline time.start.")
    p.add_argument("--end", metavar="YYYY-MM-DD", help="Override pipeline time.end.")
    p.add_argument("--dry-run", action="store_true", help="Print jobs without enqueuing.")
    p.add_argument(
        "--retry-failed",
        action="store_true",
        help="Reset all FAILED jobs to HOLD before running.",
    )


def _cmd_run(args: argparse.Namespace) -> None:
    from gee_exporter.config import (  # pylint: disable=import-outside-toplevel
        get_drive_folder_name,
        get_job_dir,
        get_max_concurrent,
        get_poll_interval,
        get_raw_dir,
        get_sample_dir,
    )
    from gee_exporter.export.namer import (  # pylint: disable=import-outside-toplevel
        image_day_prefix,
        image_day_tile_prefix,
        iter_daily_date_range,
    )
    from gee_exporter.jobs.models import (  # pylint: disable=import-outside-toplevel
        GeeExportParams,
        JobRecord,
        JobSpec,
        PostprocessConfig,
        StepConfig,
    )
    from gee_exporter.jobs.store import JobStore  # pylint: disable=import-outside-toplevel
    from gee_exporter.pipeline.loader import load_pipeline  # pylint: disable=import-outside-toplevel

    pipeline = load_pipeline(args.pipeline)

    time_start = args.start or pipeline.time_start
    time_end = args.end or pipeline.time_end

    job_dir = Path(args.job_dir) if args.job_dir else get_job_dir()
    store = JobStore(job_dir)
    drive_folder = pipeline.drive_folder or get_drive_folder_name()

    if args.retry_failed and not args.dry_run:
        _reset_failed_jobs(store)

    dates = list(iter_daily_date_range(time_start, time_end))
    if not dates:
        print("No dates in range; nothing to enqueue.", file=sys.stderr)
        sys.exit(0)

    postprocess_cfg = PostprocessConfig(
        steps=[StepConfig(step_id=s["step_id"], params=s["params"])
               for s in pipeline.postprocess_steps]
    )

    enqueued = 0
    skipped = 0
    for d in dates:
        d_next = date.fromordinal(d.toordinal() + 1)
        for tile in pipeline.tiles:
            tile_id = tile.tile_id
            if tile_id:
                export_name = image_day_tile_prefix(pipeline.builder_id, d, tile_id)
            else:
                export_name = image_day_prefix(pipeline.builder_id, d)
            job_id = export_name

            if store.is_completed(job_id):
                skipped += 1
                continue
            if args.dry_run:
                tile_label = f" [{tile_id}]" if tile_id else ""
                print(f"[dry-run] would enqueue: {job_id}{tile_label}")
                enqueued += 1
                continue
            if store.exists(job_id):
                existing = store.load(job_id)
                if existing and not existing.state.is_terminal:
                    skipped += 1
                    continue

            job_spec = JobSpec(
                job_id=job_id,
                export_name=export_name,
                gee=GeeExportParams(
                    builder_id=pipeline.builder_id,
                    builder_config=dict(pipeline.builder_config),
                    time_start=d.isoformat(),
                    time_end=d_next.isoformat(),
                    region_geojson=tile.region_geojson,
                    drive_folder=drive_folder,
                    tile_id=tile_id,
                ),
                postprocess=postprocess_cfg,
            )
            store.save(JobRecord(spec=job_spec))
            enqueued += 1

    print(f"Enqueued {enqueued} job(s), skipped {skipped}.")

    if not args.dry_run:
        from gee_exporter.drive.client import DriveClient  # pylint: disable=import-outside-toplevel
        from gee_exporter.gee.client import init_earth_engine  # pylint: disable=import-outside-toplevel
        from gee_exporter.monitor.runner import JobRunner  # pylint: disable=import-outside-toplevel

        init_earth_engine()
        drive = DriveClient.from_config()
        runner = JobRunner.from_config(
            job_dir=job_dir,
            raw_dir=get_raw_dir(),
            sample_dir=get_sample_dir(),
            drive=drive,
            max_concurrent=pipeline.max_concurrent or get_max_concurrent(),
            poll_interval=get_poll_interval(),
        )
        runner.run_until_done()


# ---------------------------------------------------------------------------
# `era5` sub-command  (shortcut for ERA5-Land daily)
# ---------------------------------------------------------------------------


def _add_era5_parser(sub: argparse._SubParsersAction) -> None:  # pylint: disable=protected-access
    p = sub.add_parser("era5", help="ERA5-Land daily export shortcut.")
    p.add_argument("--start", required=True, metavar="YYYY-MM-DD")
    p.add_argument("--end", required=True, metavar="YYYY-MM-DD")

    input_grp = p.add_mutually_exclusive_group(required=True)
    input_grp.add_argument("--tile-manifest", metavar="FILE")
    input_grp.add_argument("--geometry", metavar="FILE")

    p.add_argument("--region", metavar="FILE")
    p.add_argument("--geometry-path", metavar="FILE",
                   help="Alias for --geometry (passed to zonal_sample step).")
    p.add_argument("--id-column", default="hylak_id", metavar="COL")
    p.add_argument("--output-dir", default="", metavar="DIR")
    p.add_argument("--output-format", choices=["parquet", "csv"], default="parquet")
    p.add_argument(
        "--sink", nargs="+",
        default=["zonal_sample", "file_sink"],
        metavar="STEP",
        help="Postprocess step IDs in order (default: zonal_sample file_sink).",
    )
    p.add_argument("--db-table", default="era5_forcing", metavar="TABLE")
    p.add_argument("--catalog", metavar="FILE")
    p.add_argument("--run", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--retry-failed", action="store_true")
    p.add_argument("--max-concurrent", type=int, default=0, metavar="N")


def _cmd_era5(args: argparse.Namespace) -> None:
    """ERA5 shortcut: builds a temporary pipeline YAML equivalent and calls _cmd_run."""
    from gee_exporter.config import (  # pylint: disable=import-outside-toplevel
        get_drive_folder_name,
        get_job_dir,
        get_max_concurrent,
        get_poll_interval,
        get_raw_dir,
        get_sample_dir,
    )
    from gee_exporter.export.namer import (  # pylint: disable=import-outside-toplevel
        image_day_prefix,
        image_day_tile_prefix,
        iter_daily_date_range,
    )
    from gee_exporter.jobs.models import (  # pylint: disable=import-outside-toplevel
        GeeExportParams,
        JobRecord,
        JobSpec,
        PostprocessConfig,
        StepConfig,
    )
    from gee_exporter.jobs.store import JobStore  # pylint: disable=import-outside-toplevel

    tiles = _load_era5_tiles(args)
    job_dir = Path(args.job_dir) if args.job_dir else get_job_dir()
    store = JobStore(job_dir)
    drive_folder = get_drive_folder_name()

    if args.retry_failed and not args.dry_run:
        _reset_failed_jobs(store)

    catalog_cfg: dict = {"catalog": args.catalog} if args.catalog else {}

    # Build postprocess steps from --sink list
    steps: list[StepConfig] = []
    geometry_path_for_sample = (
        args.geometry_path or args.geometry or
        (tiles[0]["geometry_path"] if tiles else "")
    )
    for sink in args.sink:
        if sink == "zonal_sample":
            steps.append(StepConfig(
                step_id="zonal_sample",
                params={"geometry_path": geometry_path_for_sample,
                        "id_column": args.id_column},
            ))
        elif sink == "file_sink":
            if not args.output_dir:
                print("Error: --output-dir is required for file_sink.", file=sys.stderr)
                sys.exit(1)
            steps.append(StepConfig(
                step_id="file_sink",
                params={"output_dir": args.output_dir, "format": args.output_format},
            ))
        elif sink == "db_sink":
            steps.append(StepConfig(
                step_id="db_sink",
                params={"table": args.db_table, "id_column": args.id_column},
            ))
        else:
            steps.append(StepConfig(step_id=sink, params={}))

    postprocess_cfg = PostprocessConfig(steps=steps)

    dates = list(iter_daily_date_range(args.start, args.end))
    if not dates:
        print("No dates in range.", file=sys.stderr)
        sys.exit(0)

    enqueued = skipped = 0
    for d in dates:
        d_next = date.fromordinal(d.toordinal() + 1)
        for tile in tiles:
            tile_id: str = tile["tile_id"]
            if tile_id:
                export_name = image_day_tile_prefix("era5_daily", d, tile_id)
            else:
                export_name = image_day_prefix("era5_daily", d)
            job_id = export_name

            if store.is_completed(job_id):
                skipped += 1
                continue
            if args.dry_run:
                print(f"[dry-run] would enqueue: {job_id}")
                enqueued += 1
                continue
            if store.exists(job_id):
                existing = store.load(job_id)
                if existing and not existing.state.is_terminal:
                    skipped += 1
                    continue

            spec = JobSpec(
                job_id=job_id,
                export_name=export_name,
                gee=GeeExportParams(
                    builder_id="era5_daily",
                    builder_config=catalog_cfg,
                    time_start=d.isoformat(),
                    time_end=d_next.isoformat(),
                    region_geojson=tile["region_geojson"],
                    drive_folder=drive_folder,
                    tile_id=tile_id,
                ),
                postprocess=postprocess_cfg,
            )
            store.save(JobRecord(spec=spec))
            enqueued += 1

    print(f"Enqueued {enqueued} job(s), skipped {skipped}.")

    if args.run and not args.dry_run:
        from gee_exporter.drive.client import DriveClient  # pylint: disable=import-outside-toplevel
        from gee_exporter.gee.client import init_earth_engine  # pylint: disable=import-outside-toplevel
        from gee_exporter.monitor.runner import JobRunner  # pylint: disable=import-outside-toplevel

        init_earth_engine()
        drive = DriveClient.from_config()
        max_c = args.max_concurrent or get_max_concurrent()
        runner = JobRunner.from_config(
            job_dir=job_dir,
            raw_dir=get_raw_dir(),
            sample_dir=get_sample_dir(),
            drive=drive,
            max_concurrent=max_c,
            poll_interval=get_poll_interval(),
        )
        runner.run_until_done()


def _load_era5_tiles(args: argparse.Namespace) -> list[dict]:
    if args.tile_manifest:
        from gee_exporter.pipeline.loader import _parse_manifest  # pylint: disable=import-outside-toplevel
        tiles_raw = _parse_manifest(Path(args.tile_manifest))
        return [
            {"tile_id": t.tile_id, "geometry_path": t.geometry_path,
             "region_geojson": t.region_geojson}
            for t in tiles_raw
        ]
    gp = Path(args.geometry).resolve()
    if not gp.is_file():
        print(f"Error: geometry file not found: {gp}", file=sys.stderr)
        sys.exit(1)
    region_geojson = None
    if getattr(args, "region", None):
        rp = Path(args.region)
        if not rp.is_file():
            print(f"Error: region file not found: {rp}", file=sys.stderr)
            sys.exit(1)
        with rp.open(encoding="utf-8") as fh:
            region_geojson = json.load(fh)
    return [{"tile_id": "", "geometry_path": str(gp), "region_geojson": region_geojson}]


# ---------------------------------------------------------------------------
# `status` sub-command
# ---------------------------------------------------------------------------


def _add_status_parser(sub: argparse._SubParsersAction) -> None:  # pylint: disable=protected-access
    p = sub.add_parser("status", help="Show current job states.")
    p.add_argument("--verbose", action="store_true", help="Print one line per job.")


def _cmd_status(args: argparse.Namespace) -> None:
    from gee_exporter.config import get_job_dir  # pylint: disable=import-outside-toplevel
    from gee_exporter.jobs.store import JobStore  # pylint: disable=import-outside-toplevel

    job_dir = Path(args.job_dir) if args.job_dir else get_job_dir()
    store = JobStore(job_dir)
    if getattr(args, "verbose", False):
        store.print_all()
    else:
        store.print_summary()


# ---------------------------------------------------------------------------
# `retry` sub-command
# ---------------------------------------------------------------------------


def _add_retry_parser(sub: argparse._SubParsersAction) -> None:  # pylint: disable=protected-access
    p = sub.add_parser("retry", help="Reset a failed job to HOLD for re-try.")
    p.add_argument("--job-id", required=True, metavar="ID")


def _cmd_retry(args: argparse.Namespace) -> None:
    from gee_exporter.config import get_job_dir  # pylint: disable=import-outside-toplevel
    from gee_exporter.jobs.models import JobState  # pylint: disable=import-outside-toplevel
    from gee_exporter.jobs.store import JobStore  # pylint: disable=import-outside-toplevel

    job_dir = Path(args.job_dir) if args.job_dir else get_job_dir()
    store = JobStore(job_dir)
    record = store.load(args.job_id)
    if record is None:
        print(f"Job not found: {args.job_id}", file=sys.stderr)
        sys.exit(1)
    if record.state != JobState.FAILED:
        print(f"Job {args.job_id} is in state {record.state.value}, not FAILED. Nothing to do.")
        return
    store.save(_reset_failed_record(record))
    print(f"Reset job {args.job_id} to HOLD.")


# ---------------------------------------------------------------------------
# `auth` sub-command
# ---------------------------------------------------------------------------


def _add_auth_parser(sub: argparse._SubParsersAction) -> None:  # pylint: disable=protected-access
    sub.add_parser(
        "auth",
        help=(
            "Run the Google Drive OAuth browser flow and save the token. "
            "Set GEE_EXPORTER_TOKEN_FILE and GEE_EXPORTER_CREDENTIALS_FILE "
            "to control where the token is saved."
        ),
    )


def _cmd_auth(_args: argparse.Namespace) -> None:
    from gee_exporter.config import get_credentials_file, get_token_file  # pylint: disable=import-outside-toplevel
    from gee_exporter.drive.client import DriveClient  # pylint: disable=import-outside-toplevel

    cred = get_credentials_file()
    token = get_token_file()
    print(f"Credentials : {cred}")
    print(f"Token target: {token}")
    client = DriveClient(credentials_file=cred, token_file=token)
    client.connect()
    print(f"Auth OK — token saved to {token}")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _reset_failed_record(record):
    from gee_exporter.jobs.models import JobState  # pylint: disable=import-outside-toplevel

    return dataclasses.replace(
        record,
        state=JobState.HOLD,
        attempt=0,
        last_error=None,
        task_id=None,
        drive_file_id=None,
        local_raw_path=None,
        local_sample_path=None,
        updated_at=datetime.now(tz=timezone.utc).isoformat(),
    )


def _reset_failed_jobs(store) -> int:
    from gee_exporter.jobs.models import JobState  # pylint: disable=import-outside-toplevel

    count = 0
    for record in store.load_all():
        if record.state != JobState.FAILED:
            continue
        store.save(_reset_failed_record(record))
        count += 1
    return count


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> None:
    """Entry point for the ``gee-exporter`` CLI."""
    parser = _build_parser()
    args = parser.parse_args(argv)

    from gee_exporter.config import load_env  # pylint: disable=import-outside-toplevel
    from gee_exporter.utils.logger import setup_logging  # pylint: disable=import-outside-toplevel

    load_env(args.env_file if hasattr(args, "env_file") else None)
    setup_logging(verbose=getattr(args, "verbose", False))

    dispatch = {
        "run": _cmd_run,
        "era5": _cmd_era5,
        "status": _cmd_status,
        "retry": _cmd_retry,
        "auth": _cmd_auth,
    }
    handler = dispatch.get(args.command)
    if handler is None:
        parser.print_help()
        sys.exit(1)
    handler(args)


if __name__ == "__main__":
    main()
