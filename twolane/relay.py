"""Passes on the internet connections of other programs, and spreads them over WiFi and phone.

Programs come here because Windows gives them a small script that says so (see `windows.py`), or because
TwoLane opened them with this address (see `programs.py`). The relay only listens inside this computer, and it
never looks into encrypted connections. All it does is choose a way for each one.
"""
import asyncio
import ipaddress
import socket
import struct
import threading
import time
from collections import Counter, deque
from concurrent.futures import Future
from dataclasses import dataclass, field
from types import SimpleNamespace
from urllib.parse import urlsplit

from . import links, programs
from .engine import LaneView
from .pace import Meter

PORT = 2626
CONNECT_TIME = 5.0      # seconds to reach a site
PATIENCE = 6.0          # seconds without an answer before another way gets a try
SUSPICIOUS = 5.0        # seconds of asking and hearing nothing before a connection is checked
CHECK_TIME = 4.0
CHECK_AGAIN = 3.0       # how often we look whether a broken connection works again
PAUSES = 15.0, 600.0    # a site that is blocked on one connection is tried there again after this long, at first and at most
BUSY = 2.0              # what brought something this many seconds ago is in use
IDLE = 300.0            # how long a program may think between two questions
LAST_WORDS = 60.0       # how long one side may be silent after the other has finished
BLOCK = 1 << 17

# Windows asks the first one itself, to see whether there is internet.
CHECKS = (
    ("http://www.msftconnecttest.com/connecttest.txt", 200, b"Microsoft Connect Test"),
    ("http://connectivitycheck.gstatic.com/generate_204", 204, b""),
)

_STORES = {store.file for store in programs.STORES}
_SINGLE = {store.file for store in programs.STORES if store.single}
_WINDOWS = {"", "svchost.exe"}
# Logins, banks and video sites don't like it when a visitor keeps coming from another address.
_LEFT_ALONE = _WINDOWS | {
    "zen.exe", "firefox.exe", "chrome.exe", "msedge.exe", "brave.exe", "opera.exe", "vivaldi.exe", "arc.exe", "iexplore.exe",
    "msedgewebview2.exe", "steamwebhelper.exe", "epicwebhelper.exe",
}
_NOTES = {"checking": "Checking…", "login": "Log in to this network first", "silent": "No internet here right now"}
_LOST = (OSError, EOFError, ValueError, asyncio.LimitOverrunError)      # what can go wrong on a line

_DIRECTLY = 'function FindProxyForURL(url, host) { return "DIRECT"; }'
_SCRIPT = """function FindProxyForURL(url, host) {
  if (isPlainHostName(host) || shExpMatch(host, "*.local") || host.indexOf(":") >= 0 ||
      /^(127|10|192\\.168|169\\.254|172\\.(1[6-9]|2\\d|3[01]))\\./.test(host) || !/%s/i.test(host)) return "DIRECT";
  return "PROXY 127.0.0.1:%d; DIRECT";
}"""
# Where game stores download from. Only those come here, unless the user wants more: programs from the Microsoft Store
# may not talk to us, and would wait 21 seconds before they try it directly.
_GAMES = (
    "steam|epicgames|^egdownload\\.|blizzard|^blzd|riotcdn|riotgames|\\.gog\\.com$|^gog-cdn|\\.ubi\\.com$|"
    "\\.cdn\\.ea\\.com$|^origin-a\\.akamaihd|rockstargames|wargaming"
)


@dataclass(frozen=True)
class AppView:
    name: str
    speed: float            # bytes per second
    ways: tuple             # the kinds of connections it is getting something from right now


@dataclass(frozen=True)
class RelayView:
    """Everything a window needs to show, at one moment."""
    on: bool = False
    lanes: tuple = ()
    saved: dict = field(default_factory=dict)       # bytes that came in, per kind of connection
    phone_data: int = 0                             # mobile data used, both ways
    apps: tuple = ()                                # what is downloading, fastest first


