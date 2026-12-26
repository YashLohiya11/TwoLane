"""Tests for the second page of the window: games and apps over both connections."""
import http.client
import threading
import time
import tkinter as tk
import unittest
from unittest import mock

from tests.engine_case import MB, PHONE, WIFI
from tests.fakesite import PHONE_IP, WIFI_IP
from tests.test_app import WindowCase
from tests.test_whole import FakeHelper, FakeSetting, FakeStore
from twolane import settings
from twolane.programs import Program
from twolane.whole import WholeComputer
from twolane.windows import InUse


class ComputerCase(WindowCase):
    """`self.running` is every program in this made-up computer."""
    start_program = None

    def setUp(self):
        self.running, self.next_pid = set(), 1000
        self.steam = FakeStore(self, "Steam", "steam.exe")
        self.epic = FakeStore(self, "Epic Games", "epicgameslauncher.exe", single=True, asks_windows=False)
        self.setting = FakeSetting()
        super().setUp()
        self.press("Games and apps")

    def start(self, name, parent=900):
        self.next_pid += 1
        self.running.add(Program(self.next_pid, name, parent))
        return self.next_pid

    def whole(self):
        made = WholeComputer(
            lambda: list(self.links), self.setting, (self.steam, self.epic), lambda: set(self.running), 0,
            [(self.site.root + "/check", 200, b"all is well")], self.memory + "-last-run.txt", FakeHelper,
        )
        made.relay._who = lambda port, own: self.caller
        return made

    @property
    def computer(self):
        return self.app.computer

    def turn_on(self):
        self.press("Turn on")
        self.pump(lambda: [lane.state for lane in self.computer.whole.view().lanes] == ["on", "on"], what="both connections")

    def fetch(self, name="steam.exe", connections=6, seconds=30):
        """A program downloads in parts until told to stop."""
        self.caller = next((program for program in self.running if program.name == name), Program(1, name))
        self.done = threading.Event()
        self.addCleanup(self.done.set)

        def work():
            while not self.done.is_set():
                browser = http.client.HTTPConnection("127.0.0.1", self.computer.whole.relay.port, timeout=10)
                try:
                    while not self.done.is_set():
                        browser.request("GET", self.site.url, headers={"Range": "bytes=0-199999"})
                        browser.getresponse().read()
                except (OSError, http.client.HTTPException):
                    time.sleep(0.05)
                finally:
                    browser.close()

        for _ in range(connections):
            threading.Thread(target=work, daemon=True).start()


