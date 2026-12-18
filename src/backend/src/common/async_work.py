"""Offload request work without tearing down its dependencies before it finishes."""
import asyncio
from concurrent.futures import Future, CancelledError as WorkerCancelledError
from typing import Any, Callable, TypeVar

import anyio
from starlette.concurrency import run_in_threadpool

T = TypeVar("T")


async def run_request_worker(func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Keep a cancelled request's DB sessions/leases alive until its worker ends.

    Cancelling an asyncio task cannot stop synchronous SQL or SDK work. Shield
    that work, wait without blocking the loop, then propagate the cancellation.
    """
    started: Future[None] = Future()

    def invoke() -> T:
        # Atomically choose between cancelling queued work and starting it.
        if not started.set_running_or_notify_cancel():
            raise WorkerCancelledError()
        try:
            return func(*args, **kwargs)
        finally:
            started.set_result(None)

    worker = asyncio.create_task(run_in_threadpool(invoke))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        if started.cancel():
            worker.cancel()  # No function/session started; remove the queued job.
        with anyio.CancelScope(shield=True):
            while not worker.done():
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
        if not worker.cancelled():
            worker.exception()  # Observe an error even when the caller cancelled.
        raise