def usual_ip():
    """The address Windows itself would use for the internet right now. Nothing is sent to find out."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as line:
        try:
            line.connect(("1.1.1.1", 53))
            return line.getsockname()[0]
        except OSError:
            return None


class _Lane:
    """One internet connection."""

    def __init__(self, link):
        self.link = link
        self.state = "checking"         # on, login, silent or limit
        self.flows = set()
        self.count = _Count()           # of what came in
        self.blocked = {}               # site -> until when it is tried here last, and how long that pause is
        self.asked = None               # since when we are waiting for any sign of life
        self.doubt = False              # something looked like a login page
        self.check, self.check_at = None, 0.0


class _Flow:
    """One connection of a program, and the way it takes."""

    def __init__(self, program, task):
        self.program, self.task = program, task
        self.host = self.lane = self.site = None
        self.began, self.received, self.story = time.monotonic(), 0, []
        self.spread = False             # we choose the way, not Windows
        self.ours = False               # a download of TwoLane itself, to help that program
        self.waiting = False            # for a first answer. Until then another way can still take over
        self.moved = time.monotonic()   # when something last came in

    def busy(self, now):
        return self.waiting or now - self.moved < BUSY

    def tell(self, what):
        if len(self.story) < 8 and self.story[-1:] != [what]:
            self.story.append(what)


class _Site:
    """A connection to a website."""

    def __init__(self, where, lane, reader, writer):
        self.where, self.lane, self.reader, self.writer = where, lane, reader, writer

    def close(self):
        self.writer.transport.abort()


class Line:
    """A connection of our own that helps a program. The relay counts it like one of that program, and may end it."""

    def __init__(self, relay, flow):
        self._relay, self._flow = relay, flow

    def sent(self, n):
        self._relay._in_its_thread(lambda: self._relay._went_out(self._flow, n))

    def received(self, n):
        self._relay._in_its_thread(lambda: self._relay._came_in(self._flow, n))

    def leave(self):
        self._relay._in_its_thread(lambda: self._relay._gone(self._flow))


class _Count:
    """How much has come in, and how fast."""

    def __init__(self):
        self.received, self.meter = 0, Meter()
        self.sites = Counter()                  # of what a program fetched itself, for each site
        now = time.monotonic()
        for past in range(30, -1, -1):          # nothing came in so far. That way programs and connections add up from the start
            self.meter.add(now - past * self.meter.window / 30, 0)

    def look(self, now):
        self.meter.add(now, self.received)


class _Head:
    """The first lines of a question or an answer in http, up to the empty line."""

    def __init__(self, raw):
        self.raw = raw
        first, *lines = raw.decode("latin-1").rstrip("\r\n").split("\r\n")
        self.first = first.split(" ", 2)
        if len(self.first) < 2:
            raise ValueError("this is not http")
        self.lines = lines

    def get(self, name):
        """The value of a header, in small letters."""
        found = [line.partition(":")[2].strip() for line in self.lines if line.partition(":")[0].strip().lower() == name]
        return ", ".join(found).lower()

    def closes(self, version):
        said = self.get("connection") + self.get("proxy-connection")
        return "close" in said or version == "HTTP/1.0" and "keep-alive" not in said

    def turns_away(self):
        """Whether a login page or a firewall may have answered instead of the site."""
        return self.first[1] in ("302", "303", "307", "403", "451", "511") or self.get("content-type").startswith("text/html")


class _Said:
    """What a program has said so far, and the promise of more."""

    def __init__(self, reader, words=b""):
        self.reader, self.words, self.ended = reader, bytearray(words), False
        self.next = None

    def listen(self):
        self.next = self.next or asyncio.create_task(self.reader.read(BLOCK))
        return self.next

    def heard(self):
        """Takes what came in. Empty if the program is done talking."""
        more, self.next = self.next.result(), None
        if len(self.words) < BLOCK:
            self.words += more
        self.ended = not more
        return more

    def harmless(self):
        """Whether it can be said twice: the beginning of encryption, or a simple question."""
        return not self.words or len(self.words) < BLOCK and self.words.startswith((b"\x16\x03", b"GET ", b"HEAD "))


class Relay:
    def __init__(self, scan=links.scan, who=programs.who, port=PORT, checks=CHECKS):
        self.port, self.script = port, ""
        self.phone_limit = None         # bytes of mobile data or None, may change at any time
        self.journal = deque(maxlen=500)        # what happened, for when something doesn't work
        self.mistakes = []              # of ours, for the tests
        self._scan, self._who, self._checks = scan, who, checks
        self._on = self._everything = False
        self._view = RelayView()
        self._lanes = {}                # (adapter, ip) -> lane
        self._flows, self._tasks, self._users = set(), set(), set()
        self._apps = {}
        self._saved, self._phone_data = {}, 0
        self._door = self._loop = self._thread = self._closing = None

    # --- For the window. Everything else runs in the relay's own thread. ---

    def start(self):
        self._door = _open_door(self.port)
        self.port = self._door.getsockname()[1]
        opened = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(opened,), name="relay", daemon=True)
        self._thread.start()
        opened.wait()
        threading.Thread(target=self._let_in, args=(self._door, self._loop), name="relay door", daemon=True).start()
        return self

    def stop(self):
        if self._thread:
            self._in_its_thread(self._closing.set)
            self._thread.join(3)

    def _in_its_thread(self, what):
        try:
            self._loop.call_soon_threadsafe(what)
        except (AttributeError, RuntimeError):
            pass                        # it hasn't started, or it has stopped

    @property
    def on(self):
        """On: downloads are spread. Off: every connection goes the way Windows would send it."""
        return self._on

    @on.setter
    def on(self, on):
        self._on = on
        self._renew_script()
        self._in_its_thread(self._turned)

    @property
    def everything(self):
        """Whether Windows sends every program here, or only game stores."""
        return self._everything

    @everything.setter
    def everything(self, everything):
        if everything != self._everything:
            self._everything = everything
            self._renew_script()

    def _renew_script(self):
        """Windows remembers scripts by their address, so a new one needs a new address."""
        self.script = f"http://127.0.0.1:{self.port}/{time.time_ns()}.pac"

    def view(self):
        return self._view

    def users(self):
        """Every program that has come by."""
        return set(self._users)

    @property
    def alive(self):
        return bool(self._thread and self._thread.is_alive())

    @property
    def open_connections(self):
        return len(self._flows)

    # --- For whoever helps a program, see `epic.py` ---

    def leaves_free(self, name, sites):
        """How much a program has fetched from some sites itself, and the connections it leaves free while it does that."""
        def look():
            now, count = time.monotonic(), self._apps.get(name)
            own = [flow for flow in self._flows if flow.program.name == name and not flow.ours and flow.host in sites]
            busy = {flow.lane for flow in own if flow.lane and now - flow.moved < BUSY}
            free = [lane.link for lane in self._lanes.values() if self._on and busy and lane.state == "on" and lane not in busy]
            return sum(count.sites[site] for site in sites) if count else 0, free
        return self._ask_it(look)

    def join(self, name, host, link, hang_up):
        """Lets a connection of our own count as one of a program. Returns a Line, or None if this isn't the moment.

        `hang_up` is called when the connection has to end. The Line has to be left afterwards.
        """
        def join():
            lane = next((lane for lane in self._lanes.values() if lane.link == link and lane.state == "on"), None)
            if not self._on or not lane:
                return None
            flow = _Flow(programs.Program(0, name), SimpleNamespace(cancel=hang_up))
            flow.host, flow.spread, flow.ours = host, True, True
            flow.tell(f"{lane.link.label}, to help")
            self._flows.add(flow)
            self._take(flow, lane)
            return Line(self, flow)
        return self._ask_it(join)

    def _ask_it(self, what):
        """Does something in the relay's thread and waits for the result."""
        answer = Future()

        def do():
            try:
                answer.set_result(what())
            except Exception as error:
                answer.set_exception(error)
        self._in_its_thread(do)
        return answer.result(5)

    # --- Opening and closing ---

    def _run(self, opened):
        try:
            asyncio.run(self._main(opened))
        finally:
            self._door.close()          # whatever happened, nobody should wait for an answer

    async def _main(self, opened):
        self._closing, self._loop = asyncio.Event(), asyncio.get_running_loop()
        self._loop.set_exception_handler(lambda _, context: self._oops(context.get("exception")))
        opened.set()
        watch = asyncio.create_task(self._watch())
        await self._closing.wait()
        watch.cancel()
        for task in self._tasks:
            task.cancel()

    def _let_in(self, door, loop):
        """Python's own way of doing this stops for good on Windows when a visitor hangs up too early."""
        while True:
            try:
                visitor = door.accept()[0]
                loop.call_soon_threadsafe(self._welcome, visitor)
            except ConnectionError:
                pass                    # it has left already
            except OSError:
                if door.fileno() == -1:
                    return              # we have closed
                time.sleep(0.05)
            except RuntimeError:
                return

    def _welcome(self, visitor):
        task = asyncio.create_task(self._serve(visitor))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _oops(self, error):
        if error and not isinstance(error, OSError):
            self.mistakes.append(error)

    def _turned(self):
        """Turned on or off: start counting again, and send everything the way it should go now."""
        self._saved, self._phone_data = {}, 0
        usual = usual_ip()
        for flow in self._flows:
            flow.spread |= self._on and flow.program.name in _STORES        # from now on the limit counts for them too
        for lane in self._lanes.values():
            if self._on:
                lane.state, lane.check_at = "checking", 0
            elif lane.link.ip != usual:
                self._cut(lane)
        for flow in self._flows:
            if flow.ours and not self._on:
                flow.task.cancel()
        self._watch_once()

    # --- Watching the connections ---

    async def _watch(self):
        looked = 0
        while True:
            try:
                if time.monotonic() - looked >= 1:
                    looked = time.monotonic()
                    self._found(self._scan())
            except Exception as error:
                self._oops(error)       # what we saw last is the best guess
            try:
                self._watch_once()
            except Exception as error:
                self._oops(error)
            await asyncio.sleep(0.2)

    def _found(self, now_there):
        there = {(link.id, link.ip): link for link in now_there}
        for key in set(self._lanes) - set(there):
            self._cut(self._lanes.pop(key), everything=True)
        self._lanes = {key: self._lanes.get(key) or _Lane(link) for key, link in there.items()}
        for key, link in there.items():
            self._lanes[key].link = link            # its other addresses may be new

    def _cut(self, lane, everything=False):
        """Hangs up what we sent this way, so that programs try again at once instead of waiting."""
        for flow in list(lane.flows):
            if not flow.spread and not everything:
                continue
            if not flow.waiting:
                flow.task.cancel()
            elif flow.site:
                flow.site.close()       # then it tries another way by itself

    def _watch_once(self):
        now = time.monotonic()
        full = self._on and self.phone_limit is not None and self._phone_data >= self.phone_limit
        for lane in self._lanes.values():
            if lane.link.kind == "phone" and full and lane.state == "on":
                lane.state = "limit"
                self._cut(lane)
            elif lane.state == "limit" and not full:
                lane.state = "on"
            unsure = lane.state != "on" or lane.doubt or lane.asked is not None and now - lane.asked > SUSPICIOUS
            if self._on and unsure and lane.state != "limit" and not lane.check and now >= lane.check_at:
                lane.check = asyncio.create_task(self._check(lane))
            lane.count.look(now)
        for app in self._apps.values():
            app.look(now)
        self._view = self._picture(now)

    async def _check(self, lane):
        """Does this connection lead to the internet, or to a login page, or nowhere?"""
        try:
            answers = await asyncio.gather(*(self._look_up(lane, *check) for check in self._checks))
            lane.doubt = False
            if True in answers:
                lane.asked = None
                if lane.state != "limit":
                    lane.state = "on"
            elif False in answers or lane.state != "on" or lane.asked is not None:      # else something came in meanwhile
                if lane.state == "on":
                    self._cut(lane)
                lane.state = "login" if False in answers else "silent"
        except Exception as error:
            self._oops(error)
        finally:
            lane.check, lane.check_at = None, time.monotonic() + CHECK_AGAIN

    async def _look_up(self, lane, url, status, body):
        """Whether a well-known page says what it should. None if there is no answer."""
        parts, site = urlsplit(url), None
        try:
            async with asyncio.timeout(CHECK_TIME):
                site = await self._dial(lane, (parts.hostname, parts.port or 80))
                site.writer.write(f"GET {parts.path} HTTP/1.1\r\nHost: {parts.netloc}\r\nConnection: close\r\n\r\n".encode())
                answer = _Head(await site.reader.readuntil(b"\r\n\r\n"))
                length = answer.get("content-length")
                return answer.first[1] == str(status) and await site.reader.readexactly(int(length) if length.isdigit() else 0) == body
        except _LOST:
            return None
        finally:
            if site:
                site.close()

    def _picture(self, now):
        apps = []
        for name, app in self._apps.items():
            if app.meter.speed():
                used = {flow.lane for flow in self._flows if flow.program.name == name and flow.lane and now - flow.moved < BUSY}
                apps.append(AppView(friendly(name), app.meter.speed(), tuple(lane.link.kind for lane in self._lanes.values() if lane in used)))
        return RelayView(
            on=self._on,
            lanes=tuple(LaneView(lane.link.label, lane.link.kind, lane.state, _NOTES.get(lane.state, ""), lane.count.meter.speed()) for lane in self._lanes.values()),
            saved=dict(self._saved),
            phone_data=self._phone_data,
            apps=tuple(sorted(apps, key=lambda app: -app.speed)),
        )

    # --- Choosing a way ---

    async def _ways(self, flow, where, open_ones=()):
        """The ways to try for this connection, best first. None is the way Windows would send it."""
        name, parts = flow.program.name, self._in_parts(flow)
        flow.spread = self._on and (name in _STORES or parts and name not in _LEFT_ALONE) and await _is_public(where)
        if not flow.spread:
            return [None]
        now, preferred = time.monotonic(), usual_ip()
        balance = name not in _SINGLE       # one connection can't be split. Windows knows best where it belongs
        lanes = [lane for lane in self._lanes.values() if lane.state == "on"]
        # The least busy first, then the one that Windows prefers. A way that is open already is worth a small detour.
        lanes.sort(key=lambda lane: (balance and self._others(lane, flow, now) - 1.5 * (lane in open_ones), lane.link.ip != preferred))
        blocked = [lane for lane in lanes if lane.blocked.get(flow.host, (0,))[0] > now]
        full = {lane.link.ip for lane in self._lanes.values() if lane.state == "limit"}
        usual = [] if preferred in full else [None]
        return [lane for lane in lanes if lane not in blocked] + usual + blocked

    def _in_parts(self, flow):
        """Whether a program is downloading something in parts: from the third connection to one site."""
        now = time.monotonic()
        return sum(other is not flow and other.program == flow.program and other.host == flow.host and other.busy(now) for other in self._flows) >= 2

    @staticmethod
    def _others(lane, flow, now):
        return sum(other is not flow and other.busy(now) for other in lane.flows)

    def _take(self, flow, lane):
        if flow.lane:
            flow.lane.flows.discard(flow)
        flow.lane = lane
        if lane:
            lane.flows.add(flow)

    def _try(self, flow, lane):
        """Starts trying a way."""
        now = time.monotonic()
        self._take(flow, lane)
        flow.waiting, flow.site, flow.moved = True, None, now
        if lane and flow.host in lane.blocked:      # one tries again, the others wait and see
            lane.blocked[flow.host] = now + CONNECT_TIME + PATIENCE, lane.blocked[flow.host][1]

    def _works(self, flow, lane, failed):
        """The site answered on this way. So where it didn't, it is probably blocked, unless it answers others there."""
        now, flow.waiting = time.monotonic(), False
        if lane:
            lane.blocked.pop(flow.host, None)
        for other in failed:
            if other and not any(they.host == flow.host and they.received and now - they.moved < 2 * PATIENCE for they in other.flows):
                pause = min(2 * other.blocked.get(flow.host, (0, PAUSES[0] / 2))[1], PAUSES[1])
                other.blocked[flow.host] = now + pause, pause

    async def _dial(self, lane, where):
        """Connects to a site, over one of our connections or the way Windows chooses."""
        if lane and lane.link.ipv6 and lane.link.ip == usual_ip():      # Windows may have a better address there
            site = await self._open(where, CONNECT_TIME)
            if site.lane is lane:
                return site
            site.close()
        if lane:
            return await self._open(where, CONNECT_TIME, local_addr=(lane.link.ip, 0), family=socket.AF_INET)
        return await self._open(where, 4 * CONNECT_TIME)

    async def _open(self, where, patience, **own):
        async with asyncio.timeout(patience):
            reader, writer = await asyncio.open_connection(*where, limit=BLOCK, happy_eyeballs_delay=0.3, **own)
        if writer.get_extra_info("peername")[:2] == ("127.0.0.1", self.port):
            writer.transport.abort()
            raise ConnectionError("going in circles")
        ip = str(ipaddress.ip_address(writer.get_extra_info("sockname")[0].partition("%")[0]))
        return _Site(where, next((lane for lane in self._lanes.values() if ip in (lane.link.ip, *lane.link.ipv6)), None), reader, writer)

    async def _connect(self, flow, lane, where):
        if lane and lane.asked is None:
            lane.asked = time.monotonic()
        site = await self._dial(lane, where)
        if lane and lane.state != "on" or flow.spread and site.lane and site.lane.state == "limit":
            site.close()
            raise ConnectionError("not this way any more")
        self._take(flow, site.lane)
        flow.site = site
        flow.tell(lane.link.label if lane else f"as usual ({site.lane.link.label if site.lane else 'another way'})")
        return site

    # --- Counting ---

    def _send(self, flow, site, words):
        site.writer.write(words)
        self._went_out(flow, len(words))

    def _went_out(self, flow, n):
        if flow.lane:
            if flow.lane.asked is None:
                flow.lane.asked = time.monotonic()
            if flow.lane.link.kind == "phone":
                self._phone_data += n

    def _came_in(self, flow, n):
        flow.moved = time.monotonic()
        flow.received += n
        if flow.program.name not in self._apps:
            self._apps[flow.program.name] = _Count()
        self._apps[flow.program.name].received += n
        if not flow.ours:
            self._apps[flow.program.name].sites[flow.host] += n
        if flow.lane:
            kind = flow.lane.link.kind
            flow.lane.count.received += n
            flow.lane.asked = None
            self._saved[kind] = self._saved.get(kind, 0) + n
            if kind == "phone":
                self._phone_data += n

    # --- Talking with programs ---

    async def _serve(self, visitor):
        loop, reader = asyncio.get_running_loop(), asyncio.StreamReader(limit=BLOCK)
        protocol = asyncio.StreamReaderProtocol(reader)
        try:
            port = visitor.getpeername()[1]
            transport, _ = await loop.connect_accepted_socket(lambda: protocol, visitor)
        except OSError:
            return visitor.close()
        writer = asyncio.StreamWriter(transport, protocol, reader, loop)
        flow = _Flow(self._who(port, self.port), asyncio.current_task())
        self._flows.add(flow)
        try:
            await self._talk(flow, reader, writer)
            writer.close()
        except (*_LOST, asyncio.CancelledError):
            _hang_up(writer)                # so that the program knows it didn't get everything
        except Exception as error:
            self._oops(error)
            _hang_up(writer)
        finally:
            self._gone(flow)

    def _gone(self, flow):
        self._flows.discard(flow)
        self._take(flow, None)
        if flow.host:
            self.journal.append(
                f"{time.strftime('%H:%M:%S')} {flow.program.name or 'Windows'} > {flow.host}: {', '.join(flow.story) or 'no way'}; "
                f"{flow.received / 1e6:.2f} MB in {time.monotonic() - flow.began:.1f} s"
            )

    async def _talk(self, flow, reader, writer):
        sites = {}                          # way -> open connection to a site, for the next question
        try:
            while True:
                try:
                    async with asyncio.timeout(IDLE):
                        raw = await reader.readuntil(b"\r\n\r\n")
                except (EOFError, TimeoutError):
                    return
                try:
                    head = _Head(raw)
                    if head.first[1].startswith("/"):
                        return self._own_page(flow.program, head.first[1], writer)
                    where, path = _address(head)
                except ValueError:
                    return _refuse(writer, "400 Bad Request", "TwoLane doesn't understand this question.")
                self._users.add(flow.program)
                flow.host = where[0]
                if head.first[0] == "CONNECT":
                    return await self._tunnel(flow, where, _Said(reader), writer, encrypted=True)
                if head.first[0] not in ("GET", "HEAD") or head.get("content-length") or head.get("transfer-encoding") or head.get("upgrade"):
                    return await self._tunnel(flow, where, _Said(reader, _question(head, path, last=not head.get("upgrade"))), writer)
                if not await self._ask(flow, head, where, _question(head, path), sites, writer):
                    return
        finally:
            for site in sites.values():
                site.close()

    def _own_page(self, program, path, writer):
        if not path.endswith(".pac"):
            return _refuse(writer, "404 Not Found", "This is TwoLane.")
        # Browsers and chat programs read the script themselves. Those are better off going directly.
        comes_here = self._on and program.name in _WINDOWS | _STORES
        hosts = "." if self._everything or program.name in _STORES else _GAMES
        body = (_SCRIPT % (hosts, self.port) if comes_here else _DIRECTLY).encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ns-proxy-autoconfig\r\nCache-Control: no-store\r\n"
            b"Connection: close\r\nContent-Length: %d\r\n\r\n" % len(body) + body
        )

    # --- Carrying bytes both ways ---

    async def _tunnel(self, flow, where, said, writer, encrypted=False):
        """Until the site has answered, another way can still take over without the program noticing."""
        reached, failed = False, []
        ways = await self._ways(flow, where)
        try:
            for number, lane in enumerate(ways, 1):
                self._try(flow, lane)
                try:
                    site = await self._connect(flow, lane, where)
                except OSError:
                    failed.append(lane)
                    continue
                try:
                    if encrypted and not reached:
                        writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                    reached = True
                    hearing = await self._first_answer(flow, site, said, last=number == len(ways))
                    if hearing:
                        if _answered(hearing):
                            self._works(flow, lane, failed)
                        flow.waiting = False
                        return await self._both_ways(flow, site, said, hearing, writer)
                    failed.append(lane)
                    flow.tell("no answer")
                finally:
                    site.close()
            if not reached:
                _refuse(writer, "502 Bad Gateway", "TwoLane can't reach this site.")
        finally:
            if said.next:
                said.next.cancel()

    async def _first_answer(self, flow, site, said, last):
        """Passes on what the program says until it is clear that this way works, or that it is too late to change it.

        Returns a task with what the site says, or None if another way should get a try.
        """
        hearing, good = asyncio.create_task(site.reader.read(BLOCK)), False
        try:
            if said.words:
                self._send(flow, site, bytes(said.words))
            while said.harmless() and not said.ended:
                await asyncio.wait({hearing, said.listen()}, timeout=PATIENCE if said.words and not last else None, return_when=asyncio.FIRST_COMPLETED)
                if hearing.done():
                    good = last or _answered(hearing)
                    return hearing if good else None
                if not said.next.done():
                    return None                 # that took too long
                more = said.heard()
                if more:
                    self._send(flow, site, more)
                elif said.words:
                    site.writer.write_eof()
                else:
                    raise ConnectionAbortedError("it left without a word")
            good = True
            return hearing
        finally:
            if not good:
                hearing.cancel()
                await asyncio.gather(hearing, return_exceptions=True)

    async def _both_ways(self, flow, site, said, hearing, writer):
        down = asyncio.create_task(_carry(site.reader, writer, lambda n: self._came_in(flow, n), hearing))
        up = None if said.ended else asyncio.create_task(_carry(said.reader, site.writer, lambda n: self._went_out(flow, n), said.next))
        said.next = None
        both = {down, up} - {None}
        try:
            await asyncio.wait(both, return_when=asyncio.FIRST_COMPLETED)
            if up and up.done():
                up.result()
            while not down.done():              # the program is done talking. Let the site finish
                before = flow.moved
                await asyncio.wait({down}, timeout=LAST_WORDS)
                if flow.moved == before and not down.done():
                    raise TimeoutError
            down.result()
            if up:
                await asyncio.wait({up}, timeout=CONNECT_TIME)
        finally:
            for task in (*both, hearing):
                task.cancel()
            await asyncio.gather(*both, hearing, return_exceptions=True)

    # --- Plain http ---

    async def _ask(self, flow, head, where, question, sites, writer):
        """One simple question and its answer. Returns whether there can be another one."""
        ways, failed = await self._ways(flow, where, [lane for lane, site in sites.items() if site.where == where]), []
        for number, lane in enumerate(ways, 1):
            self._try(flow, lane)
            last, site, answer = number == len(ways), sites.pop(lane, None), None
            if site and site.where != where:
                site.close()
                site = None
            for used in (True, False) if site else (False,):        # a used connection may have been closed meanwhile
                try:
                    if used:
                        self._take(flow, site.lane)
                        flow.site = site
                    else:
                        site = await self._connect(flow, lane, where)
                    self._send(flow, site, question)
                    async with asyncio.timeout(None if last and not used else PATIENCE):
                        answer = _Head(await site.reader.readuntil(b"\r\n\r\n"))
                    break
                except _LOST:
                    if site:
                        site.close()
                        site = None
            if answer and answer.turns_away() and site.lane:
                site.lane.doubt = True
                if not last and flow.program.name in _STORES:
                    site.close()
                    answer = None
            if not answer:
                failed.append(lane)
                flow.tell("no good answer")
                continue
            self._works(flow, lane, [] if answer.turns_away() else failed)
            goes_on = False
            try:
                goes_on = await self._pass_on(flow, head, answer, site, writer)
            finally:
                if goes_on:
                    sites[lane] = site
                else:
                    site.close()
            return goes_on
        flow.waiting = False
        _refuse(writer, "502 Bad Gateway", "TwoLane can't reach this site.")
        return False

    async def _pass_on(self, flow, head, answer, site, writer):
        """Passes on an answer, and finds out where it ends. Returns whether both sides stay on the line."""
        while answer.first[1].startswith("1"):              # "please wait", or hints
            writer.write(answer.raw)
            answer = _Head(await site.reader.readuntil(b"\r\n\r\n"))
        self._came_in(flow, len(answer.raw))
        writer.write(answer.raw)
        goes_on = not head.closes(head.first[-1]) and not answer.closes(answer.first[0])
        length = answer.get("content-length").split(",")[0]
        if head.first[0] == "HEAD" or answer.first[1] in ("204", "304"):
            pass
        elif "chunked" in answer.get("transfer-encoding"):
            while size := int((line := await site.reader.readuntil(b"\n")).split(b";")[0], 16):
                writer.write(line)
                await self._copy(flow, site, writer, size + 2)
            while line != b"\r\n" and line != b"\n":
                writer.write(line)
                line = await site.reader.readuntil(b"\n")
            writer.write(line)
        elif length.isdigit():
            await self._copy(flow, site, writer, int(length))
        else:
            await _carry(site.reader, writer, lambda n: self._came_in(flow, n))
            return False
        await writer.drain()
        return goes_on

    async def _copy(self, flow, site, writer, left):
        while left:
            words = await site.reader.read(min(left, BLOCK))
            if not words:
                raise ConnectionError("the answer was cut off")
            left -= len(words)
            self._came_in(flow, len(words))
            writer.write(words)
            await writer.drain()


