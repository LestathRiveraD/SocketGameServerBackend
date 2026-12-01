from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.config import Config  # noqa: E402

SECRET = "test-secret-" + "x" * 40


@pytest.fixture
def config() -> Config:
    return Config(
        host="127.0.0.1",
        port=0,
        jwt_secret=SECRET,
        allow_dev_login=True,
        room_empty_ttl_s=300,
    )


class FakeHandle:
    def __init__(self, delay: float, callback) -> None:
        self.delay = delay
        self.callback = callback
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class FakeScheduler:
    """Stands in for loop.call_later so cleanup timers can be fired by hand."""

    def __init__(self) -> None:
        self.handles: list[FakeHandle] = []

    def __call__(self, delay: float, callback) -> FakeHandle:
        handle = FakeHandle(delay, callback)
        self.handles.append(handle)
        return handle

    def fire_all(self) -> None:
        for handle in list(self.handles):
            if not handle.cancelled:
                handle.callback()

    @property
    def pending(self) -> list[FakeHandle]:
        return [h for h in self.handles if not h.cancelled]


class TimedHandle(FakeHandle):
    def __init__(self, due_ms: float, callback) -> None:
        super().__init__(due_ms, callback)
        self.due_ms = due_ms


class FakeTime:
    """A clock plus scheduler in one: `advance(ms)` fires every due timer in time order, so a
    test can play a whole match (3 min phases, 30 s turns...) instantly."""

    def __init__(self, start_ms: int = 1_800_000_000_000) -> None:
        self.now = start_ms
        self.handles: list[TimedHandle] = []

    def clock(self) -> int:
        return int(self.now)

    def __call__(self, delay_s: float, callback) -> TimedHandle:
        handle = TimedHandle(self.now + delay_s * 1000, callback)
        self.handles.append(handle)
        return handle

    def advance(self, ms: float) -> None:
        target = self.now + ms
        while True:
            due = [h for h in self.handles if not h.cancelled and h.due_ms <= target]
            if not due:
                break
            h = min(due, key=lambda x: x.due_ms)
            h.cancelled = True  # one-shot
            self.now = max(self.now, h.due_ms)
            h.callback()
        self.now = target
