"""Chat-vs-worker provider lane context and bounded concurrency isolation."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextvars import ContextVar, Token
from types import TracebackType
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from app.config import Settings

ProviderLane = Literal["chat", "worker"]

_ACTIVE_PROVIDER_LANE: ContextVar[ProviderLane] = ContextVar(
    "wikime_provider_lane",
    default="chat",
)


def get_active_provider_lane() -> ProviderLane:
    """Return the active provider priority lane ('chat' or 'worker')."""
    return _ACTIVE_PROVIDER_LANE.get()


class _ProviderLaneContext:
    """Sync + async context manager binding the current execution lane."""

    def __init__(self, lane: ProviderLane) -> None:
        if lane not in ("chat", "worker"):
            raise ValueError(f"Invalid provider lane {lane!r}; expected 'chat' or 'worker'.")
        self._lane: ProviderLane = lane
        self._tokens: list[Token[ProviderLane]] = []

    def __enter__(self) -> ProviderLane:
        self._tokens.append(_ACTIVE_PROVIDER_LANE.set(self._lane))
        return self._lane

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._tokens:
            _ACTIVE_PROVIDER_LANE.reset(self._tokens.pop())

    async def __aenter__(self) -> ProviderLane:
        return self.__enter__()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.__exit__(exc_type, exc, tb)


def use_provider_lane(lane: ProviderLane) -> _ProviderLaneContext:
    """Bind provider calls inside this block to 'chat' or 'worker' capacity lane."""
    return _ProviderLaneContext(lane)


class ProviderLaneLimiter:
    """Dedicated chat-vs-worker semaphore isolation and 429 throttle tracking."""

    def __init__(
        self,
        *,
        chat_max_concurrent: int = 2,
        worker_max_concurrent: int = 1,
        max_active_worker_tasks: int = 1,
    ) -> None:
        if chat_max_concurrent < 1:
            raise ValueError("chat_max_concurrent must be >= 1")
        if worker_max_concurrent < 1:
            raise ValueError("worker_max_concurrent must be >= 1")
        if max_active_worker_tasks < 1:
            raise ValueError("max_active_worker_tasks must be >= 1")

        self._chat_cap = int(chat_max_concurrent)
        self._worker_cap = int(worker_max_concurrent)
        self._max_active_worker_tasks = int(max_active_worker_tasks)

        self._chat_semaphore = asyncio.Semaphore(self._chat_cap)
        self._worker_semaphore = asyncio.Semaphore(self._worker_cap)
        self._worker_task_semaphore = asyncio.Semaphore(self._max_active_worker_tasks)

        self._active_by_lane: dict[ProviderLane, int] = {"chat": 0, "worker": 0}
        self._peak_by_lane: dict[ProviderLane, int] = {"chat": 0, "worker": 0}
        self._requests_by_lane: dict[ProviderLane, int] = {"chat": 0, "worker": 0}
        self._throttle_events_by_lane: dict[ProviderLane, int] = {"chat": 0, "worker": 0}
        self._active_worker_tasks = 0
        self._peak_worker_tasks = 0
        self._worker_tasks_total = 0

    @classmethod
    def from_settings(
        cls,
        cfg: Settings,
        *,
        max_active_worker_tasks: int | None = None,
    ) -> ProviderLaneLimiter:
        chat_cap = max(1, int(cfg.AI_MAX_CONCURRENT_PROVIDER_REQUESTS))
        worker_cap = max(1, int(cfg.WORKER_MAX_CONCURRENT_PROVIDER_REQUESTS))
        task_cap = max(
            1,
            int(
                max_active_worker_tasks
                if max_active_worker_tasks is not None
                else cfg.MAX_ACTIVE_WORKER_TASKS
            ),
        )
        return cls(
            chat_max_concurrent=chat_cap,
            worker_max_concurrent=worker_cap,
            max_active_worker_tasks=task_cap,
        )

    @property
    def chat_max_concurrent(self) -> int:
        return self._chat_cap

    @property
    def worker_max_concurrent(self) -> int:
        return self._worker_cap

    @property
    def max_active_worker_tasks(self) -> int:
        return self._max_active_worker_tasks

    def configure_worker_limits(
        self,
        *,
        worker_max_concurrent: int | None = None,
        max_active_worker_tasks: int | None = None,
    ) -> None:
        """Adjust idle worker lane limits cleanly from resolved runtime Settings."""
        if worker_max_concurrent is not None:
            resolved_worker = max(1, int(worker_max_concurrent))
            if resolved_worker != self._worker_cap and self._active_by_lane["worker"] == 0:
                self._worker_cap = resolved_worker
                self._worker_semaphore = asyncio.Semaphore(resolved_worker)
        if max_active_worker_tasks is not None:
            resolved_tasks = max(1, int(max_active_worker_tasks))
            if resolved_tasks != self._max_active_worker_tasks and self._active_worker_tasks == 0:
                self._max_active_worker_tasks = resolved_tasks
                self._worker_task_semaphore = asyncio.Semaphore(resolved_tasks)

    def semaphore_for(self, lane: ProviderLane) -> asyncio.Semaphore:
        if lane == "chat":
            return self._chat_semaphore
        if lane == "worker":
            return self._worker_semaphore
        raise ValueError(f"Invalid provider lane {lane!r}; expected 'chat' or 'worker'.")

    def record_enter(self, lane: ProviderLane) -> None:
        self._active_by_lane[lane] += 1
        self._requests_by_lane[lane] += 1
        self._peak_by_lane[lane] = max(self._peak_by_lane[lane], self._active_by_lane[lane])

    def record_exit(self, lane: ProviderLane) -> None:
        self._active_by_lane[lane] = max(0, self._active_by_lane[lane] - 1)

    @contextlib.asynccontextmanager
    async def acquire_provider_slot(
        self, lane: ProviderLane | None = None
    ) -> AsyncIterator[ProviderLane]:
        resolved_lane = lane if lane is not None else get_active_provider_lane()
        sem = self.semaphore_for(resolved_lane)
        await sem.acquire()
        self.record_enter(resolved_lane)
        try:
            yield resolved_lane
        finally:
            self.record_exit(resolved_lane)
            sem.release()

    @contextlib.asynccontextmanager
    async def acquire_worker_task(self) -> AsyncIterator[None]:
        await self._worker_task_semaphore.acquire()
        self._active_worker_tasks += 1
        self._worker_tasks_total += 1
        self._peak_worker_tasks = max(self._peak_worker_tasks, self._active_worker_tasks)
        try:
            yield
        finally:
            self._active_worker_tasks = max(0, self._active_worker_tasks - 1)
            self._worker_task_semaphore.release()

    def observe_throttle(self, lane: ProviderLane, *, status_code: int = 429) -> None:
        del status_code
        if lane not in ("chat", "worker"):
            raise ValueError(f"Invalid provider lane {lane!r}; expected 'chat' or 'worker'.")
        self._throttle_events_by_lane[lane] += 1

    @property
    def throttle_events_total(self) -> int:
        return self._throttle_events_by_lane["chat"] + self._throttle_events_by_lane["worker"]

    def snapshot(self) -> dict[str, Any]:
        return {
            "chat_cap": self._chat_cap,
            "worker_cap": self._worker_cap,
            "max_active_worker_tasks": self._max_active_worker_tasks,
            "active_by_lane": dict(self._active_by_lane),
            "peak_by_lane": dict(self._peak_by_lane),
            "requests_by_lane": dict(self._requests_by_lane),
            "throttle_events_total": self.throttle_events_total,
            "throttle_events_by_lane": dict(self._throttle_events_by_lane),
            "active_worker_tasks": self._active_worker_tasks,
            "peak_worker_tasks": self._peak_worker_tasks,
            "worker_tasks_total": self._worker_tasks_total,
        }


__all__ = [
    "ProviderLane",
    "ProviderLaneLimiter",
    "get_active_provider_lane",
    "use_provider_lane",
]