class ComputerPageCase(ComputerCase):
    def test_on_and_off(self):
        self.says("Steam, Epic", "without a link", "WiFi", "Phone (USB)", "Connected", "Turn on")
        self.assertNotIn("Not open", self.text())
        self.press("Turn on")
        self.says("Turn off", "Steam", "Epic Games", "Not open", "Games and apps · on")
        self.assertIsNotNone(self.setting.script)
        self.press("Turn off")
        self.says("Turn on")
        self.assertIsNone(self.setting.script)
        self.assertNotIn("Not open", self.text())
        self.pump(lambda: "· on" not in self.text(), within=1, what="the tab")

    def test_a_game_store_downloads(self):
        self.turn_on()
        self.press("Open")                                      # Steam comes first
        self.assertEqual(self.steam.opened_with, [self.computer.whole.relay.port])
        self.says("Opening…")
        self.fetch()
        self.says("over WiFi and phone", "of mobile data", "so far")
        tiles = [tile.speed.cget("text") for tile in self.computer.tiles.each]
        numbers = [float(text.split()[0]) for text in tiles]
        self.assertAlmostEqual(numbers[2], numbers[0] + numbers[1], places=5)
        self.assertGreater(min(numbers), 0)
        self.done.set()
        self.says("Ready")

    def test_a_store_that_was_open_before(self):
        self.start("epicgameslauncher.exe")
        self.turn_on()
        self.says("Open, but")
        with mock.patch("twolane.app.messagebox.askokcancel", return_value=False):
            self.press("Restart")
        self.assertEqual(self.epic.opened_with, [])
        with mock.patch("twolane.app.messagebox.askokcancel", return_value=True):
            self.press("Restart")
        self.pump(lambda: self.epic.opened_with, what="Epic to open again")

    def test_a_store_that_does_not_close(self):
        self.start("epicgameslauncher.exe")
        self.epic.closes = False
        self.turn_on()
        self.says("Open, but")
        with mock.patch("twolane.app.messagebox.askokcancel", return_value=True), mock.patch("twolane.whole.PATIENCE", 0.3):
            self.press("Restart")
            self.says(self.epic.leaving)

    def test_a_store_that_cannot_be_opened(self):
        self.epic.installed = False
        self.steam.open = mock.Mock(side_effect=PermissionError("not allowed"))
        self.turn_on()
        self.press("Open")
        self.says("couldn't open Steam", "not allowed")

    def test_only_one_connection_is_used(self):
        """The phone was plugged in later, and the store holds on to what it has."""
        self.start("steam.exe")
        self.turn_on()
        with mock.patch("twolane.computer_page.ALONE", 0.5), mock.patch("twolane.relay.Relay._ways", self.only_wifi):
            self.fetch()
            self.says("Downloading over WiFi. Pause and resume")

    def test_epic_uses_only_one(self):
        """That is how it is made. So the user hears what to do about it."""
        self.start("epicgameslauncher.exe")
        self.turn_on()
        with mock.patch("twolane.computer_page.ALONE", 0.5), mock.patch("twolane.relay.Relay._ways", self.only_wifi):
            self.fetch("epicgameslauncher.exe", 1)
            self.says("Downloading over WiFi. Epic uses one connection. To use both, tick the box for Epic above.")
            self.computer.help_epic.set(True)
            self.pump(lambda: "tick the box" not in self.text(), what="the page to notice")
            self.computer.whole.helper.trouble = "it is an update, not a new game"
            self.says("TwoLane can't help with this download: it is an update, not a new game.")
        self.assertNotIn("Pause and resume", self.text())

    def test_the_box_for_epic(self):
        self.says("Use both connections for Epic games", "Epic checks")
        self.assertFalse(self.computer.help_epic.get())
        self.computer.help_epic.set(True)
        self.assertTrue(settings.load(self.app.settings.file).help_epic)
        self.assertIsNone(self.computer.whole.helper)
        self.turn_on()
        self.assertTrue(self.computer.whole.helper.busy)
        self.computer.help_epic.set(False)
        self.assertFalse(self.computer.whole.helper.busy)
        self.assertFalse(settings.load(self.app.settings.file).help_epic)

    @staticmethod
    async def only_wifi(relay, flow, where, open_ones=()):
        return [None]

    def test_other_programs(self):
        self.turn_on()
        self.fetch("fdm.exe")
        self.says("fdm: downloading over WiFi and phone")
        self.assertNotIn(" at ", self.text())

    def test_every_program(self):
        self.turn_on()
        first = self.setting.script
        self.assertFalse(self.computer.whole.relay.everything)
        self.computer.everything.set(True)
        self.assertTrue(self.computer.whole.relay.everything)
        self.assertNotEqual(self.setting.script, first)
        self.assertTrue(settings.load(self.app.settings.file).everything)
        self.setting.problem = OSError("not now")
        self.computer.everything.set(False)
        self.says("not now")

    def test_explains_why_not(self):
        self.setting.problem = InUse("Windows is set up to use a proxy (10.0.0.1:8080).")
        self.press("Turn on")
        self.says("10.0.0.1:8080", "Turn on")
        self.setting.problem = None
        self.press("Turn on")
        self.says("Turn off")
        self.assertNotIn("10.0.0.1:8080", self.text())

    def test_says_what_is_missing(self):
        self.links = [WIFI]
        self.says("Not connected", "Plug in your phone and turn on USB tethering")
        self.turn_on_with_one()
        self.says("Plug in your phone and turn on USB tethering")

    def turn_on_with_one(self):
        self.press("Turn on")
        self.says("Turn off")

    def test_a_login_page(self):
        self.site.login_page = {WIFI_IP}
        self.press("Turn on")
        self.says("Log in to this network first")

    def test_a_vpn(self):
        with mock.patch("twolane.app.links.vpn_on", return_value=True):
            self.says("VPN")

    def test_remembers_the_page_and_the_limit(self):
        self.computer.limit.text.set("25")
        self.app.root.update()
        again = settings.load(self.app.settings.file)
        self.assertEqual((again.page, again.total_on, again.total_gb), ("computer", True, 25))
        self.press("One file")
        self.assertEqual(settings.load(self.app.settings.file).page, "file")
        self.says("Download link")
        self.assertNotIn("without a link", self.text())


