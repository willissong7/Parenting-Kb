"""Non-blocking background task manager for ingestion and reindex jobs."""

import asyncio
from datetime import datetime, timezone
from typing import Awaitable, Callable, Optional
import uuid

from kb_common.models import TaskInfo


class TaskManager:
    """Tracks background write/reindex tasks and serializes writes with a lock."""

    def __init__(self, max_history: int = 30) -> None:
        self._tasks: dict[str, TaskInfo] = {}
        self._order: list[str] = []
        self._max_history = max_history
        self._write_lock = asyncio.Lock()

    def list_tasks(self) -> list[TaskInfo]:
        """Return tasks in reverse chronological order."""
        return [self._tasks[tid] for tid in reversed(self._order) if tid in self._tasks]

    def get_task(self, task_id: str) -> Optional[TaskInfo]:
        """Return a single task by ID."""
        return self._tasks.get(task_id)

    def update_task(self, task_id: str, **kwargs: object) -> None:
        """Update fields of an existing task."""
        task = self._tasks.get(task_id)
        if not task:
            return
        self._tasks[task_id] = task.model_copy(update=kwargs)

    def submit(
        self,
        task_type: str,
        target_collection: Optional[str],
        coro_factory: Callable[[str], Awaitable[None]],
    ) -> TaskInfo:
        """Register and schedule a background task without blocking caller."""
        task_id = uuid.uuid4().hex[:12]
        now = datetime.now(timezone.utc).isoformat()
        info = TaskInfo(
            task_id=task_id,
            task_type=task_type,
            status="pending",
            progress=0,
            message="等待执行...",
            target_collection=target_collection,
            created_at=now,
        )
        self._tasks[task_id] = info
        self._order.append(task_id)
        if len(self._order) > self._max_history:
            oldest = self._order.pop(0)
            self._tasks.pop(oldest, None)

        async def _runner() -> None:
            async with self._write_lock:
                self.update_task(task_id, status="running", progress=5, message="开始执行...")
                try:
                    await coro_factory(task_id)
                    cur = self._tasks[task_id]
                    if cur.status != "failed":
                        self.update_task(
                            task_id,
                            status="completed",
                            progress=100,
                            finished_at=datetime.now(timezone.utc).isoformat(),
                        )
                except Exception as exc:
                    self.update_task(
                        task_id,
                        status="failed",
                        error=str(exc),
                        message=f"执行失败: {exc}",
                        finished_at=datetime.now(timezone.utc).isoformat(),
                    )

        asyncio.create_task(_runner())
        return info
