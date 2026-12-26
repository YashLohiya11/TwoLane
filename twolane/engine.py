"""Downloads one file over several internet connections at once and puts it back together."""
import ctypes
import errno
import http.client
import http.cookiejar
import json
import os
import shutil
import ssl
import threading
import time
from dataclasses import dataclass, replace

from . import NAME, links, web, words
from .pace import Meter, PhoneRest
from .pieces import BLOCK, PieceMap
from .web import Problem

WORKERS = 6                      # connections to the site, per internet connection
PIECE_SECONDS = 4                # how long fetching one piece should take
SMALLEST_PIECE, LARGEST_PIECE = 4 * BLOCK, 256 * BLOCK
DATA_OVERHEAD = 1.05             # mobile data used per byte of file, because of packet headers
OVER_LIMIT = WORKERS * BLOCK      # how far past the data limit a phone may run before it is cut off
TRIAL = 2 * 1024 * 1024          # most to fetch when only trying out how fast a connection is
SPARE_ROOM = 50 * 1024 * 1024
SAVE_EVERY = 3
LOOK_AGAIN = 5                   # seconds before checking again whether a connection can reach the site
LOOK_AGAIN_REFUSED = 60          # the same, when the site itself said no
QUIET = 5                        # seconds without data before saying so
_NETWORK = (OSError, http.client.HTTPException)

_NO_INTERNET = "No internet connection. Turn on WiFi, or plug in your phone and turn on USB tethering."
_CONNECTION_GONE = "The internet connection is gone. The download carries on when it comes back."
_AT_LIMIT = "The phone reached your data limit. Raise the limit or turn on WiFi to carry on."
_WEB_PAGE = (
    "This link opens a web page, not a file. Start the download in your browser, press Ctrl+J, "
    "right-click the download there and copy its link. Then cancel it in the browser, and paste the link here."
)
_KEPT = " What you have so far is kept, and a fresh link carries on from there."
_REPLACED = (
    "This link now gives a different file than when you started, so the rest can't be added. "
    "Download it again to get the new one."
)
_OVER_LIMIT = (
    "This site can't send files in parts, and the rest may not fit in your phone data limit. "
    "Raise the limit or turn on WiFi."
)
_UNCHECKED = f"The site didn't say how big the file is, so {NAME} can't check that it's complete."
_OUT_OF_REACH = "Can't reach the site"
_BUSY = "The site is busy right now"
_NOT_SECURE = "Can't make a secure connection. Log in to this network first, and check this computer's date"


class _Stopped(Exception):
    """The user paused or cancelled."""


class _Crew:
    """The workers of one lane. Replaced as a whole when the lane starts over."""

    def __init__(self):
        self.stop = threading.Event()
        self.sessions = []
        self.staffed = False
        self.busy = 0
        self.allowed = WORKERS          # fewer when the site refuses more
        self.refusals = 0

    def dismiss(self):
        self.stop.set()
        for session in list(self.sessions):
            session.abort()


class _Lane:
    """One internet connection while a download is running.

    state: checking, checked, on, resting, limit, trouble or offline
    """

    def __init__(self, link):
        self.link = link
        self.crew = _Crew()
        self.state, self.note = "checking", ""
        self.found = None               # what the site says over this connection
        self.answered = False           # did the site itself say no, or was it out of reach?
        self.url, self.edition = None, 0
        self.retry_at = 0
        self.data_seen = 0              # when data last came in
        self.received = 0               # everything that came in, for the data limit
        self.saved = 0                  # what ended up in the file
        self.counting = threading.Lock()
        self.renewing = threading.Lock()
        self.meter = Meter()
        self.rest = PhoneRest()
        self.jar = http.cookiejar.CookieJar()

    @property
    def is_phone(self):
        return self.link.kind == "phone"


@dataclass(frozen=True)
class LaneView:
    label: str
    kind: str
    state: str
    note: str
    speed: float                # bytes per second


@dataclass(frozen=True)
class View:
    """Everything a window needs to show, at one moment."""
    state: str                  # checking, downloading, waiting, paused, done, failed or cancelled
    message: str
    name: str
    size: int | None
    done: int
    speed: float
    seconds_left: float | None
    lanes: tuple
    saved: dict                 # bytes in the file, per kind of connection
    phone_data: int             # mobile data used, about
    can_resume: bool
    part: str | None            # the unfinished file
    average: float              # bytes per second over the whole run, once it is done


