"""Cancellation must not outlive the synchronous work that owns request resources."""
import asyncio
import threading

import pytest

from src.common.async_work import run_request_worker


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True])
async def test_repeated_cancellation_waits_for_worker_and_observes_its_error(fail):
    entered, release, ended = threading.Event(), threading.Event(), threading.Event()

    def work():
        entered.set()
        try:
            assert release.wait(5)
            if fail:
                raise RuntimeError("controlled worker failure")
            return 42
        finally:
            ended.set()

    task = asyncio.create_task(run_request_worker(work))
    watchdog = threading.Timer(3, release.set)
    watchdog.start()
    try:
        while not entered.is_set():
            assert not task.done()
            await asyncio.sleep(.001)
        for _ in range(2):
            task.cancel()
            await asyncio.sleep(.01)
            assert not task.done()
            assert not ended.is_set()
            assert not release.is_set()
    finally:
        release.set()
        result = (await asyncio.gather(task, return_exceptions=True))[0]
        watchdog.cancel()
        watchdog.join()
    assert isinstance(result, asyncio.CancelledError)
    assert ended.is_set()


@pytest.mark.asyncio
async def test_cancellation_before_worker_token_does_not_execute_queued_function():
    import anyio
    limiter = anyio.to_thread.current_default_thread_limiter()
    previous = limiter.total_tokens
    limiter.total_tokens = 1
    entered, release, called = threading.Event(), threading.Event(), threading.Event()
    def occupy():
        entered.set()
        assert release.wait(5)
    blocker = asyncio.create_task(run_request_worker(occupy))
    queued = None
    watchdog = threading.Timer(3, release.set)
    watchdog.start()
    try:
        while not entered.is_set():
            await asyncio.sleep(.001)
        queued = asyncio.create_task(run_request_worker(called.set))
        await asyncio.sleep(.01)
        queued.cancel()
        result = (await asyncio.gather(queued, return_exceptions=True))[0]
        assert isinstance(result, asyncio.CancelledError)
        assert not release.is_set()
        assert not called.is_set()
    finally:
        release.set()
        await blocker
        if queued is not None:
            await asyncio.gather(queued, return_exceptions=True)
        limiter.total_tokens = previous
        watchdog.cancel()
        watchdog.join()
    assert not called.is_set()
