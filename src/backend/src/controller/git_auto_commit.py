"""Auto-commit of the Git working copy (#259): off by default.

With ``GIT_AUTO_COMMIT`` on, a background asyncio task commits and pushes the
working copy's changes every ``GIT_AUTO_COMMIT_INTERVAL`` seconds, in one
commit whose message sums them up (``auto_commit_message``). Nothing is
committed when there are no changes. A tick is skipped while a Sync All runs
(or a delivery writes files): it holds the delivery service's working-copy lock,
and a partial sync is never committed. The task starts and stops when the
setting changes at runtime (``apply_settings``, from any thread).
"""
from __future__ import annotations

import asyncio
from collections import Counter
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, List, Optional

from src.common.config import get_settings
from src.common.logging import get_logger

logger = get_logger(__name__)

# Shortest and longest interval (seconds) the setting accepts
MIN_INTERVAL = 10
MAX_INTERVAL = 86400

# What a changed file is, by where it is: (directory, file name suffix, singular, plural)
_KINDS = (
    ('contracts/', '', 'contract', 'contracts'),
    ('products/', '', 'product', 'products'),
    ('config/', '-domain.yaml', 'domain', 'domains'),
    ('config/', '-role.yaml', 'role', 'roles'),
    ('config/', '-namespace.yaml', 'tag namespace', 'tag namespaces'),
    ('metric_views/', '', 'metric view file', 'metric view files'),
    ('changes/', '', 'change', 'changes'),
)


def _kind(path: str) -> tuple:
    for prefix, suffix, one, many in _KINDS:
        if path.startswith(prefix) and path.endswith(suffix):
            return one, many
    return 'other file', 'other files'


def auto_commit_message(paths: Iterable[str], now: Optional[datetime] = None) -> str:
    """``Ontos auto-sync: 3 files changed (2 contracts, 1 product) at 2026-12-12 10:00:00 UTC``."""
    paths = list(paths)
    counts = Counter(_kind(path) for path in paths)
    parts = [f"{n} {one if n == 1 else many}"
             for (one, many), n in sorted(counts.items(), key=lambda item: (-item[1], item[0][0]))]
    when = (now or datetime.now(timezone.utc)).strftime('%Y-%m-%d %H:%M:%S UTC')
    files = 'file' if len(paths) == 1 else 'files'
    return f"Ontos auto-sync: {len(paths)} {files} changed ({', '.join(parts)}) at {when}"


def interval_seconds(settings: Any) -> int:
    try:
        value = int(getattr(settings, 'GIT_AUTO_COMMIT_INTERVAL', 60))
    except (TypeError, ValueError):
        value = 60
    return min(max(value, MIN_INTERVAL), MAX_INTERVAL)


def _git_service():
    from src.common.git import get_git_service
    try:
        return get_git_service()
    except RuntimeError:
        return None


def _delivery_service():
    from src.controller.delivery_service import get_delivery_service
    try:
        return get_delivery_service()
    except RuntimeError:
        return None


class GitAutoCommitWorker:
    """The auto-commit task of one app process."""

    def __init__(
        self,
        settings: Callable[[], Any] = get_settings,
        git_service: Callable[[], Any] = _git_service,
        delivery_service: Callable[[], Any] = _delivery_service,
    ) -> None:
        self._settings = settings
        self._git_service = git_service
        self._delivery_service = delivery_service
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._task: Optional[asyncio.Task] = None
        # Set to start the wait for the next tick again (the interval changed)
        self._rescheduled: Optional[asyncio.Event] = None

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    # --- lifecycle -----------------------------------------------------------------

    def attach(self, loop: asyncio.AbstractEventLoop) -> None:
        """Bind to the app's event loop and start when the setting is on."""
        self._loop = loop
        self._start_or_stop()

    def apply_settings(self) -> None:
        """The settings changed (from any thread): start, stop, or re-time the task."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._start_or_stop()
        else:
            loop.call_soon_threadsafe(self._start_or_stop)

    async def shutdown(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    def _start_or_stop(self) -> None:
        enabled = bool(getattr(self._settings(), 'GIT_AUTO_COMMIT', False))
        if enabled and not self.is_running:
            self._rescheduled = asyncio.Event()
            self._task = self._loop.create_task(self._run(), name='git-auto-commit')
            logger.info("Git auto-commit started (every %ss)", interval_seconds(self._settings()))
        elif not enabled and self.is_running:
            self._task.cancel()
            self._task = None
            logger.info("Git auto-commit stopped")
        elif enabled and self._rescheduled is not None:
            self._rescheduled.set()

    async def _run(self) -> None:
        while True:
            try:
                interval = interval_seconds(self._settings())
            except Exception:
                logger.error("Git auto-commit: settings not readable, using 60s", exc_info=True)
                interval = 60
            try:
                await asyncio.wait_for(self._rescheduled.wait(), timeout=interval)
                # The interval changed: wait the new one from now
                self._rescheduled.clear()
                continue
            except asyncio.TimeoutError:
                pass
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.error("Git auto-commit tick failed", exc_info=True)

    # --- one tick ------------------------------------------------------------------

    async def run_once(self) -> Optional[Any]:
        """Commit and push the pending changes, if any: the push status, else None."""
        return await asyncio.to_thread(self.commit_pending)

    def commit_pending(self) -> Optional[Any]:
        if not getattr(self._settings(), 'GIT_AUTO_COMMIT', False):
            return None
        git = self._git_service()
        if git is None or not git.is_cloned:
            return None
        delivery = self._delivery_service()
        if delivery is not None and delivery.is_syncing:
            logger.info("Git auto-commit: a Sync All is running, skipped")
            return None
        lock = delivery.git_lock if delivery is not None else nullcontext()
        if hasattr(lock, 'acquire') and not lock.acquire(blocking=False):
            # A Sync All or a delivery is writing files: the next tick commits them
            logger.info("Git auto-commit: the working copy is being written, skipped")
            return None
        try:
            # A commit whose push failed earlier: sent again with this tick's changes
            git.requeue_unpushed_commits()
            status = git.get_status()
            if getattr(status, 'error_message', None):
                logger.warning("Git auto-commit: no status of the working copy: %s", status.error_message)
                return None
            paths: List[str] = [change.path for change in (status.changed_files or [])]
            if not paths:
                return None
            message = auto_commit_message(paths)
            result = git.commit_and_push(message)
            if not result.error_message:
                logger.info("%s", message)
            elif 'No changes to commit' not in result.error_message:
                # The changes stay pending, or in a commit the next tick takes back: retried
                logger.warning("Git auto-commit failed (%s): %s",
                               getattr(result, 'error_code', None) or 'error', result.error_message)
            return result
        finally:
            if hasattr(lock, 'release'):
                lock.release()


_worker: Optional[GitAutoCommitWorker] = None


def get_auto_commit_worker() -> GitAutoCommitWorker:
    global _worker
    if _worker is None:
        _worker = GitAutoCommitWorker()
    return _worker
