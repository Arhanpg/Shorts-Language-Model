from __future__ import annotations

import threading
import time

from shorts_intelligence.fe_v4.parallel import iter_parallel_results


def test_parallel_results_process_every_item_once_with_bounded_workers():
    lock = threading.Lock()
    active = 0
    maximum_active = 0
    calls: list[int] = []

    def work(item: int) -> int:
        nonlocal active, maximum_active
        with lock:
            active += 1
            maximum_active = max(maximum_active, active)
            calls.append(item)
        time.sleep(0.03)
        with lock:
            active -= 1
        return item * 10

    results = list(iter_parallel_results(range(24), work, max_workers=4))
    observed_items = [item for item, _result, _error in results]

    assert sorted(calls) == list(range(24))
    assert sorted(observed_items) == list(range(24))
    assert len(set(observed_items)) == 24
    assert all(error is None for _item, _result, error in results)
    assert all(result == item * 10 for item, result, _error in results)
    assert 1 < maximum_active <= 4


def test_parallel_results_reports_item_errors_and_continues():
    def work(item: int) -> int:
        if item == 2:
            raise ValueError("bad item")
        return item + 1

    results = list(iter_parallel_results(range(6), work, max_workers=4))
    by_item = {item: (result, error) for item, result, error in results}

    assert set(by_item) == set(range(6))
    assert isinstance(by_item[2][1], ValueError)
    assert by_item[2][0] is None
    for item in (0, 1, 3, 4, 5):
        assert by_item[item] == (item + 1, None)


def test_parallel_results_stops_scheduling_but_drains_assigned_work():
    stop_checks = 0
    calls: list[int] = []

    def stop_submitting() -> bool:
        nonlocal stop_checks
        stop_checks += 1
        return stop_checks > 3

    def work(item: int) -> int:
        calls.append(item)
        time.sleep(0.01)
        return item

    results = list(iter_parallel_results(
        range(20),
        work,
        max_workers=4,
        stop_submitting=stop_submitting,
    ))

    assert sorted(calls) == [0, 1, 2]
    assert sorted(item for item, _value, _error in results) == [0, 1, 2]
    assert all(error is None for _item, _value, error in results)