class Download:
    """One download, from link to finished file.

    It runs once. To resume, make a new one for the same folder: it finds the unfinished file by itself.
    """

    def __init__(self, url, folder, phone_limit=None, scan=links.scan):
        self.url = web.clean_url(url)
        self.folder = folder
        self.phone_limit = phone_limit          # bytes of mobile data or None, may change while running
        self.state, self.message = "checking", "Checking the link…"
        self.path = None                        # the finished file
        self._scan = scan
        self._found = None
        self._pieces = None
        self._file = None
        self._part = None
        self._whole = 0                         # bytes so far when the file comes in one go
        self._problem = None
        self._lanes = {}
        self._done_earlier = 0                  # from before a pause
        self._saved_earlier = {}
        self._phone_earlier = 0
        self._average = 0.0
        self._lock = threading.RLock()          # lanes, and what we know about the file
        self._handing_out = threading.Lock()
        self._writing = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._ending = "paused"
        self._overall = Meter(window=12)
        self._data_seen = 0
        self._thread = threading.Thread(target=self._run, daemon=True)

    # --- For the window ---

    def start(self):
        self._thread.start()
        return self

    def pause(self):
        self._end("paused")

    def cancel(self):
        """Stops, and deletes the unfinished file."""
        self._end("cancelled")
        if self.state in ("paused", "failed"):
            self._remove_part()
            self._say("cancelled", "")

    def wait(self, seconds=None):
        self._thread.join(seconds)

    def view(self):
        with self._lock:
            lanes = list(self._lanes.values())
        running = self.state in ("downloading", "waiting")
        size = self._found.size if self._found else None
        done = self._pieces.done() if self._pieces else self._whole
        speeds = [lane.meter.speed() if running else 0.0 for lane in lanes]
        average = self._overall.speed()
        saved = dict(self._saved_earlier)
        for lane in lanes:
            saved[lane.link.kind] = saved.get(lane.link.kind, 0) + lane.saved
        return View(
            state=self.state,
            message=self.message,
            name=self._found.name if self._found else "",
            size=size,
            done=done,
            speed=sum(speeds),
            seconds_left=(size - done) / average if running and size is not None and average else None,
            lanes=tuple(
                LaneView(lane.link.label, lane.link.kind, lane.state, lane.note, speed)
                for lane, speed in zip(lanes, speeds)
            ),
            saved=saved,
            phone_data=int(self._phone_received() * DATA_OVERHEAD),
            can_resume=self._pieces is not None,
            part=self._part,
            average=self._average,
        )

    # --- The course of a download. All of this runs in one background thread. ---

    def _end(self, state):
        self._ending = state
        self._stop.set()
        self._wake.set()

    def _say(self, state, message):
        self.state, self.message = state, message

    def _nap(self, seconds):
        """Waits, unless something needs attention sooner."""
        self._wake.wait(seconds)
        self._wake.clear()
        if self._stop.is_set():
            raise _Stopped

    def _run(self):
        _keep_awake(True)
        try:
            if not os.path.isdir(self.folder):
                raise Problem(f"The folder {self.folder} doesn't exist. Choose another one.")
            found = self._find_file()
            began = time.monotonic()
            if found.splits:
                self._fetch_in_pieces(found)
            else:
                self._fetch_whole(found)
            fetched = self.view().done - self._done_earlier
            self._average = fetched / max(time.monotonic() - began, 0.001)
            self._finish()
            outcome = "done", "" if found.size is not None else _UNCHECKED
        except _Stopped:
            outcome = self._ending, ""
        except Problem as problem:
            outcome = "failed", str(problem)
        except Exception as error:
            outcome = "failed", f"Something unexpected went wrong ({type(error).__name__}: {error})."
        finally:
            self._dismiss_everyone()
            _keep_awake(False)
        if outcome[0] == "cancelled":
            self._remove_part()
        self._say(*outcome)

    def _dismiss_everyone(self):
        with self._lock:
            for lane in self._lanes.values():
                lane.crew.dismiss()

    # --- Connections ---

    def _update_lanes(self):
        """Notices connections that appeared, disappeared or changed."""
        try:
            now_on = {link.id: link for link in self._scan()}
        except OSError:
            return
        with self._lock:
            for id, lane in self._lanes.items():
                link = now_on.get(id)
                if link is None:
                    if lane.state != "offline":
                        self._drop(lane)
                        lane.state, lane.note = "offline", "Disconnected"
                elif (
                    link.ip != lane.link.ip or lane.state == "offline"
                    or (lane.state == "trouble" and time.monotonic() >= lane.retry_at)
                ):
                    self._drop(lane)
                    self._check(lane, link)
            for id, link in now_on.items():
                if id not in self._lanes:
                    self._lanes[id] = _Lane(link)
                    self._check(self._lanes[id], link)

    def _drop(self, lane):
        lane.crew.dismiss()
        if self._pieces:
            self._pieces.abandon(lane)

    def _check(self, lane, link):
        """Asks the site about the file over this connection, in the background."""
        if lane.state == "offline":
            lane.note = ""
        lane.link, lane.crew = link, _Crew()
        lane.state, lane.found = "checking", None
        threading.Thread(target=self._look, args=(lane, lane.crew), daemon=True).start()

    def _ask(self, lane):
        """(what the site says about the file, or else why not in words, whether it was the site itself that said so)."""
        try:
            return web.probe(lane.link.ip, self.url, lane.jar), "", True
        except Problem as problem:
            return None, str(problem), True
        except web.Busy:
            return None, _BUSY, False
        except ssl.SSLCertVerificationError:
            return None, _NOT_SECURE, False
        except _NETWORK:
            return None, _OUT_OF_REACH, False

    def _look(self, lane, crew):
        found, note, answered = self._ask(lane)
        with self._lock:
            if lane.crew is not crew or crew.stop.is_set():
                return
            lane.found, lane.note, lane.answered, lane.state = found, note, answered, "checked"
            if self._found:
                self._settle(lane)
        self._wake.set()

    def _settle(self, lane):
        """Lets a checked connection join, if it gets the very same file."""
        if lane.found and web.same_file(self._found, lane.found):
            lane.url, lane.edition = lane.found.url, lane.edition + 1
            lane.state, lane.note, lane.data_seen = "on", "", time.monotonic()
            return
        if lane.found and lane.found.is_page:
            lane.note, lane.answered = "Shows a web page instead. Log in to this network first", False
        elif lane.found:
            lane.note, lane.answered = "Gets a different file, so it isn't used", True
        self._set_aside(lane)

    def _set_aside(self, lane):
        wait = LOOK_AGAIN_REFUSED if lane.answered else LOOK_AGAIN
        lane.state, lane.retry_at = "trouble", time.monotonic() + wait

    def _online(self):
        with self._lock:
            return [lane for lane in self._lanes.values() if lane.state != "offline"]

    def _find_file(self):
        """Checks the link over every connection. Returns as soon as one gives a good answer."""
        failures = 0
        while True:
            self._update_lanes()
            if not self._online():
                self._say("waiting", _NO_INTERNET)
                self._nap(1)
                continue
            self._say("checking", "Checking the link…")
            best = self._best_answer()
            if best and best.is_page:
                raise Problem(_WEB_PAGE)
            if best:
                with self._lock:
                    self._found = best
                    for lane in self._lanes.values():
                        if lane.state == "checked":
                            self._settle(lane)
                return best
            for lane in self._online():
                if lane.answered:
                    raise Problem(lane.note)
            failures += 1
            if failures == 3:
                reasons = [lane.note for lane in self._online() if lane.note != _OUT_OF_REACH]
                if reasons:
                    raise Problem(reasons[0] + ". Then try again.")
                raise Problem("Couldn't reach the site. Check the link and your internet, then try again.")
            self._nap(2)
            with self._lock:
                for lane in self._online():
                    self._set_aside(lane)
                    lane.retry_at = 0

    def _best_answer(self):
        first_answer = None
        while True:
            lanes = self._online()
            answers = [lane.found for lane in lanes if lane.found]
            if any(found.splits and not found.is_page for found in answers):
                break
            if answers and first_answer is None:
                first_answer = time.monotonic()
            if not any(lane.state == "checking" for lane in lanes):
                break
            if first_answer and time.monotonic() - first_answer > 3:
                break
            self._nap(0.2)
        return max(answers, key=lambda f: (not f.is_page, f.splits, f.size is not None), default=None)

    # --- Fetching in pieces, over every connection at once ---

    def _fetch_in_pieces(self, found):
        self._open_part(found)
        self._say("downloading", "")
        self._data_seen = saved_at = scanned_at = time.monotonic()
        try:
            while not self._pieces.finished():
                if self._problem:
                    raise self._problem
                now = time.monotonic()
                if now - scanned_at >= 0.5:
                    self._update_lanes()
                    scanned_at = now
                self._manage(now)
                if now - saved_at >= SAVE_EVERY:
                    self._save()
                    saved_at = now
                self._nap(0.2)
        finally:
            self._dismiss_everyone()
            if not self._pieces.finished():
                self._save()
            with self._writing:
                if self._pieces.finished():
                    os.fsync(self._file.fileno())
                self._file.close()

    def _manage(self, now):
        with self._lock:
            lanes = list(self._lanes.values())
        for lane in lanes:
            lane.meter.add(now, lane.received)
            if lane.meter.speed() or lane.state != "on":
                lane.data_seen = now
            if lane.state == "on":
                lane.note = "Not responding right now" if now - lane.data_seen > QUIET else ""
        self._overall.add(now, self._pieces.done())
        others = sum(lane.meter.speed() for lane in lanes if not lane.is_phone and lane.state == "on")
        for lane in lanes:
            with self._lock:
                if lane.state not in ("on", "resting", "limit"):
                    continue
                if lane.is_phone:
                    allowance = self._phone_allowance()
                    if allowance is not None and allowance < -OVER_LIMIT and self._pieces.outstanding(lane):
                        self._drop(lane)                # the user just lowered the limit
                        lane.crew = _Crew()
                    if allowance is not None and allowance < BLOCK:
                        if not self._pieces.outstanding(lane):
                            lane.state = "limit"
                    else:
                        resting = lane.rest.update(now, lane.meter.speed(), others)
                        lane.state = "resting" if resting else "on"
                if not lane.crew.staffed:
                    lane.crew.staffed = True
                    for _ in range(WORKERS):
                        threading.Thread(target=self._work, args=(lane, lane.crew), daemon=True).start()
        self._judge(now, [lane for lane in lanes if lane.state != "offline"])

    def _judge(self, now, online):
        """Tells the user when nothing is coming in, and why."""
        if any(lane.meter.speed() > 0 for lane in online):
            self._data_seen = now
            self._say("downloading", "")
            return
        quiet = now - self._data_seen
        states = {lane.state for lane in online}
        if not online:
            self._say("waiting", _CONNECTION_GONE)
        elif states == {"trouble"} and all(lane.answered for lane in online):
            if all(lane.found for lane in online):
                raise Problem(_REPLACED)
            raise Problem(online[0].note.rstrip(".") + "." + _KEPT)
        elif states <= {"limit", "trouble"} and "limit" in states:
            self._say("waiting", _AT_LIMIT)
        elif states == {"trouble"} and quiet > 2:
            self._say("waiting", f"{online[0].note}. Trying again…")
        elif quiet > QUIET:
            self._say("waiting", "No data is coming in. Trying again…")

    def _work(self, lane, crew):
        """One worker: fetches piece after piece through its own connection to the site."""
        session = web.Session(lane.link.ip, lane.jar)
        crew.sessions.append(session)
        failures = 0
        try:
            while not crew.stop.is_set() and not self._pieces.finished():
                piece = self._next_piece(lane, crew)
                if piece is None:
                    crew.stop.wait(0.1)
                    continue
                url, edition = lane.url, lane.edition
                pause, stale = 0, False
                try:
                    self._fetch(session, lane, crew, url, piece)
                    failures = crew.refusals = 0
                except web.Busy as busy:
                    crew.allowed = max(1, crew.allowed - 1)
                    pause = busy.wait
                except (web.Stale, ssl.SSLCertVerificationError):       # the latter when a WiFi has logged us out
                    stale = True
                except _NETWORK:
                    failures += 1
                    pause = min(0.3 * 2 ** failures, 10)
                finally:
                    self._pieces.release(piece)
                    with self._handing_out:
                        crew.busy -= 1
                if pause or stale:
                    session.close()
                if stale:
                    self._renew(lane, crew, edition)
                if pause:
                    crew.stop.wait(pause)
        except Problem as problem:
            self._problem = self._problem or problem
        except Exception as error:
            if not crew.stop.is_set():      # a stopped session can fail in odd ways
                self._problem = Problem(f"Something unexpected went wrong ({type(error).__name__}: {error}).")
        finally:
            session.close()
            self._wake.set()

    def _next_piece(self, lane, crew):
        with self._handing_out:
            if lane.state != "on" or crew.busy >= crew.allowed:
                return None
            limit = self._phone_allowance() if lane.is_phone else None
            if limit is not None and limit < BLOCK:
                return None
            speed = max(lane.meter.speed() / max(crew.busy, 1), BLOCK / 2)
            want = min(max(speed * PIECE_SECONDS, SMALLEST_PIECE), LARGEST_PIECE)
            piece = self._pieces.take(lane, want, speed, limit) or self._pieces.steal(lane, speed, limit)
            if piece:
                crew.busy += 1
            return piece

    def _fetch(self, session, lane, crew, url, piece):
        first = piece.pos
        answer, _ = session.get(url, first, piece.end - 1)
        web.check_piece(answer, self._found, first)
        while piece.left and not crew.stop.is_set():
            data = answer.read1(BLOCK)
            if not data:
                raise ConnectionError("the site hung up early")
            with lane.counting:
                lane.received += len(data)
            offset = piece.pos
            n = self._pieces.claim(piece, len(data))        # less if another worker took over the rest
            if n:
                self._write(offset, data[:n])
                self._pieces.wrote(piece, n)
                with lane.counting:
                    lane.saved += n
        if not answer.isclosed():
            session.close()                                 # don't let the rest of the answer keep coming

    def _renew(self, lane, crew, edition):
        """The site no longer accepts this lane's address for the file. Ask for a new one."""
        with lane.renewing:
            if crew.stop.is_set() or lane.edition != edition:
                return                                      # another worker already did
            crew.refusals += 1
            crew.allowed = max(1, crew.allowed - 1)         # it may also mean: too many connections
            found, note, answered = None, "The site keeps refusing this connection", True
            if crew.refusals <= WORKERS:
                found, note, answered = self._ask(lane)
                if note in (_BUSY, _OUT_OF_REACH):
                    crew.stop.wait(1)
                    return
            with self._lock:
                if crew.stop.is_set():
                    return
                lane.found, lane.note, lane.answered = found, note, answered
                self._settle(lane)
                if lane.state != "on":
                    self._drop(lane)

    # --- The phone's data limit ---

    def _phone_received(self):
        return self._phone_earlier + sum(lane.received for lane in list(self._lanes.values()) if lane.is_phone)

    def _phone_allowance(self):
        """How much more of the file the phone may ask for, or None without a limit."""
        limit = self.phone_limit
        if limit is None:
            return None
        coming = 0
        if self._pieces:
            coming = sum(self._pieces.outstanding(lane) for lane in list(self._lanes.values()) if lane.is_phone)
        return int(limit / DATA_OVERHEAD) - self._phone_received() - coming

    # --- Fetching in one go, for sites that can't send part of a file ---

    def _fetch_whole(self, found):
        self._need_room(found.size or 0)
        self._part = self._free_name(found.name, ".part")
        for _ in range(5):
            lane = self._choose_lane(found)
            others = [other for other in self._online() if other is not lane]
            for other in others:
                other.saved = 0
                other.note = other.note or "Not used for this file"
            lane.note = ""
            self._say("downloading", "This site can't send files in parts, so only the faster connection is used." if others else "")
            try:
                self._stream(lane, found)
                break
            except (web.Busy, *_NETWORK):
                self._say("waiting", "The connection dropped. This site can't resume, so the download starts again.")
                self._nap(2)
            except BaseException:
                self._remove_part()
                raise
        else:
            self._remove_part()
            raise Problem("The connection kept dropping, and this site can't resume a download.")

    def _choose_lane(self, found):
        """The connection that is really fastest for this file, tried for two seconds each."""
        waited = time.monotonic()
        while True:
            self._update_lanes()
            lanes = self._online()
            ready = [lane for lane in lanes if lane.state == "on"]
            checking = any(lane.state == "checking" for lane in lanes)
            if ready and (not checking or time.monotonic() - waited > 3):
                break
            if not lanes:
                self._say("waiting", _CONNECTION_GONE)
            elif not ready and not checking and all(lane.answered for lane in lanes):
                raise Problem(lanes[0].note)
            self._nap(0.2)
        allowance = self._phone_allowance()
        if allowance is not None:
            ready = [lane for lane in ready if not lane.is_phone or (found.size is not None and found.size + TRIAL <= allowance)]
        if not ready:
            raise Problem(_OVER_LIMIT)
        small = found.size is not None and found.size < 2 * SMALLEST_PIECE
        if len(ready) == 1 or small:
            return min(ready, key=lambda lane: lane.is_phone)
        self._say("checking", "Seeing which connection is faster…")
        speeds = {}
        tries = [threading.Thread(target=self._time_lane, args=(lane, speeds), daemon=True) for lane in ready]
        for thread in tries:
            thread.start()
        while any(thread.is_alive() for thread in tries):
            self._nap(0.1)
        return max(ready, key=lambda lane: speeds.get(lane, 0))

    def _time_lane(self, lane, speeds, seconds=2):
        session = web.Session(lane.link.ip, lane.jar)
        lane.crew.sessions.append(session)
        got, began = 0, time.monotonic()
        try:
            answer, _ = session.get(lane.url)
            while got < TRIAL and time.monotonic() - began < seconds and (data := answer.read1(BLOCK)):
                got += len(data)
        except (Problem, ValueError, *_NETWORK):
            got = 0
        finally:
            session.close()
        with lane.counting:
            lane.received += got
        speeds[lane] = got / max(time.monotonic() - began, 0.001)

    def _stream(self, lane, found):
        session = web.Session(lane.link.ip, lane.jar)
        lane.crew.sessions.append(session)
        self._whole, lane.saved, ticked = 0, 0, 0
        self._overall, lane.meter = Meter(window=12), Meter()
        try:
            answer, _ = session.get(lane.url)
            if answer.status != 200:
                raise http.client.HTTPException(f"error {answer.status}")
            with self._writing:
                self._file = _open(self._part, "wb")
            while data := answer.read1(BLOCK):
                self._write(self._whole, data)
                self._whole += len(data)
                lane.received += len(data)
                lane.saved += len(data)
                now = time.monotonic()
                if now - ticked > 0.2:
                    ticked = now
                    lane.meter.add(now, lane.received)
                    self._overall.add(now, self._whole)
                    allowance = self._phone_allowance() if lane.is_phone else None
                    if allowance is not None and allowance < (found.size or self._whole + 1) - self._whole:
                        raise Problem(_OVER_LIMIT)
                if self._stop.is_set():
                    raise _Stopped
            if found.size is not None and self._whole != found.size:
                raise ConnectionError("the site hung up early")
        except ValueError:                      # the session was stopped while it was reading
            raise ConnectionError("stopped") from None
        finally:
            session.close()
            with self._writing:
                if self._file:
                    self._file.close()
            if self._stop.is_set():
                raise _Stopped

    # --- The file on disk ---

    def _open_part(self, found):
        """Opens the unfinished file: the one from last time if there is one, or else a new one."""
        for part, notes in _all_notes(self.folder):
            if web.same_file(notes.found, found):
                self._found = replace(found, name=notes.found.name)     # a fresh link may call it something else
                self._part = part
                here = os.path.getsize(part)
                if here < notes.reach:
                    break                       # it lost data in a crash, so start over
                self._need_room(found.size - here)
                self._file = _open(part, "r+b")
                self._pieces = PieceMap(found.size, notes.needed)
                self._done_earlier = self._pieces.done()
                self._saved_earlier, self._phone_earlier = notes.saved, notes.phone
                return
        else:
            self._part = self._free_name(found.name, ".part")
        self._need_room(found.size)
        self._file = _open(self._part, "w+b")   # grows as it goes: making room first takes minutes for a big file
        self._pieces = PieceMap(found.size)
        self._save()

    def _need_room(self, size):
        free = shutil.disk_usage(self.folder).free
        if free < size + SPARE_ROOM:
            raise Problem(
                f"There isn't enough free space. The file needs {words.size(size)}, and this drive has {words.size(free)} left."
            )

    def _write(self, offset, data):
        try:
            with self._writing:
                self._file.seek(offset)
                self._file.write(data)
        except OSError as error:
            raise _disk_problem(error) from None

    def _save(self):
        """Notes down what is still needed, so the download can be resumed even after a crash."""
        view = self.view()
        needed = self._pieces.needed()          # before the sync, so the notes never promise too much
        notes = {
            "made_by": NAME, "url": self.url, "name": self._found.name, "size": self._found.size,
            "etag": self._found.etag, "modified": self._found.modified, "sample": self._found.sample,
            "needed": needed, "saved": view.saved, "phone": self._phone_received(),
        }
        try:
            os.fsync(self._file.fileno())
            with open(self._part + ".json.new", "w", encoding="utf-8") as file:
                json.dump(notes, file)
            os.replace(self._part + ".json.new", self._part + ".json")
        except OSError:
            pass                                # the previous notes are still right, only older

    def _remove_part(self):
        if self._part:
            for path in (self._part, self._part + ".json", self._part + ".json.new"):
                try:
                    os.remove(path)
                except OSError:
                    pass

    def _finish(self):
        """Everything is there: check the size and give the file its real name."""
        size, promised = os.path.getsize(self._part), self._found.size
        if promised is not None and size != promised:
            raise Problem(f"The finished file has the wrong size ({size} instead of {promised} bytes).")
        for attempt in range(40):
            path = self._free_name(self._found.name)
            try:
                os.rename(self._part, path)
                break
            except FileExistsError:
                continue
            except OSError:                     # a virus scanner may be looking at it
                time.sleep(0.25)
        else:
            raise Problem("Another program is using the finished file, so it couldn't get its real name.")
        _mark_as_downloaded(path)
        self._remove_part()
        self.path = path

    def _free_name(self, name, ending=""):
        for candidate in _numbered(name):
            path = os.path.join(self.folder, candidate + ending)
            if not os.path.exists(path):
                return path


