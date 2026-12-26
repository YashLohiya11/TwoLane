"""Tests for the relay, which spreads the connections of other programs over WiFi and phone."""
import ctypes
import http.client
import random
import socket
import struct
import threading
import time
import unittest
from dataclasses import replace
from unittest import mock

from tests.engine_case import MB, PHONE, WIFI
from tests.fakesite import IPV6, PHONE_IP, WIFI_IP, FakeSite
from twolane import relay
from twolane.programs import Program
from twolane.relay import Relay

PIECE = 250_000


class RelayCase(unittest.TestCase):
    SIZE = 4 * MB
    PROGRAM = "steam.exe"

    def setUp(self):
        self.data = random.Random(7).randbytes(self.SIZE)
        self.site = FakeSite(self.data)
        self.addCleanup(self.site.close)
        self.site.rate = {WIFI_IP: 1 * MB, PHONE_IP: 1 * MB}
        self.links = [WIFI, PHONE]
        self.program = self.PROGRAM
        self.relay = self.open()
        self.relay.on = True
        self.until(lambda: self.states() == ["on", "on"], what="both connections")

    def open(self, port=0):
        opened = Relay(
            scan=lambda: list(self.links), who=lambda port, own: Program(77, self.program), port=port,
            checks=[(self.site.root + "/check", 200, b"all is well")],
        )
        self.addCleanup(lambda: self.assertEqual(opened.mistakes, []))
        self.addCleanup(opened.stop)
        return opened.start()

    def states(self):
        return [lane.state for lane in self.relay.view().lanes]

    def until(self, check, within=10, what="that"):
        end = time.monotonic() + within
        while not check():
            self.assertLess(time.monotonic(), end, f"gave up waiting for {what}: {self.relay.view()}")
            time.sleep(0.02)

    def where(self):
        return "127.0.0.1", int(self.site.root.split(":")[2])

    def connect(self, tunnel=True, timeout=20):
        browser = http.client.HTTPConnection("127.0.0.1", self.relay.port, timeout=timeout)
        if tunnel:
            browser.set_tunnel(*self.where())
        return browser

    def ask(self, browser, path=None, tunnel=True, **headers):
        browser.request("GET", ("" if tunnel else self.site.root) + (path or self.site.path), headers=headers)
        answer = browser.getresponse()
        return answer.status, answer.read()

    def fetch(self, connections=8, tunnel=True, tries=1):
        """Downloads the file like a game store: in pieces, over several connections. Returns the seconds it took."""
        todo, got, mistakes, lock = list(range(0, self.SIZE, PIECE)), {}, [], threading.Lock()

        def work():
            browser = self.connect(tunnel)
            while True:
                with lock:
                    if not todo:
                        break
                    at = todo.pop(0)
                for left in reversed(range(tries)):
                    try:
                        status, piece = self.ask(browser, tunnel=tunnel, Range=f"bytes={at}-{at + PIECE - 1}")
                        if status == 206 and len(piece) == PIECE:
                            got[at] = piece
                            break
                        raise OSError(f"status {status}, {len(piece)} bytes")
                    except (OSError, http.client.HTTPException) as mistake:
                        browser.close()
                        browser = self.connect(tunnel)
                        if not left:
                            mistakes.append(repr(mistake))
                        time.sleep(0.05)
            browser.close()

        began = time.monotonic()
        workers = [threading.Thread(target=work, daemon=True) for _ in range(connections)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(30)
        took = time.monotonic() - began
        self.assertEqual(mistakes, [])
        self.assertTrue(b"".join(got[at] for at in sorted(got)) == self.data, "the file is damaged")
        return took

    def shares(self):
        """How much of what was sent went over WiFi and over the phone, from 0 to 1."""
        total = sum(self.site.sent.values())
        return self.site.sent[WIFI_IP] / total, self.site.sent[PHONE_IP] / total


class SpreadCase(RelayCase):
    def test_a_game_store_gets_both_speeds(self):
        self.assertLess(self.fetch(8), 2.8)                 # 4 MB at 1 MB/s each: 4 seconds over one of them
        self.assertGreater(min(self.shares()), 0.35)

    def test_also_without_encryption(self):
        self.assertLess(self.fetch(8, tunnel=False), 2.8)
        self.assertGreater(min(self.shares()), 0.35)

    def test_with_many_connections(self):
        self.assertLess(self.fetch(24), 2.8)

    def test_with_only_two(self):
        self.assertLess(self.fetch(2), 2.8)

    def test_when_one_is_much_faster(self):
        self.site.rate = {WIFI_IP: 3 * MB, PHONE_IP: 1 * MB}
        self.assertLess(self.fetch(8), 1.7)                 # 1 second if everything were perfect

    def test_tells_what_is_going_on(self):
        worker = threading.Thread(target=self.fetch, daemon=True)
        worker.start()
        seen = []
        self.until(lambda: seen.append(self.relay.view()) or seen[-1].apps and all(lane.speed > 0.2 * MB for lane in seen[-1].lanes), what="two speeds")
        view = seen[-1]
        self.assertEqual([(lane.label, lane.kind) for lane in view.lanes], [("WiFi", "wifi"), ("Phone (USB)", "phone")])
        self.assertEqual((view.apps[0].name, view.apps[0].ways), ("Steam", ("wifi", "phone")))
        self.assertAlmostEqual(view.apps[0].speed, sum(lane.speed for lane in view.lanes), delta=0.1 * MB)
        worker.join(20)
        self.until(lambda: self.relay.view().saved["wifi"] + self.relay.view().saved["phone"] > self.SIZE)
        self.assertGreaterEqual(self.relay.view().phone_data, self.site.sent[PHONE_IP])
        self.until(lambda: not any(lane.speed for lane in self.relay.view().lanes), what="quiet")


class SpeedsCase(RelayCase):
    def test_programs_and_connections_add_up_from_the_start(self):
        time.sleep(1)                                       # connected for a while already
        worker = threading.Thread(target=self.fetch, daemon=True)
        worker.start()
        self.until(lambda: self.relay.view().apps)
        compared = 0
        while worker.is_alive() and compared < 12:
            time.sleep(0.15)
            view = self.relay.view()
            together = sum(lane.speed for lane in view.lanes)
            if together > 0.3 * MB and view.apps:
                compared += 1
                self.assertAlmostEqual(view.apps[0].speed / together, 1, delta=0.1)
        self.assertGreater(compared, 6)


class OneConnectionCase(RelayCase):
    """Epic fetches a whole game through one connection. That can't be split, so it goes the way Windows prefers."""
    PROGRAM = "epicgameslauncher.exe"

    def setUp(self):
        super().setUp()
        prefers = mock.patch.object(relay, "usual_ip", side_effect=lambda: self.usual)
        prefers.start()
        self.addCleanup(prefers.stop)
        self.usual = PHONE_IP
        self.site.rate = {WIFI_IP: 0.4 * MB, PHONE_IP: 4 * MB}

    def test_is_never_slower_than_without_us(self):
        self.assertLess(self.fetch(1), 2.5)                 # 10 seconds over the slow WiFi
        self.assertEqual(self.site.sent[WIFI_IP], 0)

    def test_whatever_else_the_program_is_doing(self):
        """Right before a download it talks with a few other sites. That is no reason to send it another way."""
        others = [FakeSite(self.data) for _ in range(3)]
        for other in others:
            self.addCleanup(other.close)
            other.rate = {WIFI_IP: 0.1 * MB, PHONE_IP: 0.1 * MB}
            talk = http.client.HTTPConnection("127.0.0.1", self.relay.port, timeout=20)
            self.addCleanup(talk.close)
            talk.set_tunnel("localhost", int(other.root.split(":")[2]))
            talk.request("GET", other.path)
        self.until(lambda: all(sum(other.sent.values()) > 5000 for other in others), what="the other sites")
        self.assertLess(self.fetch(1), 2.5)
        self.assertEqual(self.site.sent[WIFI_IP], 0)

    def test_after_many_short_ones(self):
        """The launcher opens about a dozen to the same site first. The one that stays must not end up anywhere."""
        address = ("localhost", int(self.site.root.split(":")[2]))
        self.site.files["/short"] = b"hello"
        for _ in range(13):
            short = http.client.HTTPConnection("127.0.0.1", self.relay.port, timeout=20)
            self.addCleanup(short.close)
            short.set_tunnel(*address)
            short.request("GET", "/short")
            self.assertEqual(short.getresponse().read(), b"hello")
        self.assertEqual({ip for ip, path, _, _ in self.site.requests if path == "/short"}, {PHONE_IP})
        self.assertLess(self.fetch(1), 2.5)
        self.assertEqual(self.site.sent[WIFI_IP], 0)

    def test_that_way_leads_nowhere(self):
        self.site.mute = {PHONE_IP}
        self.site.rate = {}
        with mock.patch.object(relay, "PATIENCE", 0.5):
            self.fetch(1)
        self.assertEqual(self.site.sent[WIFI_IP], self.SIZE)

    def test_the_mobile_data_limit(self):
        self.site.rate = {WIFI_IP: 4 * MB, PHONE_IP: 2 * MB}
        self.relay.phone_limit = 1 * MB
        self.fetch(1, tries=5)
        self.assertLess(self.site.sent[PHONE_IP], 1.8 * MB)
        self.assertGreater(self.site.sent[WIFI_IP], 2 * MB)

    def test_turned_on_in_the_middle_of_a_download(self):
        """The connection stays where it is, but from now on the limit counts for it."""
        self.site.rate = {WIFI_IP: 4 * MB, PHONE_IP: 1 * MB}
        self.relay.on = False
        self.relay.phone_limit = 1 * MB

        def turn_on():
            self.until(lambda: self.site.sent[IPV6] + self.site.sent[WIFI_IP] + self.site.sent[PHONE_IP] > 0.5 * MB)
            self.relay.on = True

        async def over_the_phone(relay, where, patience, **own):
            return await opened(relay, where, patience, **own or {"local_addr": (PHONE_IP, 0)})     # what Windows would do

        opened = Relay._open
        with mock.patch.object(Relay, "_open", over_the_phone):
            threading.Thread(target=turn_on, daemon=True).start()
            self.fetch(1, tries=5)
        self.assertGreater(self.site.sent[PHONE_IP], 1 * MB)
        self.assertLess(self.site.sent[PHONE_IP], 2.3 * MB)
        self.assertGreater(self.site.sent[WIFI_IP], 1.5 * MB)

    def test_the_phone_is_unplugged(self):
        def unplug():
            self.until(lambda: self.site.sent[PHONE_IP] > 1 * MB)
            self.usual, self.links = WIFI_IP, [WIFI]
            self.site.unplugged = {PHONE_IP}

        self.site.rate = {WIFI_IP: 4 * MB, PHONE_IP: 2 * MB}
        threading.Thread(target=unplug, daemon=True).start()
        self.fetch(1, tries=10)
        self.assertGreater(self.site.sent[WIFI_IP], 1 * MB)

    def test_others_start_there_too(self):
        """With equally busy connections, the one that Windows prefers comes first."""
        self.program = "steam.exe"
        self.assertLess(self.fetch(1), 2.5)
        self.assertEqual(self.site.sent[WIFI_IP], 0)


class NewerInternetCase(RelayCase):
    """Windows prefers IPv6 where there is some, and that can be faster. The sites here answer on ::1 as well."""
    PROGRAM = "epicgameslauncher.exe"

    def setUp(self):
        super().setUp()
        prefers = mock.patch.object(relay, "usual_ip", return_value=PHONE_IP)
        prefers.start()
        self.addCleanup(prefers.stop)
        self.site.also_ipv6()
        self.site.rate = {WIFI_IP: 2 * MB, PHONE_IP: 2 * MB, IPV6: 2 * MB}
        self.plug_in((IPV6,))

    def plug_in(self, ipv6):
        """The phone gets an address of the newer kind while everything is running."""
        self.links = [WIFI, replace(PHONE, ipv6=ipv6)]
        self.until(lambda: any(lane.link.ipv6 == ipv6 for lane in self.relay._lanes.values()), what="the address")

    def where(self):
        return "localhost", super().where()[1]

    def test_is_used_and_counted(self):
        self.fetch(1)
        self.assertEqual(self.site.sent[IPV6], self.SIZE)
        self.until(lambda: self.relay.view().saved.get("phone", 0) > self.SIZE and self.relay.view().phone_data > self.SIZE)
        self.assertNotIn("wifi", self.relay.view().saved)

    def test_the_mobile_data_limit(self):
        self.relay.phone_limit = 1 * MB
        self.fetch(1, tries=5)
        self.assertLess(self.site.sent[IPV6] + self.site.sent[PHONE_IP], 1.8 * MB)
        self.assertGreater(self.site.sent[WIFI_IP], 2 * MB)

    def test_an_address_that_belongs_to_something_else(self):
        """A VPN, for example. Then we stay with the connection we have chosen."""
        self.plug_in(("fd00::1",))
        self.fetch(1)
        self.assertEqual(self.site.sent[PHONE_IP], self.SIZE)

    def test_a_game_store_with_many_connections(self):
        self.program = "steam.exe"
        self.fetch(8)
        self.assertGreater(self.site.sent[WIFI_IP], 0.3 * self.SIZE)
        self.assertGreater(self.site.sent[IPV6], 0.3 * self.SIZE)
        self.assertEqual(self.site.sent[PHONE_IP], 0)


class ManyKindsOfProgramsCase(RelayCase):
    """Windows itself uses the first address of this computer in these tests, which plays the WiFi."""
    PROGRAM = "chrome.exe"

    def test_browsers_stay_on_the_usual_connection(self):
        self.fetch(8)
        self.assertEqual(self.shares(), (1, 0))
        saved = self.relay.view().saved
        self.until(lambda: self.relay.view().saved.get("wifi", 0) > self.SIZE, what=f"it to be counted, {saved}")

    def test_windows_itself_too(self):
        for name in ("", "svchost.exe"):
            self.program = name
            self.fetch(8, tunnel=False)
        self.assertEqual(self.shares(), (1, 0))

    def test_an_unknown_program_is_left_alone_until_it_downloads_in_parts(self):
        self.program = "chatty.exe"
        self.fetch(2)
        self.assertEqual(self.shares(), (1, 0))
        self.assertLess(self.fetch(8), 2.8)
        self.assertGreater(self.shares()[1], 0.15)

    def test_turned_off_it_changes_nothing(self):
        self.program = "steam.exe"
        self.relay.on = False
        self.until(lambda: not self.relay.view().on)
        self.fetch(8)
        self.assertEqual(self.shares(), (1, 0))

    def test_turning_it_off_ends_what_went_another_way(self):
        self.program = "steam.exe"
        worker = threading.Thread(target=self.fetch, args=(8,), kwargs={"tries": 5}, daemon=True)
        worker.start()
        self.until(lambda: self.site.sent[PHONE_IP] > 0.3 * MB)
        with mock.patch.object(relay, "usual_ip", return_value=WIFI_IP):
            self.relay.on = False
            self.until(lambda: not self.site.active[PHONE_IP], within=2, what="the phone to be left alone")
        worker.join(20)
        self.assertFalse(worker.is_alive())

    def test_sites_in_a_private_network(self):
        """Only Windows knows the way to those. A VPN may lead there."""
        self.program = "steam.exe"
        here = socket.gethostbyname(socket.gethostname())
        with socket.create_server((here, 0)) as door:
            browser = http.client.HTTPConnection("127.0.0.1", self.relay.port, timeout=5)
            browser.set_tunnel(here, door.getsockname()[1])
            browser.connect()
            visitor, address = door.accept()
            visitor.close()
        self.assertEqual(address[0], here)

    def test_sites_in_the_newer_half_of_the_internet(self):
        self.program = "steam.exe"
        with socket.create_server(("::1", 0), family=socket.AF_INET6) as door:
            line = socket.create_connection(("127.0.0.1", self.relay.port), timeout=5)
            self.addCleanup(line.close)
            line.sendall(f"CONNECT [::1]:{door.getsockname()[1]} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
            door.accept()[0].close()
            self.assertIn(b" 200 ", line.recv(100))


class ScriptCase(RelayCase):
    """The script that tells programs to come to the relay."""

    def ask_windows(self, url):
        """What Windows makes of the script, for an address. Changes no setting."""
        class Options(ctypes.Structure):
            _fields_ = [("flags", ctypes.c_uint32), ("detect", ctypes.c_uint32), ("url", ctypes.c_wchar_p), ("_", ctypes.c_void_p), ("__", ctypes.c_uint32), ("log_on", ctypes.c_int)]

        class Answer(ctypes.Structure):
            _fields_ = [("kind", ctypes.c_uint32), ("proxy", ctypes.c_wchar_p), ("bypass", ctypes.c_wchar_p)]

        winhttp = ctypes.WinDLL("winhttp")
        winhttp.WinHttpOpen.restype = ctypes.c_void_p
        session = ctypes.c_void_p(winhttp.WinHttpOpen("test", 1, None, None, 0))
        options, answer = Options(2, 0, self.relay.script, None, 0, 0), Answer()
        self.assertTrue(winhttp.WinHttpGetProxyForUrl(session, url, ctypes.byref(options), ctypes.byref(answer)), ctypes.WinError())
        return answer.proxy

    def test_only_game_stores_come_here(self):
        """Programs from the Microsoft Store may not talk to us. They would wait 21 seconds before they go directly."""
        self.program = ""                                   # Windows reads it for most programs
        here = f"127.0.0.1:{self.relay.port}"
        for host in (
            "cache3-bom2.steamcontent.com", "steampipe.akamaized.net", "fastly.cdn.steampipe.steamcontent.com", "api.steampowered.com", "client-update.steamstatic.com",
            "epicgames-download1.akamaized.net", "egdownload.fastly-edge.com", "egs-cloudfront-chunks.epicgamescdn.com",
            "level3.blizzard.com", "lol.dyn.riotcdn.net", "gog-cdn-fastly.gog.com", "static3.cdn.ubi.com", "origin-a.akamaihd.net",
        ):
            self.assertEqual(self.ask_windows(f"https://{host}/x"), here, host)
        for host in ("example.com", "www.google.com", "storeedgefd.dsp.mp.microsoft.com", "assets1.xboxlive.com", "web.whatsapp.com", "sbi.co.in", "gogle.com"):
            self.assertIsNone(self.ask_windows(f"https://{host}/x"), host)

    def test_every_program_if_the_user_wants_that(self):
        self.program, before = "", self.relay.script
        self.relay.everything = True
        self.assertNotEqual(self.relay.script, before)      # Windows remembers scripts by their address
        here = f"127.0.0.1:{self.relay.port}"
        for address in ("http://cache1.example.com/depot/1", "https://example.com/", "http://172.40.0.1/"):
            self.assertEqual(self.ask_windows(address), here, address)
        for address in ("http://localhost:3000/", "http://127.0.0.1/", "http://10.0.0.5/", "http://192.168.1.1/", "http://172.20.1.1/", "http://printer/", "http://nas.local/", "http://[fe80::1]/"):
            self.assertIsNone(self.ask_windows(address), address)

    def read_script(self):
        browser = http.client.HTTPConnection("127.0.0.1", self.relay.port, timeout=10)
        browser.request("GET", self.relay.script.split(str(self.relay.port))[1])
        answer = browser.getresponse()
        self.assertEqual((answer.status, answer.headers["Content-Type"]), (200, "application/x-ns-proxy-autoconfig"))
        return answer.read().decode()

    def test_browsers_are_told_to_go_directly(self):
        for name in ("zen.exe", "chrome.exe", "cursor.exe", "something-new.exe"):
            self.program = name
            self.assertNotIn("PROXY", self.read_script(), name)
        for name in ("", "svchost.exe", "steam.exe", "epicgameslauncher.exe"):
            self.program = name
            self.assertIn("PROXY", self.read_script(), name)

    def test_is_new_every_time(self):
        """Windows remembers scripts by their address."""
        before = self.relay.script
        self.relay.on = False
        self.relay.on = True
        self.until(lambda: self.relay.script != before)

    def test_off_means_directly(self):
        self.relay.on = False
        self.until(lambda: not self.relay.view().on)
        self.program = ""
        self.assertNotIn("PROXY", self.read_script())


class TroubleCase(RelayCase):
    def test_phone_is_unplugged_and_comes_back(self):
        worker = threading.Thread(target=self.fetch, args=(8,), kwargs={"tries": 5}, daemon=True)
        worker.start()
        self.until(lambda: self.site.sent[PHONE_IP] > 0.5 * MB)
        self.links = [WIFI]
        self.until(lambda: self.states() == ["on"], within=3)
        self.until(lambda: not self.site.active[PHONE_IP], within=3, what="its connections to be cut")
        worker.join(20)
        self.assertFalse(worker.is_alive())
        before = self.site.sent[PHONE_IP]
        self.links = [WIFI, PHONE]
        self.until(lambda: self.states() == ["on", "on"], within=4)
        self.fetch(8)
        self.assertGreater(self.site.sent[PHONE_IP], before + 1 * MB)

    def test_a_site_that_is_blocked_on_one_connection(self):
        """A hostel firewall hangs up as soon as it sees where you are going. The program must not notice."""
        self.site.unplugged = {WIFI_IP}
        with mock.patch.object(Relay, "_check", self.no_checks):
            self.fetch(8)
            self.assertEqual(self.shares(), (0, 1))
            before = self.site.accepted[WIFI_IP]
            self.fetch(8)
            self.assertEqual(self.site.accepted[WIFI_IP], before, "it should remember")

    def test_a_blocked_site_gets_another_chance(self):
        self.site.unplugged = {WIFI_IP}
        with mock.patch.object(Relay, "_check", self.no_checks), mock.patch.object(relay, "PAUSES", (1, 2)):
            self.fetch(8)
            self.assertEqual(self.shares(), (0, 1))
            self.site.unplugged = set()
            time.sleep(1.1)
            self.fetch(8)
        self.assertGreater(self.shares()[0], 0.15)

    def test_a_site_that_is_down_is_not_a_blocked_one(self):
        self.site.unplugged = {WIFI_IP, PHONE_IP}
        with mock.patch.object(Relay, "_check", self.no_checks):
            with self.assertRaises((OSError, http.client.HTTPException)):
                self.ask(self.connect())
            self.site.unplugged = set()
            self.assertLess(self.fetch(8), 2.8)
        self.assertGreater(min(self.shares()), 0.3)

    def test_a_slow_moment_is_not_a_block(self):
        """On weak WiFi one connection may hang while others still bring something. WiFi must stay in use."""
        calm = threading.Event()
        self.addCleanup(calm.set)

        def talk(site, visitor):
            question = site.question(visitor)
            if b"/hangs" in question and visitor.getpeername()[0] == WIFI_IP:
                calm.wait(10)
                return
            visitor.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\nConnection: close\r\n\r\n")
            for _ in range(10):
                visitor.sendall(b"x" * 100)
                if calm.wait(0.2):
                    return

        site = RawSite(self, talk)
        with mock.patch.object(relay, "PATIENCE", 0.8), socket.create_connection(("127.0.0.1", self.relay.port), timeout=10) as busy:
            busy.sendall(f"GET http://127.0.0.1:{site.port}/fine HTTP/1.1\r\nHost: x\r\n\r\n".encode())
            self.assertIn(b"200 OK", busy.recv(1000))                       # the first one goes over WiFi
            with mock.patch.object(Relay, "_others", lambda relay, lane, flow, now: lane.link.kind == "phone"):
                got = talk_to(self.relay.port, f"GET http://127.0.0.1:{site.port}/hangs HTTP/1.1\r\nHost: x\r\n\r\n".encode(), 10**6)
        self.assertTrue(got.endswith(b"x" * 1000))
        self.assertEqual([lane.blocked for lane in self.relay._lanes.values()], [{}, {}])

    def test_a_firewall_that_answers_with_an_alert(self):
        """Encryption begins with a hello. Some firewalls send an alert back when they don't like the name in it."""
        def talk(site, visitor):
            site.heard.append(visitor.recv(1000))
            visitor.sendall(b"\x15\x03\x03\x00\x02\x02\x28" if visitor.getpeername()[0] == WIFI_IP else b"\x16\x03\x03 hello yourself")

        site = RawSite(self, talk)
        line = socket.create_connection(("127.0.0.1", self.relay.port), timeout=10)
        self.addCleanup(line.close)
        line.sendall(f"CONNECT 127.0.0.1:{site.port} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        self.assertIn(b" 200 ", line.recv(100))
        line.sendall(b"\x16\x03\x01 hello")
        self.assertEqual(line.recv(100), b"\x16\x03\x03 hello yourself")
        self.assertEqual(site.heard, [b"\x16\x03\x01 hello"] * 2)

    def test_also_without_encryption(self):
        self.site.unplugged = {WIFI_IP}
        with mock.patch.object(Relay, "_check", self.no_checks):
            self.fetch(8, tunnel=False)
        self.assertEqual(self.shares(), (0, 1))

    def test_a_site_that_never_answers_on_one_connection(self):
        self.site.mute = {WIFI_IP}
        with mock.patch.object(Relay, "_check", self.no_checks), mock.patch.object(relay, "PATIENCE", 0.5):
            self.assertLess(self.fetch(8), 6)
        self.assertEqual(self.shares(), (0, 1))

    @staticmethod
    async def no_checks(self, lane):
        """The connection itself is fine."""
        lane.check = None

    def test_wifi_that_wants_you_to_log_in(self):
        self.relay.stop()
        self.site.login_page = {WIFI_IP}
        self.relay = self.open()
        self.relay.on = True
        self.until(lambda: self.states() == ["login", "on"], what="the login page")
        self.fetch(8)
        self.assertEqual(self.shares(), (0, 1))
        self.site.login_page = set()                        # logged in
        self.until(lambda: self.states() == ["on", "on"], within=6, what="WiFi to be used")

    def test_the_login_runs_out_in_the_middle(self):
        """Then every answer on that connection is a login page. The store must not get to see it."""
        worker = threading.Thread(target=self.fetch, args=(8,), kwargs={"tunnel": False}, daemon=True)
        worker.start()
        self.until(lambda: self.site.sent[WIFI_IP] > 0.3 * MB)
        self.site.login_page = {WIFI_IP}
        self.until(lambda: self.states() == ["login", "on"], within=5)
        worker.join(20)
        self.assertFalse(worker.is_alive())

    def test_a_connection_without_internet(self):
        self.site.rate = {}
        self.fetch(8)
        self.site.mute = {PHONE_IP}
        with mock.patch.object(relay, "PATIENCE", 1), mock.patch.object(relay, "SUSPICIOUS", 1), mock.patch.object(relay, "CHECK_TIME", 0.5):
            self.fetch(8, tries=4)
            self.until(lambda: self.states() == ["on", "silent"], within=6)
            self.site.mute = set()
            self.until(lambda: self.states() == ["on", "on"], within=6, what="the phone to be used again")

    def test_nothing_works(self):
        """Then it is as if TwoLane weren't there: Windows tries its best."""
        self.relay.stop()
        self.site.login_page, self.links = {PHONE_IP}, [PHONE]
        self.relay = self.open()
        self.relay.on = True
        self.until(lambda: self.states() == ["login"], within=5)
        self.assertEqual(self.ask(self.connect())[1], self.data)
        self.assertEqual(self.shares(), (1, 0))


class LimitCase(RelayCase):
    def test_stops_using_the_phone(self):
        self.relay.phone_limit = 1 * MB
        self.fetch(8, tries=5)
        self.assertLess(self.site.sent[PHONE_IP], 1.6 * MB)
        self.assertEqual(self.states(), ["on", "limit"])
        self.assertLess(self.relay.view().phone_data, 1.6 * MB)
        self.relay.phone_limit = None
        self.until(lambda: self.states() == ["on", "on"])

    def test_without_wifi_a_game_store_has_to_wait(self):
        self.links = [PHONE]
        self.until(lambda: self.states() == ["on"])
        self.relay.phone_limit = 1
        self.site.sent.clear()
        with mock.patch.object(relay, "usual_ip", return_value=PHONE_IP), self.assertRaises((OSError, http.client.HTTPException)):
            for _ in range(20):
                self.ask(self.connect(), Range="bytes=0-9999")
                time.sleep(0.1)
        self.assertLess(self.site.sent[PHONE_IP], 0.1 * MB)

    def test_turning_it_on_again_starts_counting_again(self):
        self.fetch(8)
        self.until(lambda: self.relay.view().phone_data > 1 * MB)
        self.relay.on = False
        self.relay.on = True
        self.until(lambda: self.relay.view().phone_data < 0.1 * MB)


class LifeCase(RelayCase):
    def test_takes_another_door_when_the_usual_one_is_taken(self):
        with socket.create_server(("127.0.0.1", 0)) as other:
            taken = other.getsockname()[1]
            second = self.open(port=taken)
        self.assertNotEqual(second.port, taken)
        self.assertEqual(self.ask(self.connect(), "/check"), (200, b"all is well"))

    def test_only_listens_to_this_computer(self):
        outside = socket.gethostbyname(socket.gethostname())
        self.assertNotEqual(outside, "127.0.0.1")
        with self.assertRaises(OSError):
            socket.create_connection((outside, self.relay.port), timeout=2)

    def test_stops_in_the_middle_of_a_download(self):
        browser = self.connect()
        browser.request("GET", self.site.path)
        answer = browser.getresponse()
        answer.read(1000)
        threads, began = threading.active_count(), time.monotonic()
        self.relay.stop()
        self.assertLess(time.monotonic() - began, 2)
        with self.assertRaises((OSError, http.client.HTTPException)):
            answer.read()
        self.until(lambda: not self.site.active[WIFI_IP] and not self.site.active[PHONE_IP], what="the site to notice")
        self.assertLess(threading.active_count(), threads)
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", self.relay.port), timeout=3)

    def test_survives_rude_visitors(self):
        """Python's own server on Windows closes for good when somebody hangs up before it says hello."""
        def rude():
            for _ in range(100):
                with socket.socket() as visitor:
                    visitor.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("HH", 1, 0))
                    visitor.connect(("127.0.0.1", self.relay.port))

        visitors = [threading.Thread(target=rude) for _ in range(5)]
        for visitor in visitors:
            visitor.start()
        for visitor in visitors:
            visitor.join()
        self.assertEqual(self.ask(self.connect(), "/check"), (200, b"all is well"))

    def test_nothing_is_left_when_programs_hang_up(self):
        for _ in range(30):
            browser = self.connect()
            browser.request("GET", self.site.path)
            browser.getresponse().read(1000)
            browser.close()
        self.until(lambda: not self.site.active[WIFI_IP] + self.site.active[PHONE_IP], what="the site to notice")
        self.until(lambda: not self.relay.open_connections, what="the relay to forget them")

    def test_remembers_who_came_by(self):
        self.ask(self.connect(), "/check")
        self.assertEqual(self.relay.users(), {Program(77, "steam.exe")})


def talk_to(port, words, want):
    """Says something to a program and returns the answer, once `want` bytes are in or it hangs up."""
    with socket.create_connection(("127.0.0.1", port), timeout=10) as line:
        line.sendall(words)
        got = b""
        while len(got) < want:
            more = line.recv(65536)
            if not more:
                break
            got += more
        return got


class RawSite:
    """A website that says exactly what a test wants, and remembers what it was asked."""

    def __init__(self, test, talk):
        self.heard, self.talk = [], talk
        self.door = socket.create_server(("127.0.0.1", 0), backlog=16)
        self.port = self.door.getsockname()[1]
        test.addCleanup(self.door.close)
        threading.Thread(target=self._open_up, daemon=True).start()

    def _open_up(self):
        while True:
            try:
                visitor = self.door.accept()[0]
            except OSError:
                return
            visitor.settimeout(10)
            threading.Thread(target=self._talk, args=(visitor,), daemon=True).start()

    def _talk(self, visitor):
        with visitor:
            try:
                self.talk(self, visitor)
            except OSError:
                pass

    def question(self, visitor):
        """The next question, up to its empty line. Empty if the visitor hung up."""
        words = b""
        while not words.endswith(b"\r\n\r\n"):
            more = visitor.recv(1)
            if not more:
                return b""
            words += more
        self.heard.append(words)
        return words


class ManyKindsOfAnswersCase(RelayCase):
    """Http has many corners. Bytes in must be bytes out."""
    SIZE = 1000

    def test_asks_the_way_a_site_expects(self):
        def talk(site, visitor):
            site.question(visitor)
            visitor.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")

        site = RawSite(self, talk)
        question = f"GET http://127.0.0.1:{site.port}/a/../b?c=1&d=%20x HTTP/1.1\r\nHost: 127.0.0.1:{site.port}\r\nProxy-Connection: keep-alive\r\nX-Odd: \xe9\r\n\r\n".encode("latin-1")
        self.assertEqual(talk_to(self.relay.port, question, 40), b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        self.assertEqual(site.heard[0], f"GET /a/../b?c=1&d=%20x HTTP/1.1\r\nHost: 127.0.0.1:{site.port}\r\nX-Odd: \xe9\r\n\r\n".encode("latin-1"))
        talk_to(self.relay.port, f"GET http://127.0.0.1:{site.port} HTTP/1.1\r\nHost: x\r\n\r\n".encode(), 40)
        self.assertTrue(site.heard[1].startswith(b"GET / HTTP/1.1\r\n"))

    def test_two_questions_in_a_row(self):
        """For every way an answer can end, the next one must still be understood."""
        kinds = {
            "length": b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nhello",
            "nothing": b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n",
            "parts": b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n3;note=x\r\nyou\r\n0\r\nX-Sum: 1\r\n\r\n",
            "no content": b"HTTP/1.1 204 No Content\r\n\r\n",
            "not changed": b"HTTP/1.1 304 Not Modified\r\nContent-Length: 99\r\n\r\n",
            "hints first": b"HTTP/1.1 103 Early Hints\r\nLink: x\r\n\r\nHTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok",
            "just looking": b"HTTP/1.1 200 OK\r\nContent-Length: 99\r\n\r\n",
        }
        for name, answer in kinds.items():
            with self.subTest(name):
                def talk(site, visitor):
                    while site.question(visitor):
                        visitor.sendall(answer)

                site = RawSite(self, talk)
                method = "HEAD" if name == "just looking" else "GET"
                question = f"{method} http://127.0.0.1:{site.port}/x HTTP/1.1\r\nHost: x\r\n\r\n".encode()
                self.assertEqual(talk_to(self.relay.port, question * 2, 2 * len(answer)), 2 * answer)
                self.assertEqual(len(site.heard), 2)

    def test_an_answer_that_ends_by_hanging_up(self):
        for first in (b"HTTP/1.1 200 OK\r\n\r\n", b"HTTP/1.0 200 OK\r\n\r\n", b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n"):
            def talk(site, visitor):
                site.question(visitor)
                visitor.sendall(first + b"x" * 300_000)

            site = RawSite(self, talk)
            got = talk_to(self.relay.port, f"GET http://127.0.0.1:{site.port}/x HTTP/1.1\r\nHost: x\r\n\r\n".encode(), 10**9)
            self.assertTrue(got == first + b"x" * 300_000)

    def test_a_site_that_hangs_up_between_questions(self):
        def talk(site, visitor):
            site.question(visitor)
            visitor.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")       # and then it leaves, without a word

        site = RawSite(self, talk)
        with socket.create_connection(("127.0.0.1", self.relay.port), timeout=10) as line:
            for _ in range(4):
                line.sendall(f"GET http://127.0.0.1:{site.port}/x HTTP/1.1\r\nHost: x\r\n\r\n".encode())
                got = b""
                while not got.endswith(b"ok"):
                    more = line.recv(100)
                    self.assertTrue(more, "the relay hung up")
                    got += more
                time.sleep(0.1)

    def test_sending_something(self):
        def talk(site, visitor):
            words = site.question(visitor)
            visitor.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")
            left = int(words.lower().split(b"content-length: ")[1].split(b"\r\n")[0])
            body = b""
            while len(body) < left:
                body += visitor.recv(65536)
            site.heard.append(body)
            visitor.sendall(b"HTTP/1.1 201 Created\r\nConnection: close\r\nContent-Length: 4\r\n\r\ndone")

        site, body = RawSite(self, talk), random.Random(1).randbytes(700_000)
        head = f"POST http://127.0.0.1:{site.port}/up HTTP/1.1\r\nHost: x\r\nExpect: 100-continue\r\nContent-Length: {len(body)}\r\n\r\n".encode()
        with socket.create_connection(("127.0.0.1", self.relay.port), timeout=10) as line:
            line.sendall(head)
            self.assertEqual(line.recv(100), b"HTTP/1.1 100 Continue\r\n\r\n")
            line.sendall(body)
            got = b""
            while more := line.recv(1000):
                got += more
        self.assertTrue(got.endswith(b"\r\n\r\ndone"), got)
        self.assertIn(b"Connection: close\r\n", site.heard[0])
        self.assertTrue(site.heard[1] == body)

    def test_switching_to_another_language(self):
        """Web sockets begin as http."""
        def talk(site, visitor):
            site.question(visitor)
            visitor.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: echo\r\nConnection: Upgrade\r\n\r\n")
            while words := visitor.recv(1000):
                visitor.sendall(words.upper())

        site = RawSite(self, talk)
        with socket.create_connection(("127.0.0.1", self.relay.port), timeout=10) as line:
            line.sendall(f"GET http://127.0.0.1:{site.port}/ws HTTP/1.1\r\nHost: x\r\nConnection: Upgrade\r\nUpgrade: echo\r\n\r\n".encode())
            self.assertIn(b"101 Switching", line.recv(1000))
            line.sendall(b"hello")
            self.assertEqual(line.recv(100), b"HELLO")
        self.assertIn(b"Connection: Upgrade\r\n", site.heard[0])

    def tunnel(self, port):
        line = socket.create_connection(("127.0.0.1", self.relay.port), timeout=10)
        self.addCleanup(line.close)
        line.sendall(f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        words = b""
        while not words.endswith(b"\r\n\r\n"):
            words += line.recv(1)
        self.assertIn(b" 200 ", words)
        return line

    def test_a_server_that_speaks_first(self):
        line = self.tunnel(RawSite(self, lambda site, visitor: visitor.sendall(b"220 welcome")).port)
        self.assertEqual(line.recv(100), b"220 welcome")
        self.assertEqual(line.recv(100), b"")

    def test_a_program_that_is_done_talking_but_still_listens(self):
        def talk(site, visitor):
            while visitor.recv(1000):
                pass
            for _ in range(5):
                visitor.sendall(b"x" * 1000)
                time.sleep(0.05)

        line = self.tunnel(RawSite(self, talk).port)
        line.sendall(b"that was all")
        line.shutdown(socket.SHUT_WR)
        got = b""
        while more := line.recv(10_000):
            got += more
        self.assertEqual(len(got), 5000)

    def test_never_says_something_twice_unless_that_is_harmless(self):
        """An order must not be placed twice because the shop was slow."""
        def talk(site, visitor):
            site.heard.append(visitor.recv(1000))
            time.sleep(1)
            visitor.sendall(b"thanks")

        site = RawSite(self, talk)
        with mock.patch.object(relay, "PATIENCE", 0.2):
            line = self.tunnel(site.port)
            line.sendall(b"POST /order HTTP/1.1\r\n\r\n")
            self.assertEqual(line.recv(100), b"thanks")
        self.assertEqual(len(site.heard), 1)

    def test_nonsense_and_dead_ends(self):
        nowhere = socket.create_server(("127.0.0.1", 0))
        port = nowhere.getsockname()[1]
        nowhere.close()
        for words, status in (
            (b"hello\r\n\r\n", b"400"),
            (b"GET ftp://x/ HTTP/1.1\r\n\r\n", b"400"),
            (b"CONNECT nonsense HTTP/1.1\r\n\r\n", b"400"),
            (f"CONNECT 127.0.0.1:{self.relay.port} HTTP/1.1\r\n\r\n".encode(), b"502"),
            (f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode(), b"502"),
            (f"GET http://127.0.0.1:{port}/ HTTP/1.1\r\nHost: x\r\n\r\n".encode(), b"502"),
            (b"GET / HTTP/1.1\r\n\r\n", b"404"),
        ):
            got = talk_to(self.relay.port, words, 10**6)
            self.assertEqual(got.split(b" ")[1:2], [status], (words, got))


class RelayChaosCase(RelayCase):
    SIZE = 6 * MB

    def test_connections_come_and_go(self):
        """Links drop and return at random while a game store downloads. It retries, and every byte must be right."""
        self.site.rate = {WIFI_IP: 1.5 * MB, PHONE_IP: 1.5 * MB}
        chance, calm = random.Random(3), threading.Event()

        def trouble():
            while not calm.wait(chance.uniform(0.3, 0.8)):
                gone = chance.choice([None, WIFI, PHONE])
                self.links = [link for link in (WIFI, PHONE) if link is not gone]
                self.site.unplugged = {gone.ip} if gone else set()
            self.links, self.site.unplugged = [WIFI, PHONE], set()

        worker = threading.Thread(target=trouble, daemon=True)
        worker.start()
        try:
            self.fetch(10, tunnel=False, tries=60)
        finally:
            calm.set()
            worker.join()
        self.until(lambda: self.states() == ["on", "on"], within=6)
        self.fetch(10)


if __name__ == "__main__":
    unittest.main()