def friendly(name):
    """The name of a program the way people know it."""
    for store in programs.STORES:
        if store.file == name:
            return store.name
    return "Windows" if name in _WINDOWS else name.removesuffix(".exe")


def _open_door(port):
    for number in (port, 0):            # any other one if a program is there already
        door = socket.socket()
        try:
            door.bind(("127.0.0.1", number))
            door.listen(512)
            return door
        except OSError as error:
            door.close()
            problem = error
    raise problem


async def _is_public(where):
    """Whether a site can be reached over any connection. Those inside a company network or a VPN can't."""
    try:
        found = await asyncio.get_running_loop().getaddrinfo(*where, family=socket.AF_INET, type=socket.SOCK_STREAM)
    except OSError:
        return False                    # there is no such site, or only in the newer half of the internet (IPv6)
    address = ipaddress.ip_address(found[0][4][0])
    return address.is_global or address.is_loopback


def _address(head):
    """((host, port), path) of what a program asks for."""
    method, target = head.first[:2]
    parts = urlsplit("//" + target if method == "CONNECT" else target)
    port = parts.port or (None if method == "CONNECT" else 80)
    if not parts.hostname or not port or method != "CONNECT" and parts.scheme != "http" or len(head.first) != 3:
        raise ValueError(target)
    path = target.partition("://")[2].partition("/")
    return (parts.hostname, port), "/" + path[2] if path[1] else "/"


def _question(head, path, last=False):
    """The question the way the site itself wants to hear it."""
    unwanted = ("proxy-connection", "proxy-authorization") + ("connection",) * last
    lines = [line for line in head.lines if line.partition(":")[0].strip().lower() not in unwanted]
    lines += ["Connection: close"] * last
    return "\r\n".join([f"{head.first[0]} {path} {head.first[2]}", *lines, "", ""]).encode("latin-1")


def _refuse(writer, status, why):
    writer.write(f"HTTP/1.1 {status}\r\nContent-Type: text/plain\r\nConnection: close\r\nContent-Length: {len(why)}\r\n\r\n{why}".encode())


def _answered(hearing):
    """Whether the site has really said something. A firewall may hang up, or answer the beginning of encryption with an alert."""
    return hearing.done() and not hearing.exception() and hearing.result()[:1] not in (b"", b"\x15")


def _hang_up(writer):
    """Hangs up so that the other side can tell it from a normal goodbye."""
    try:
        writer.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("HH", 1, 0))
    except OSError:
        pass
    writer.transport.abort()


async def _carry(reader, writer, count, first=None):
    while words := await (first or reader.read(BLOCK)):
        first = None
        count(len(words))
        writer.write(words)
        await writer.drain()
    writer.write_eof()