# --- Unfinished downloads ---

@dataclass(frozen=True)
class Unfinished:
    name: str
    url: str
    size: int
    done: int
    part: str


@dataclass(frozen=True)
class _Notes:
    found: web.Found
    url: str
    needed: list
    saved: dict
    phone: int

    @property
    def reach(self):
        """How long the unfinished file has to be, at least, to hold everything that is done."""
        if self.needed and self.needed[-1][1] == self.found.size:
            return self.needed[-1][0]
        return self.found.size


def _read_notes(part):
    """The notes that belong to an unfinished file, or None if there are none that make sense."""
    try:
        with open(part + ".json", encoding="utf-8") as file:
            notes = json.load(file)
        if notes["made_by"] != NAME:
            return None
        size, needed = notes["size"], notes["needed"]
        edges = [edge for gap in needed for edge in gap]
        if edges != sorted(edges) or any(len(gap) != 2 for gap in needed) or (edges and not 0 <= edges[0] <= edges[-1] <= size):
            return None
        found = web.Found(notes["url"], notes["name"], size, True, notes["etag"], notes["modified"], notes["sample"], False)
        return _Notes(found, notes["url"], needed, dict(notes["saved"]), int(notes["phone"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _all_notes(folder):
    """(file, notes) for every unfinished download in a folder, newest first."""
    try:
        parts = [entry for entry in os.scandir(folder) if entry.name.endswith(".part")]
        parts.sort(key=lambda entry: entry.stat().st_mtime, reverse=True)
    except OSError:
        return []
    return [(entry.path, notes) for entry in parts if (notes := _read_notes(entry.path))]


def unfinished(folder):
    """Downloads in this folder that can be resumed, newest first."""
    return [
        Unfinished(notes.found.name, notes.url, notes.found.size, PieceMap(notes.found.size, notes.needed).done(), part)
        for part, notes in _all_notes(folder)
    ]


def forget(item):
    """Deletes an unfinished download."""
    for path in (item.part, item.part + ".json"):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


# --- Small helpers ---

def _numbered(name):
    """name.zip, name (1).zip, name (2).zip…"""
    yield name
    stem, ending = os.path.splitext(name)
    number = 1
    while True:
        yield f"{stem} ({number}){ending}"
        number += 1


def _open(path, mode):
    try:
        return open(path, mode, buffering=0)
    except PermissionError:
        raise Problem(f"Windows won't let {NAME} save in this folder. Choose another one.") from None
    except OSError as error:
        raise _disk_problem(error) from None


def _disk_problem(error):
    if error.errno == errno.ENOSPC or getattr(error, "winerror", None) == 112:
        return Problem("The drive is full. Free some space, then resume the download.")
    return Problem(f"Couldn't write the file ({error.strerror or error}).")


def _mark_as_downloaded(path):
    """Lets Windows check the file like any other download from the internet."""
    try:
        with open(path + ":Zone.Identifier", "w") as mark:
            mark.write("[ZoneTransfer]\nZoneId=3\n")
    except OSError:
        pass                                    # not every kind of drive can store this


def _keep_awake(on):
    """Stops the laptop from going to sleep in the middle of a download."""
    ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(0x80000000 | (0x00000001 if on else 0)))
