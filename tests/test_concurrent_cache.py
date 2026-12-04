from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

import pytest

import app


def test_parallel_requests_share_one_upstream_call(monkeypatch):
    monkeypatch.setenv("FC27_BRIDGE_COALESCE_REQUESTS", "1")
    started, release, joined = Event(), Event(), Event()
    calls = []

    def upstream():
        calls.append(True)
        started.set()
        assert release.wait(2)
        return {"ok": True}

    class ObservedFuture(app.Future):
        def result(self, timeout=None):
            joined.set()
            return super().result(timeout)

    with patch.object(app, "Future", ObservedFuture), ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(app.cached_result, "autopilot-concurrency", upstream)
        assert started.wait(2)
        second = pool.submit(app.cached_result, "autopilot-concurrency", upstream)
        assert joined.wait(2)
        release.set()
        assert first.result() == second.result()
    assert len(calls) == 1


def test_failed_flight_can_be_retried(monkeypatch):
    monkeypatch.setenv("FC27_BRIDGE_COALESCE_REQUESTS", "1")

    def fail():
        raise OSError("EA unavailable")

    with pytest.raises(OSError):
        app.cached_result("autopilot-retry", fail)
    assert app.cached_result("autopilot-retry", lambda: {"ok": True})["ok"]
