"""Keeps track of which bytes of the file are still needed and who is fetching them."""
import threading
import time

BLOCK = 64 * 1024
SILENT = 4.0          # seconds without data before another connection takes a piece over
START_COST = 0.3      # rough seconds before a new request starts delivering


class Piece:
    """A stretch of the file that one worker is fetching.

    pos is how far the worker has claimed, written is how far it has reached the disk.
    """
    __slots__ = ("start", "pos", "written", "end", "owner", "expected", "began", "last")

    def __init__(self, start, end, owner, expected, now):
        self.start = self.pos = self.written = start
        self.end = end
        self.owner = owner
        self.expected = max(expected, 1)      # bytes per second we think it will do
        self.began = self.last = now

    @property
    def left(self):
        return self.end - self.pos

    def speed(self, now):
        if now - self.last > SILENT:
            return 0
        if now - self.began < 1.5:            # too early to judge
            return self.expected
        return (self.pos - self.start) / (now - self.began)


class PieceMap:
    def __init__(self, size, needed=None, clock=time.monotonic):
        self.size = size
        self._free = [list(gap) for gap in needed] if needed is not None else [[0, size]] * (size > 0)
        self._active = []
        self._lock = threading.Lock()
        self._clock = clock

    def take(self, owner, want, speed, limit=None):
        """The next stretch nobody is fetching yet, about `want` bytes and never more than `limit`."""
        with self._lock:
            if not self._free:
                return None
            start, stop = self._free[0]
            end = min(stop, start + max(int(want), 1))
            if stop - end < BLOCK:
                end = stop
            if limit is not None:
                end = min(end, start + limit)
            if end == stop:
                self._free.pop(0)
            else:
                self._free[0] = [end, stop]
            return self._begin(start, end, owner, speed)

    def steal(self, owner, speed, limit=None):
        """Nothing is free any more: take over part of the piece that would finish last."""
        with self._lock:
            now = self._clock()
            slowest, longest = None, 0
            for piece in self._active:
                pace = piece.speed(now)
                alone = piece.left / pace if pace else float("inf")
                if piece.left > 0 and alone > longest:
                    slowest, longest = piece, alone
            if slowest is None:
                return None
            pace = slowest.speed(now)
            together = slowest.left / (pace + speed) + START_COST
            if longest - together < START_COST:
                return None
            cut = slowest.pos + int(slowest.left * pace / (pace + speed))
            if limit is not None:
                cut = max(cut, slowest.end - limit)
            if cut >= slowest.end:
                return None
            end, slowest.end = slowest.end, cut
            return self._begin(cut, end, owner, speed)

    def _begin(self, start, end, owner, speed):
        piece = Piece(start, end, owner, speed, self._clock())
        self._active.append(piece)
        return piece

    def claim(self, piece, n):
        """n bytes arrived for this piece. Returns how many of them are still its to write."""
        with self._lock:
            n = max(0, min(n, piece.end - piece.pos))
            piece.pos += n
            piece.last = self._clock()
            return n

    def wrote(self, piece, n):
        with self._lock:
            piece.written += n

    def release(self, piece):
        """The worker stopped. Whatever it did not write is free again."""
        with self._lock:
            self._active.remove(piece)
            if piece.written < piece.end:
                self._free = _joined(self._free + [[piece.written, piece.end]])

    def abandon(self, owner):
        """This owner is gone: free its pieces now instead of when its workers notice."""
        with self._lock:
            for piece in self._active:
                if piece.owner == owner and piece.left > 0:
                    self._free = _joined(self._free + [[piece.pos, piece.end]])
                    piece.end = piece.pos

    def needed(self):
        """Stretches that are not safely in the file yet."""
        with self._lock:
            return self._needed()

    def _needed(self):
        return _joined(self._free + [[p.written, p.end] for p in self._active if p.written < p.end])

    def done(self):
        with self._lock:
            return self.size - sum(end - start for start, end in self._needed())

    def finished(self):
        with self._lock:
            return not self._free and all(p.written >= p.end for p in self._active)

    def outstanding(self, owner):
        """Bytes this owner has asked for and not received."""
        with self._lock:
            return sum(p.left for p in self._active if p.owner == owner)


def _joined(gaps):
    joined = []
    for start, end in sorted(gaps):
        if joined and start <= joined[-1][1]:
            joined[-1][1] = max(joined[-1][1], end)
        else:
            joined.append([start, end])
    return joined
