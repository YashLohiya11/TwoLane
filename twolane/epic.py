"""Helps Epic's launcher to install a game.

Epic fetches a whole game through one connection, and one connection can't be split. But a game comes in pieces of 1 MB,
and before Epic fetches a piece, it looks whether it is in the game's folder already. So we fetch pieces it will need soon
over the connections it leaves free, check them, and put them there. Epic checks them once more.

None of this is promised by Epic. So we first watch whether everything looks the way we know it, and whenever it doesn't,
we leave the game alone. Then Epic simply does everything itself.
"""
import glob
import hashlib
import http.client
import json
import os
import re
import shutil
import struct
import threading
import time
import zlib
from array import array
from bisect import bisect_right
from collections import Counter
from itertools import accumulate
from urllib.parse import urlsplit

from .pace import Meter
from .programs import EPIC
from .web import Busy, Problem, Session

HOME = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "com.epicgames.eglv2")

TEAM = 8                # pieces we fetch at the same time over one connection
IN_FLIGHT = 24          # pieces Epic fetches at the same time
REACTION = 10.0         # seconds a doubt has to last
TAKES = 4.0             # seconds to fetch a single piece, until we have measured it
LONG = 20.0             # and no longer than that, however slow it gets
SPARE = 2.0             # seconds a piece should be there before Epic gets to it
PAUSE = 1.0             # seconds between two looks at how far Epic is
FURTHER = 200           # files we look at after the last one that Epic has begun with. It keeps to an order...
EVERYWHERE = 30.0       # ...but every so many seconds, we look at all of them
BUSY_SPEED = 50e3       # bytes per second that Epic brings in itself. Below that it is probably paused...
STILL = 20.0            # ...and also if the game hasn't grown for so many seconds
PROOF = 20e6            # bytes we want to see arriving in the game before we join in
UNUSED = 50e6           # bytes of ours that Epic may pass by before we expect it to have used half of them
DOUBT = 200e6           # bytes that may be missing in the game, if Epic doesn't tell what it uses
READ_AGAIN = 5.0        # seconds until we look up again where the pieces come from, when nothing seems to come in
ENOUGH = 20             # pieces that may arrive damaged, or not be let into the folder, before we stop
PILE = 3000             # pieces that may wait in the folder
ROOM = 2e9              # bytes that stay free on the disk
KEEP = 15.0             # seconds until a piece that Epic has used is removed
BIG, HUGE = 1 << 20, 100e6      # Epic begins with the huge files, and does the small ones in between
BLOCK = 1 << 17


class Strange(Exception):
    """Something isn't the way we know it, so we leave this game alone. The words are meant for the user."""


# --- What Epic writes down ---

def current_job(home):
    """(folder, name, whether it is a new game) of what Epic is downloading, or None. A paused download counts too."""
    try:
        with open(os.path.join(home, "download", "queue.json"), encoding="utf-8") as file:
            job = next(job for job in json.load(file)["operations"] if job["state"] == "Active")
        return str(job["dir"]), str(job["app_id"]["appName"]), job["kind"] == "Install"
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        return None


def _log(home, last=None):
    """What Epic's launcher has written about itself since it opened, or only the last part."""
    logs = glob.glob(os.path.join(glob.escape(home), "logs", "EpicGamesLauncher*.log"))
    with open(max(logs, key=os.path.getmtime), "rb") as log:
        if last:
            log.seek(max(0, log.seek(0, os.SEEK_END) - last))
        return log.read()


def taken(home):
    """How many bytes Epic has taken from the folder of pieces since this download began or went on. None if it doesn't tell."""
    try:
        return int(re.findall(rb"\bspill_read_mb=(\d+)", _log(home, last=1 << 16))[-1]) * 1e6
    except (OSError, ValueError, IndexError):
        return None


def source(home):
    """(where the pieces of Epic's latest download are, the names of all servers that gave it pieces). None if we don't know."""
    try:
        words = _log(home)
        roots = re.findall(rb"\bfirst_cdn=(https?://[^\s\"?]+)", words)
        servers = [root.split(b"/")[2].split(b":")[0] for root in roots] + re.findall(rb"\bchunk CDN host (\S+) answered", words)
        return roots[-1].decode("ascii"), frozenset(server.decode("ascii").lower() for server in servers)
    except (OSError, ValueError, IndexError):
        return None, frozenset()


