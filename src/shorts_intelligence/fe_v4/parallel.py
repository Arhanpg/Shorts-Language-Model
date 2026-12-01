"""Bounded parallel task scheduling for ShortsLM acquisition and preprocessing."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import TypeVar

T = TypeVar("T")
R = TypeVar("R")


def iter_parallel_results(
    items: Iterable[T],
    function: Callable[[T], R],
    *,
    max_workers: int = 4,
    stop_submitting: Callable[[], bool] | None = None,
) -> Iterator[tuple[T, R | None, Exception | None]]:
    """Yield each input once as its worker completes, keeping at most max_workers active.

    Worker exceptions are returned with their corresponding input and do not stop
    later work. Results are yielded in completion order, not input order. The
    executor is bounded: it never queues the entire input collection at once.
    """
    if max_workers < 1:
        raise ValueError("max_workers must be at least 1")

    iterator = iter(items)
    executor = ThreadPoolExecutor(
        max_workers=max_workers,
        thread_name_prefix="shortslm-download",
    )
    pending: dict[Future[R], T] = {}

    def submit_one() -> bool:
        if stop_submitting is not None and stop_submitting():
            return False
        try:
            item = next(iterator)
        except StopIteration:
            return False
        pending[executor.submit(function, item)] = item
        return True

    for _ in range(max_workers):
        if not submit_one():
            break

    try:
        while pending:
            done, _ = wait(tuple(pending), return_when=FIRST_COMPLETED)
            # Submit replacements before yielding to the slower feature-extraction
            # consumer so acquisition continues in the background.
            completed = []
            for future in done:
                item = pending.pop(future)
                completed.append((item, future))
                submit_one()

            for item, future in completed:
                try:
                    yield item, future.result(), None
                except Exception as exc:
                    yield item, None, exc
    finally:
        for future in pending:
            future.cancel()
        executor.shutdown(wait=True, cancel_futures=True)
