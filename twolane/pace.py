"""Measures speed, and decides when the phone is not worth its mobile data."""
from collections import deque


class Meter:
    """Speed over the last few seconds, from a running total."""

    def __init__(self, window=3.0):
        self.window = window
        self._points = deque()

    def add(self, now, total):
        self._points.append((now, total))
        while len(self._points) > 2 and self._points[1][0] <= now - self.window:
            self._points.popleft()

    def speed(self):
        """Bytes per second."""
        if len(self._points) < 2:
            return 0.0
        (began, first), (ended, last) = self._points[0], self._points[-1]
        return (last - first) / (ended - began) if ended > began else 0.0


class PhoneRest:
    """Rests the phone while it adds almost nothing, and gives it another chance now and then."""
    SHARE = 0.10          # rest below this part of what the other connections do
    SETTLE = 8.0          # seconds to get going before being judged
    TRY_AGAIN = 30.0

    def __init__(self):
        self.resting = False
        self._since = None
        self._last_speed = 0.0

    def update(self, now, phone, others):
        """Takes both speeds, returns True while the phone should rest."""
        if self._since is None:
            self._since = now
        waited = now - self._since
        if self.resting:
            if not others or waited >= self.TRY_AGAIN or self._last_speed >= self.SHARE * others:
                self.resting, self._since = False, now
        elif waited >= self.SETTLE and phone < self.SHARE * others:
            self.resting, self._since, self._last_speed = True, now, phone
        return self.resting
