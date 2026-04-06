"""Abstract base for state handlers and the shared context object."""

from __future__ import annotations

from abc import ABC, abstractmethod
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from gee_exporter.drive.client import DriveClient
from gee_exporter.jobs.models import JobRecord
from gee_exporter.monitor.throttle import ConcurrencyThrottle

if TYPE_CHECKING:
    from gee_exporter.write.buffer import WriteBuffer


@dataclass
class StateContext:
    """Services and configuration injected into each state handler.

    Attributes:
        drive: Authenticated Google Drive client.
        throttle: Concurrency limiter shared by all jobs.
        raw_dir: Directory for downloaded raw GeoTIFF files.
        sample_dir: Working directory for intermediate postprocess outputs.
        executor: Thread pool for heavy I/O (download, postprocess, write).
        futures: In-flight background tasks keyed by job_id.
        write_buffer: Optional coalescing DB write buffer shared across jobs.
    """

    drive: DriveClient
    throttle: ConcurrencyThrottle
    raw_dir: Path
    sample_dir: Path
    executor: ThreadPoolExecutor = field(
        default_factory=lambda: ThreadPoolExecutor(max_workers=4, thread_name_prefix="io"),
    )
    futures: dict[str, Future] = field(default_factory=dict)
    write_buffer: "WriteBuffer | None" = None


class TaskState(ABC):
    """One node in the job state machine.

    A :class:`TaskState` is a *stateless handler*: all mutable data lives in
    :class:`~gee_exporter.jobs.models.JobRecord`.  Implementations must be
    idempotent – the monitor may call :meth:`handle` multiple times for the
    same record (e.g. after a restart) until a state transition occurs.
    """

    @abstractmethod
    def handle(
        self,
        record: JobRecord,
        context: StateContext,
    ) -> tuple[JobRecord, "TaskState | None"]:
        """Advance the job by one step.

        Args:
            record: Current immutable job record snapshot.
            context: Injected services (Drive, throttle, directories).

        Returns:
            A 2-tuple of the (possibly updated) :class:`JobRecord` and the
            **next** state handler, or ``None`` to remain in the current state
            until the next poll cycle.
        """


__all__ = ["StateContext", "TaskState"]
