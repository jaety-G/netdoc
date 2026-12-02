"""시계. 실제 시계, 빠르게 흐르는 시뮬레이션 시계(화면 시연), 테스트용 시계(잠들면 바로 시간이 흐름)."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta


class RealClock:
    speed = 1.0

    def now(self) -> datetime:
        return datetime.now()

    def sleep(self, sec: float, cancel: threading.Event | None = None) -> bool:
        """sec초 기다림. 취소되면 True"""
        if cancel is None:
            time.sleep(max(0.0, sec))
            return False
        return cancel.wait(max(0.0, sec))


class SimClock(RealClock):
    """speed배로 흐르는 시계 (speed=30이면 실제 2초가 1분). 시뮬레이션 시연용"""

    def __init__(self, speed: float = 30.0, start: datetime | None = None):
        self._lock = threading.Lock()
        self._speed = max(0.01, float(speed))
        self._t0 = time.monotonic()
        self._start = start or datetime.now()

    @property
    def speed(self) -> float:
        with self._lock:
            return self._speed

    @speed.setter
    def speed(self, value: float) -> None:
        v = max(0.01, float(value))
        with self._lock:
            now_mono = time.monotonic()
            self._start = self._start + timedelta(seconds=(now_mono - self._t0) * self._speed)
            self._t0 = now_mono
            self._speed = v

    def now(self) -> datetime:
        with self._lock:
            return self._start + timedelta(seconds=(time.monotonic() - self._t0) * self._speed)

    def sleep(self, sec: float, cancel: threading.Event | None = None) -> bool:
        return super().sleep(sec / self.speed, cancel)


class FakeClock:
    """테스트용: sleep하면 기다리지 않고 시간만 앞으로. 여러 작업 스레드가 함께 써도 되게 잠금"""
    speed = 1.0

    def __init__(self, start: datetime | None = None, real_pause: float = 0.0):
        self.t = start or datetime(2026, 11, 17, 9, 0, 0)
        self._lock = threading.Lock()
        self.real_pause = real_pause

    def now(self) -> datetime:
        with self._lock:
            return self.t

    def advance(self, sec: float) -> None:
        with self._lock:
            self.t += timedelta(seconds=sec)

    def sleep(self, sec: float, cancel: threading.Event | None = None) -> bool:
        if cancel is not None and cancel.is_set():
            return True
        self.advance(sec)
        if self.real_pause:
            time.sleep(self.real_pause)
        return bool(cancel is not None and cancel.is_set())