class NoEpicCase(ComputerCase):
    def setUp(self):
        real = FakeStore.find
        patch = mock.patch.object(FakeStore, "find", lambda store: None if store.single else real(store))
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()

    def test_no_box_without_epic(self):
        self.says("Speed up all other programs too")
        self.assertNotIn("Epic games", self.text())


class ComputerLimitCase(ComputerCase):
    def test_the_limit(self):
        self.start("steam.exe")
        self.computer.limit.text.set("0.001")
        self.turn_on()
        self.fetch()
        self.says("Reached your data limit")
        self.assertLess(self.site.sent[PHONE_IP], 1.8 * MB)
        self.computer.limit.on.set(False)
        self.pump(lambda: self.site.sent[PHONE_IP] > 2.2 * MB, what="the phone to go on")

    def test_will_not_start_without_knowing_the_limit(self):
        self.computer.limit.text.set("lots")
        self.press("Turn on")
        self.says("how many GB")
        self.assertFalse(self.computer.whole.on)


class ComputerCloseCase(ComputerCase):
    def is_open(self):
        try:
            self.app.root.update()
            return bool(self.app.root.winfo_exists())
        except tk.TclError:
            return False

    def test_off_closes_without_a_question(self):
        self.app.close()
        self.assertFalse(self.is_open())

    def test_on_asks_first(self):
        self.turn_on()
        with mock.patch("twolane.app.messagebox.askokcancel", return_value=False) as question:
            self.app.close()
        self.assertIn("go back to one connection", question.call_args[0][1])
        self.assertTrue(self.computer.whole.on)
        with mock.patch("twolane.app.messagebox.askokcancel", return_value=True):
            self.app.close()
        self.assertFalse(self.is_open())
        self.assertIsNone(self.setting.script)

    def test_stays_in_the_background_while_a_store_needs_it(self):
        self.start("steam.exe")
        self.turn_on()
        self.fetch()
        self.says("over WiFi and phone")
        with mock.patch("twolane.app.messagebox.askokcancel", return_value=True) as question:
            self.app.close()
        self.assertIn("until Steam is closed", question.call_args[0][1])
        self.assertTrue(self.is_open())
        self.assertEqual(self.app.root.state(), "withdrawn")
        self.assertIsNone(self.setting.script)
        before = sum(self.site.sent.values())
        self.pump(lambda: sum(self.site.sent.values()) > before + 1 * MB, what="Steam to go on downloading")
        self.app.come_back()                                    # the user opens TwoLane again
        self.says("Turn on")
        self.assertEqual(self.app.root.state(), "normal")
        self.app.close()                                        # off already, so there is nothing to ask
        self.assertEqual(self.app.root.state(), "withdrawn")
        self.done.set()
        self.running = set()
        end = time.monotonic() + 5
        while self.is_open():
            self.assertLess(time.monotonic(), end, "it should close by itself now")
            time.sleep(0.02)

    def test_windows_shuts_down(self):
        self.turn_on()
        self.app.shutting_down()
        self.assertIsNone(self.setting.script)


del WindowCase          # its own tests run in their own file

if __name__ == "__main__":
    unittest.main()
