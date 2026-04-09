"""JobRunner: drives job records through the state machine in a polling loop.

On startup, stalled in-flight jobs (from a previous crashed run) are reset
to HOLD so they re-enter the pipeline via the fast-track checks in
:class:`~gee_exporter.state_machine.hold.HoldState`.

Only active (in-flight) job files are loaded each cycle; HOLD jobs are
pulled lazily from a queue built during the one-time recovery scan.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from pathlib import Path

from gee_exporter.drive.client import DriveClient
from gee_exporter.jobs.models import JobRecord, JobState
from gee_exporter.jobs.store import JobStore
from gee_exporter.monitor.throttle import ConcurrencyThrottle
from gee_exporter.state_machine.base import StateContext, TaskState
from gee_exporter.state_machine.cleanup import CleanupState
from gee_exporter.state_machine.download import DownloadState
from gee_exporter.state_machine.export_state import ExportState
from gee_exporter.state_machine.hold import HoldState
from gee_exporter.state_machine.postprocess_state import PostprocessState

log = logging.getLogger(__name__)

_STATE_HANDLERS: dict[JobState, type[TaskState]] = {
    JobState.HOLD: HoldState,
    JobState.EXPORT: ExportState,
    JobState.DOWNLOAD: DownloadState,
    JobState.POSTPROCESS: PostprocessState,
    JobState.CLEANUP: CleanupState,
}


class JobRunner:
    """Synchronous polling runner that advances jobs through the state machine.

    Args:
        store: Persistence store for job records.
        context: Shared services (Drive, throttle, directories).
        poll_interval: Seconds to sleep between full-cycle polls.
        hold_queue: Pre-built queue of HOLD job IDs (from recovery scan).
    """

    def __init__(
        self,
        store: JobStore,
        context: StateContext,
        poll_interval: float = 15.0,
        hold_queue: deque[str] | None = None,
        active_ids: set[str] | None = None,
    ) -> None:
        self._store = store
        self._context = context
        self._poll_interval = poll_interval
        self._active_ids: set[str] = set(active_ids or ())
        self._hold_queue: deque[str] = hold_queue or deque()

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def step_once(self) -> int:
        """Advance every actionable job by one state-machine step.

        1. Process known active (in-flight) jobs by loading their files
           individually — O(active) not O(total).
        2. Pull HOLD jobs from the queue while the throttle has spare
           capacity.

        Returns:
            Number of jobs that changed state in this cycle.
        """
        changed = 0

        # --- 1. Process active (in-flight) jobs -------------------------
        # Jobs that fall back to HOLD during this phase are deferred to the
        # *next* cycle to avoid double-processing in a single step.
        deferred: list[str] = []

        for job_id in list(self._active_ids):
            record = self._store.load(job_id)
            if record is None:
                self._active_ids.discard(job_id)
                continue
            if record.state.is_terminal:
                self._active_ids.discard(job_id)
                continue
            if record.state == JobState.HOLD:
                self._active_ids.discard(job_id)
                deferred.append(job_id)
                continue

            new_record = self._step_job(record)
            if new_record is not record:
                self._store.save(new_record)
                changed += 1
                if new_record.state.is_terminal:
                    self._active_ids.discard(job_id)
                elif new_record.state == JobState.HOLD:
                    self._active_ids.discard(job_id)
                    deferred.append(job_id)

        # --- 2. Pull HOLD jobs while throttle has spare capacity --------
        # Cap the batch to max_concurrent so that one cycle doesn't
        # monopolise the runner when many jobs fast-track through the
        # full pipeline (HOLD→WRITE→CLEANUP→COMPLETED) in a single step.
        max_per_cycle = self._context.throttle.max_concurrent
        hold_budget = min(len(self._hold_queue), max_per_cycle)
        attempts = 0
        while attempts < hold_budget and self._context.throttle.can_acquire():
            job_id = self._hold_queue.popleft()
            attempts += 1
            record = self._store.load(job_id)
            if record is None:
                continue
            if record.state != JobState.HOLD:
                if record.state.is_active:
                    self._active_ids.add(job_id)
                continue

            new_record = self._step_job(record)
            if new_record is record:
                self._hold_queue.appendleft(job_id)
                break
            self._store.save(new_record)
            changed += 1
            if new_record.state.is_active:
                self._active_ids.add(new_record.spec.job_id)

        # Deferred jobs re-enter the queue for the next cycle.
        self._hold_queue.extend(deferred)

        return changed

    def run_until_done(self) -> None:
        """Block until all non-terminal jobs have completed or failed.

        Calls :meth:`step_once` in a tight loop, sleeping
        ``poll_interval`` seconds between cycles.
        """
        log.info(
            "JobRunner starting (poll_interval=%.0fs, throttle=%s, "
            "hold_queue=%d)",
            self._poll_interval,
            self._context.throttle,
            len(self._hold_queue),
        )
        try:
            while True:
                changed = self.step_once()
                summary = self._store.summarise()
                non_terminal = sum(
                    count for state, count in summary.items()
                    if state not in ("completed", "failed")
                )
                in_flight = len(self._context.futures)
                log.info(
                    "Poll cycle done: %d changed, active=%d, bg_io=%d, "
                    "hold_queue=%d | %s",
                    changed,
                    len(self._active_ids),
                    in_flight,
                    len(self._hold_queue),
                    summary,
                )
                if non_terminal == 0 and in_flight == 0:
                    log.info("No active jobs remain.  Runner finished.")
                    break
                time.sleep(self._poll_interval)
        finally:
            self._shutdown_executor()

    # ------------------------------------------------------------------
    # Single-job advancement
    # ------------------------------------------------------------------

    def _step_job(self, record: JobRecord) -> JobRecord:
        """Run the state handler for *record*, chaining any follow-up handlers.

        When a handler returns a non-None *next_handler*, it is executed
        immediately within the same step.  This lets fast transitions like
        WRITE → CLEANUP → COMPLETED complete in a single poll cycle instead
        of wasting a concurrency slot for an entire cycle on trivial work.
        """
        handler_cls = _STATE_HANDLERS.get(record.state)
        if handler_cls is None:
            log.debug(
                "Job %s is in terminal state %s, nothing to do",
                record.spec.job_id,
                record.state.value,
            )
            return record

        handler = handler_cls()
        try:
            updated, next_handler = handler.handle(record, self._context)
        except Exception as exc:  # pylint: disable=broad-except
            log.exception(
                "Job %s: unhandled exception in %s: %s",
                record.spec.job_id,
                handler_cls.__name__,
                exc,
            )
            return record.fail(f"Unhandled exception: {exc}")

        while next_handler is not None and updated.state not in (
            JobState.HOLD, JobState.FAILED,
        ):
            try:
                updated, next_handler = next_handler.handle(
                    updated, self._context,
                )
            except Exception as exc:  # pylint: disable=broad-except
                log.exception(
                    "Job %s: unhandled exception in chained %s: %s",
                    updated.spec.job_id,
                    type(next_handler).__name__,
                    exc,
                )
                return updated.fail(f"Unhandled exception: {exc}")

        return updated

    # ------------------------------------------------------------------
    # Lifecycle helpers
    # ------------------------------------------------------------------

    def _shutdown_executor(self) -> None:
        """Drain running background tasks, flush the write buffer, and shut
        down the thread pool."""
        futures = self._context.futures
        if futures:
            log.info("Waiting for %d background I/O task(s) to finish …", len(futures))
            for job_id, fut in list(futures.items()):
                try:
                    fut.result(timeout=120)
                except Exception as exc:  # pylint: disable=broad-except
                    log.warning("Job %s: background task error during shutdown: %s", job_id, exc)
            futures.clear()
        if self._context.write_buffer is not None:
            self._context.write_buffer.close()
        self._context.executor.shutdown(wait=False)
        log.info("Thread pool shut down.")

    # ------------------------------------------------------------------
    # Factory
    # ------------------------------------------------------------------

    @classmethod
    def from_config(
        cls,
        job_dir: Path,
        raw_dir: Path,
        sample_dir: Path,
        drive: "DriveClient",
        max_concurrent: int = 5,
        poll_interval: float = 15.0,
    ) -> "JobRunner":
        """Create a :class:`JobRunner` with startup recovery.

        1. Scan all job files once (fast regex for state, full parse only
           for stalled jobs that need resetting).
        2. Reset stalled in-flight jobs to HOLD.
        3. Initialise the throttle at zero (all slots free after recovery).
        4. Return a runner with a pre-built HOLD queue ready to go.
        """
        store = JobStore(job_dir)

        recovery = store.recover_stalled()
        log.info(
            "Recovery complete: %d HOLD job(s), %d active job(s)",
            len(recovery.hold_ids),
            len(recovery.active_ids),
        )

        throttle = ConcurrencyThrottle(
            max_concurrent=max_concurrent,
            initial_count=len(recovery.active_ids),
        )

        write_buffer = None
        try:
            from gee_exporter.db.client import DBClient  # pylint: disable=import-outside-toplevel
            from gee_exporter.write.buffer import WriteBuffer  # pylint: disable=import-outside-toplevel

            db = DBClient.from_config()
            write_buffer = WriteBuffer(db, flush_interval=5.0, max_pending_rows=1_000_000)
        except Exception as exc:  # pylint: disable=broad-except
            log.warning("WriteBuffer unavailable, falling back to per-job writes: %s", exc)

        context = StateContext(
            drive=drive,
            throttle=throttle,
            raw_dir=raw_dir,
            sample_dir=sample_dir,
            write_buffer=write_buffer,
        )
        return cls(
            store=store,
            context=context,
            poll_interval=poll_interval,
            hold_queue=recovery.hold_ids,
            active_ids=recovery.active_ids,
        )


__all__ = ["JobRunner"]