class _Reader:
    """Takes something apart, from front to back."""

    def __init__(self, raw):
        self.raw, self.at = raw, 0

    def take(self, form):
        found = struct.unpack_from("<" + form, self.raw, self.at)
        self.at += struct.calcsize("<" + form)
        return found if len(found) > 1 else found[0]

    def bytes(self, n):
        if self.at + n > len(self.raw):
            raise ValueError("cut off")
        self.at += n
        return self.raw[self.at - n:self.at]

    def numbers(self, kind, n):
        numbers = array(kind)
        numbers.frombytes(self.bytes(n * numbers.itemsize))
        return numbers

    def text(self):
        length = self.take("i")
        return self.bytes(-2 * length)[:-2].decode("utf-16-le") if length < 0 else self.bytes(length)[:-1].decode("latin-1")


class _File:
    __slots__ = "path", "optional", "pieces", "ends", "size", "at"

    def __init__(self, path, optional, pieces, lengths):
        self.path, self.optional, self.pieces, self.ends = path, optional, pieces, array("Q", accumulate(lengths))
        self.size, self.at = self.ends[-1] if self.ends else 0, 0       # at: how much of it is on the disk


class GameList:
    """Epic's list of the pieces and files of a game. A piece is a number here."""

    def __init__(self, raw):
        try:
            self._read(raw)
        except (struct.error, ValueError, KeyError, zlib.error) as error:
            raise Strange("Epic's list of its files looks unusual") from error

    def _read(self, raw):
        magic, start, _, length, sha, stored = struct.unpack_from("<4I20sB", raw)
        if magic != 0x44BEC00C or stored & ~1:              # 2 would mean encrypted
            raise ValueError("unknown kind of list")
        body = raw[start:start + length]
        body = zlib.decompress(body) if stored else body
        if hashlib.sha1(body).digest() != sha:
            raise ValueError("damaged")
        reader = _Reader(body)
        size, _, self._level = reader.take("IBI")
        reader.at = start = size                            # the rest of this part is about the game itself
        size, _, n = reader.take("IBI")
        self._guids, self._hashes, self._shas = reader.bytes(16 * n), reader.numbers("Q", n), reader.bytes(20 * n)
        self._groups, self.sizes, self.packed = reader.bytes(n), reader.numbers("I", n), reader.numbers("q", n)
        number = {self._guids[at:at + 16]: at // 16 for at in range(0, 16 * n, 16)}
        reader.at = start + size
        _, _, n = reader.take("IBI")
        paths = [reader.text() for _ in range(n)]
        for _ in range(n):
            reader.text()                                   # where a link leads to
        reader.bytes(21 * n)                                # checksums, and a few marks
        optional = [any([reader.text() for _ in range(reader.take("I"))]) for _ in range(n)]        # another language, for example
        self.files = []
        for path, only_for_some in zip(paths, optional):
            pieces, lengths = array("I"), []
            for size, guid, _, length in struct.iter_unpack("<I16s2I", reader.bytes(28 * reader.take("I"))):
                if size != 28:
                    raise ValueError("unknown kind of part")
                pieces.append(number[guid])
                lengths.append(length)
            path = path.replace("/", "\\")
            if ":" in path or {"", ".", ".."} & set(path.split("\\")):
                raise ValueError("a file outside the game")
            self.files.append(_File(path, only_for_some, pieces, lengths))

    def name(self, piece):
        return "%08X%08X%08X%08X" % struct.unpack_from("<4I", self._guids, 16 * piece)

    def path(self, piece):
        """Where a piece is, below the address of the game."""
        folder = "ChunksV4" if self._level >= 15 else "ChunksV3" if self._level >= 6 else "ChunksV2" if self._level >= 3 else "Chunks"
        return f"/{folder}/{self._groups[piece]:02d}/{self._hashes[piece]:016X}_{self.name(piece)}.chunk"

    def sha(self, piece):
        return self._shas[20 * piece:20 * piece + 20]


def unpack(raw, size, sha):
    """The contents of a piece, which is how Epic keeps it in the folder. None if it is damaged."""
    try:
        magic, _, start, length, stored = struct.unpack_from("<4I24xB", raw)
        if magic == 0xB1FE3AA2 and stored & ~1:
            raise Strange("the pieces of this game are locked")
        contents = raw[start:start + length]
        contents = zlib.decompressobj().decompress(contents, size + 1) if stored else contents
        if len(contents) == size and hashlib.sha1(contents).digest() == sha:
            return contents
    except (struct.error, zlib.error):
        pass
    return None


# --- One game ---

class Game:
    """A game that Epic is installing: how far it is, what comes next, and what we have brought."""

    def __init__(self, folder, app, before=None):
        """`before`: what we knew before a break. Raises an OSError while Epic is still preparing."""
        self.folder = folder
        self._disk = _long(folder)
        self._cache = os.path.join(self._disk, ".egstore", "chunk_cache")
        with open(os.path.join(self._cache, ".resume_manifest.build"), encoding="utf-8", errors="replace") as file:
            if file.readline().strip() != app:
                raise Strange("Epic's notes about it don't fit together")
        with open(os.path.join(self._cache, ".resume_manifest.bin"), "rb") as file:
            raw = file.read()
        self.list, self._mark = GameList(raw), hashlib.sha1(raw).digest()
        n, wanted = len(self.list.sizes), [file for file in self.list.files if not file.optional]
        self._todo = [                                      # each kind of file in the order that Epic keeps to
            sorted((file for file in wanted if file.size >= HUGE), key=lambda file: -file.size),
            [file for file in wanted if BIG < file.size < HUGE], [file for file in wanted if file.size <= BIG],
        ]
        self._folders = {}                                  # folder -> name of a file -> file, for those that aren't complete
        self._left = array("I", bytes(4 * n))               # in how many places a piece is still needed
        for file in self.list.files:
            self._folders.setdefault(os.path.dirname(file.path), {})[os.path.basename(file.path).lower()] = file
            for piece in file.pieces:
                self._left[piece] += 1
        self._seen = bytearray(n)                           # what Epic has written to some file already
        self._there = self._in_the_folder()                 # what is in the folder, or on the way because of us
        self._next, self._ahead = None, 0                   # goes through the pieces that we should fetch
        self._lock = threading.Lock()
        self.brought = {}                                   # our pieces in the folder -> since when Epic is done with them
        if before and (before.folder, before._mark) == (folder, self._mark):
            self.brought = {piece: None for piece in before.brought if piece in self._there}
        self.good = self.late = self.bad = self.kept_out = 0        # pieces that were in time, too late, damaged or not let in
        self.average = max(1, sum(self.list.packed) / max(1, n))
        self.came = self.helped = self._due = 0             # due: when to look everywhere again
        self.look()
        self.came = self.helped = 0                         # bytes that have arrived in the game since then, and those we brought

    def _in_the_folder(self):
        names = {self.list.name(piece) + ".chunk": piece for piece in range(len(self.list.sizes))}
        found = set()
        for name in os.listdir(self._cache):
            if name in names:
                found.add(names[name])
            elif name.removesuffix(".new") in names:        # ours, from a run that ended suddenly
                _remove(os.path.join(self._cache, name))
        return found

    def look(self, everywhere=False):
        """Looks how far Epic has come."""
        began = time.monotonic()
        if everywhere or began >= self._due:
            sizes = list(self._sizes())
            ended = time.monotonic()
            self._due = ended + max(EVERYWHERE, 100 * (ended - began))
        else:
            sizes = list(self._sizes_nearby())
        with self._lock:
            for file, size in sizes:
                size = min(size, file.size)
                for piece in file.pieces[bisect_right(file.ends, file.at):bisect_right(file.ends, size)]:
                    self._left[piece] -= 1
                    if not self._seen[piece]:
                        self._seen[piece] = 1
                        self.came += self.list.packed[piece]
                        self.helped += self.list.packed[piece] * (piece in self.brought)
                file.at = max(file.at, size)
                if file.at >= file.size:
                    del self._folders[os.path.dirname(file.path)][os.path.basename(file.path).lower()]
            self._todo = [[file for file in files if file.at < file.size] for files in self._todo]
            self._next = None

    def _sizes(self):
        """(file, size on the disk) for all files that weren't complete at the last look."""
        for folder, open_files in self._folders.items():
            if not open_files:
                continue
            try:
                with os.scandir(os.path.join(self._disk, folder)) as entries:
                    for entry in entries:
                        file = open_files.get(entry.name.lower())
                        if file:
                            size = entry.stat().st_size
                            if size < file.size:            # the folder only learns the size when a file is closed. So ask again
                                size = os.stat(entry.path).st_size
                            yield file, size
            except OSError:
                pass                                        # not there yet, or not any more

    def _sizes_nearby(self):
        """The same, but only for those that Epic may have got to since the last look."""
        for files in self._todo:
            further = FURTHER
            for file in files:
                if file.at:
                    further = FURTHER                       # Epic was here
                if further:
                    further -= 1
                    try:
                        size = os.stat(os.path.join(self._disk, file.path)).st_size
                    except OSError:
                        continue
                    if size > file.at:
                        further = FURTHER
                        yield file, size

    def take(self, ahead):
        """A piece that Epic will need after `ahead` others that it has to fetch itself. None if there is none."""
        with self._lock:
            if len(self.brought) >= PILE:
                return None
            if not self._next or ahead != self._ahead:
                self._next, self._ahead = self._far_enough(ahead), ahead
            piece = next(self._next, None)
            if piece is not None:
                self._there.add(piece)
            return piece

    def _far_enough(self, ahead):
        """When Epic goes from one kind of file to another, we don't know. So we keep the distance from wherever it may go on."""
        for files in self._todo:
            near = set()
            for file in files:
                if file.at:
                    near.clear()                            # Epic is here
                for piece in file.pieces[bisect_right(file.ends, file.at):]:
                    if self._seen[piece] or piece in self._there or piece in near:
                        continue
                    if len(near) < ahead:
                        near.add(piece)
                    else:
                        yield piece

    def release(self, piece):
        """We didn't manage to bring it, but another try is worth it."""
        with self._lock:
            self._there.discard(piece)
            self._next = None

    def put(self, piece, contents):
        """Puts a piece where Epic looks for it."""
        if self._seen[piece]:
            self.late += 1                                  # Epic was faster
            return
        path = self._path(piece)
        try:
            with open(path + ".new", "wb") as file:
                file.write(contents)
            os.replace(path + ".new", path)
        except OSError:
            _remove(path + ".new")
            self.kept_out += 1
            if self.kept_out > max(ENOUGH, self.good / 10):
                raise Strange("it can't write into the game's folder")
            raise
        with self._lock:
            self.brought[piece] = None
            self.good += 1

    def tidy(self):
        """Removes our pieces that no file needs any more. At the end, Epic removes the whole folder of pieces itself."""
        now = time.monotonic()
        with self._lock:
            brought = list(self.brought.items())
        for piece, since in brought:
            if self._left[piece]:
                continue
            if since is None:
                self.brought[piece] = now
            elif now - since >= KEEP and _remove(self._path(piece)):
                with self._lock:
                    del self.brought[piece]

    def room(self):
        """The bytes that will be free on the disk when everything is installed."""
        return shutil.disk_usage(self._disk).free - sum(file.size - file.at for files in self._todo for file in files)

    def _path(self, piece):
        return os.path.join(self._cache, self.list.name(piece) + ".chunk")


def _long(path):
    """The same path in the form that may have more than 260 characters."""
    path = os.path.abspath(path)
    return path if path.startswith("\\\\") else "\\\\?\\" + path


def _remove(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError:
        return False                                        # somebody is using it
    return True


# --- Helping ---

class Helper:
    """Watches Epic, and helps whenever it installs a new game. To be used once, the next one may go on from `before`."""

    def __init__(self, relay, home=None, before=None):
        self.trouble = ""               # why we can't help with the current download, in words for the user
        self.mistakes = []              # of ours, for the tests
        self._relay, self._home = relay, home or HOME
        self._quit = threading.Event()
        self._job = self._noted = None          # what Epic is doing, and what its notes said at the last look
        self._earlier = ""                      # the story of the last download
        self._refused = {}                      # what we don't help with -> why
        self._game = before and before._game
        self._links = frozenset()               # the connections that Epic leaves free
        self._ahead, self._pause, self._takes, self._measured = 0, PAUSE, TAKES, False
        self._teams, self._hang_ups, self._lock = Counter(), set(), threading.Lock()
        self._begin(None)

    def _begin(self, job):
        """Epic is doing something else now."""
        if self._job:
            self._earlier = self.story()
        self._job, self._links, self.trouble = job, frozenset(), self._refused.get(job, "")
        self._watching = self._joined = False   # whether we have looked at the game, and whether we help
        self._root, self._servers, self._read = None, frozenset(), -READ_AGAIN      # where the pieces are, and when we looked that up
        self._zero = self._epics = 0            # what Epic's own connections had brought before, and what they have brought for this game
        self._meter = Meter()                   # how fast that is
        self._grew = 0, 0.0                     # how much had arrived in the game when it last grew, and when that was
        self._taken = self._used = 0            # what Epic had taken from the folder at the last look, and since we joined in
        self._doubt = None                      # since when Epic doesn't seem to use what we bring

    def start(self):
        threading.Thread(target=self._watch, name="watches Epic", daemon=True).start()
        return self

    def stop(self):
        self._quit.set()
        self._links = frozenset()
        with self._lock:
            hang_ups = list(self._hang_ups)
        for hang_up in hang_ups:
            hang_up()

    def story(self):
        """What happened, for when something doesn't work."""
        if not self._job and self._earlier:
            return self._earlier
        game, state = self._game, f"not this time, {self.trouble}" if self.trouble else "joined in" if self._joined else "watching"
        if not game:
            return f"Helping Epic: {state}."
        return (
            f"Helping Epic with {game.folder}: {state}. Arrived in the game: {game.came / 1e6:.0f} MB. Epic itself brought "
            f"{self._epics / 1e6:.0f} MB, we brought {game.helped / 1e6:.0f} MB. From the folder Epic took "
            f"{'an unknown amount' if self._taken is None else f'{self._used / 1e6:.0f} MB'}. Our pieces: {game.good} in time, "
            f"{game.late} too late, {game.bad} damaged, {len(game.brought)} waiting in the folder."
        )

    def _watch(self):
        while not self._quit.is_set():
            began = time.monotonic()
            try:
                self._look()
            except Strange as why:
                self._refuse(self._job, str(why))
            except OSError:
                self._links = frozenset()                   # files come and go. We look again soon
            except Exception as error:
                self._stumble(self._job, error)
            self._pause = max(PAUSE, 5 * (time.monotonic() - began))        # looking at many files takes a while
            self._quit.wait(self._pause)
        self._links = frozenset()

    def _refuse(self, job, why):
        """For good. A second try after a break would cost mobile data again."""
        self._refused[job] = why
        if job == self._job:
            self._links, self.trouble = frozenset(), why

    def _stumble(self, job, mistake):
        self.mistakes.append(mistake)
        self._refuse(job, f"something unexpected happened ({type(mistake).__name__}: {mistake})")

    def _look(self):
        before, self._noted = self._noted, current_job(self._home)
        if self._noted != self._job and self._noted == before:          # only what we see twice. Epic may just be writing it down
            self._begin(self._noted)
        if self._job and self._job not in self._refused:
            self._help(time.monotonic(), *self._job)
        elif self._game and self._game.brought:
            self._game.look()                               # only to tidy up behind us
            self._game.tidy()

    def _count(self, now):
        """Adds up what Epic fetches itself, and returns the connections it leaves free meanwhile."""
        if self._meter.speed() < BUSY_SPEED and now - self._read >= READ_AGAIN:
            before, self._read = self._servers, now
            self._root, self._servers = source(self._home)
            if self._servers != before:                     # they may have brought something else earlier
                self._zero = self._relay.leaves_free(EPIC.file, self._servers)[0] - self._epics
        brought, free = self._relay.leaves_free(EPIC.file, self._servers)
        self._epics = brought - self._zero
        self._meter.add(now, self._epics)
        return free

    def _help(self, now, folder, app, new):
        if not new:
            raise Strange("it is an update, not a new game")
        if not self._watching:
            self._game = Game(folder, app, self._game)
            self._watching, self._grew = True, (0, now)
        game, free = self._game, self._count(now)
        speed, epics = self._meter.speed(), self._epics
        game.look()
        game.tidy()
        if game.came > self._grew[0]:
            self._grew = game.came, now
        if not self._joined:
            if game.came < max(PROOF, 0.3 * epics):
                if epics > 5 * PROOF + REACTION * speed:
                    raise Strange("it can't see how far Epic is")
                return
            self._joined, self._taken = True, taken(self._home)
        missing = max(0, 0.99 * epics - (game.came - game.helped))      # what Epic has fetched, but hasn't written yet
        downloading = speed >= BUSY_SPEED and now - self._grew[1] < STILL
        if not downloading or not self._seems_wrong(game, missing - REACTION * speed):
            self._doubt = None
        elif self._doubt is None:
            self._doubt = now
        elif now - self._doubt > REACTION:
            raise Strange("Epic doesn't seem to use what it brings")
        self.trouble = "Epic's notes don't say where it comes from" if not self._root else "there is too little room on the disk" if game.room() < ROOM else ""
        self._ahead = self._distance(speed, missing)
        self._links = frozenset(free) if downloading and not self.trouble and self._doubt is None else frozenset()
        for link in self._links:
            with self._lock:
                absent = (TEAM if self._measured else 1) - self._teams[link]
                self._teams[link] += absent
            for _ in range(absent):
                threading.Thread(target=self._work, args=(self._job, game, self._root, link), name="helps Epic", daemon=True).start()

    def _distance(self, speed, missing):
        """How many pieces we leave to Epic before ours: what it is working on, and what it can fetch until ours are there."""
        average = self._game.average
        return max(IN_FLIGHT, missing / average) + speed * (self._pause + 2 * self._takes + SPARE) / average

    def _took(self, seconds):
        """Goes up at once, but down slowly. The first one came alone, together with others it takes longer."""
        seconds, self._measured = min(seconds if self._measured else TEAM * seconds, LONG), True
        self._takes = max(seconds, self._takes + (seconds - self._takes) / 5)

    def _seems_wrong(self, game, missing):
        """Whether it looks as if Epic fetched what we brought once more."""
        before, now = self._taken, taken(self._home)
        if None not in (before, now):
            self._used += now - before if now >= before else now        # after a break, Epic starts counting again
        self._taken = before if now is None else now
        if self._taken is None:                                         # it has never told
            return missing > DOUBT + game.helped / 2
        return game.helped > UNUSED and self._used < game.helped / 2

    # --- In the threads that fetch ---

    def _work(self, job, game, root, link):
        """Brings one piece after the other over one connection."""
        session, line, cut = Session(link.ip), None, threading.Event()

        def hang_up():
            cut.set()
            session.abort()

        try:
            with self._lock:
                self._hang_ups.add(hang_up)
            line = self._relay.join(EPIC.file, urlsplit(root).hostname, link, hang_up)
            failed = 0
            while line and link in self._links and game is self._game and not cut.is_set():
                piece, began = game.take(self._ahead), time.monotonic()
                if piece is None:
                    cut.wait(0.2)
                    continue
                try:
                    contents = self._fetch(session, line, root, game, piece)
                    if contents:
                        game.put(piece, contents)
                        self._took(time.monotonic() - began)
                    failed = 0
                except (OSError, http.client.HTTPException, Busy) as problem:
                    game.release(piece)
                    session.close()
                    failed += 1
                    cut.wait(max(min(2 ** failed / 4, 30), getattr(problem, "wait", 0)))
        except (Strange, Problem) as why:
            self._refuse(job, str(why))
        except OSError:
            pass                                            # the relay has stopped
        except Exception as error:
            self._stumble(job, error)
        finally:
            session.close()
            if line:
                line.leave()
            with self._lock:
                self._hang_ups.discard(hang_up)
                self._teams[link] -= 1

    def _fetch(self, session, line, root, game, piece):
        """The contents of a piece. None if there is something wrong with it, then Epic has to see to it."""
        line.sent(400)                                      # about as long as a question is
        answer, _ = session.get(root + game.list.path(piece))
        if answer.status in (429, 503):
            raise Busy(5)
        if answer.status >= 500:
            raise OSError(f"error {answer.status}")
        raw = bytearray()
        while part := answer.read1(BLOCK):
            raw += part
            line.received(len(part))
        contents = None
        if answer.status == 200:
            if len(raw) < game.list.packed[piece]:
                raise OSError("cut off")
            contents = unpack(raw, game.list.sizes[piece], game.list.sha(piece))
        elif not game.good:
            raise Strange("Epic keeps the pieces of this game to itself")
        if not contents:
            game.bad += 1
            if game.bad > max(ENOUGH, game.good / 10):
                raise Strange("its pieces arrive damaged")
        return contents
