"""Tests for the whole-computer mode: relay, Windows setting and game stores together. Stores are made up here."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from tests.engine_case import PHONE, WIFI
from twolane import programs, whole
from twolane.programs import Program
from twolane.whole import WholeComputer
from twolane.windows import InUse


class FakeSetting:
    def __init__(self):
        self.script, self.problem = None, None

    def turn_on(self, script):
        if self.problem:
            raise self.problem
        self.script = script

    def turn_off(self):
        self.script = None


class FakeStore:
    """A store that opens and closes in this test's own list of programs."""

    def __init__(self, computer, name, file, single=False, asks_windows=True):
        self.computer, self.name, self.file, self.single, self.asks_windows = computer, name, file, single, asks_windows
        self.leaving = f"Close {name} yourself"
        self.installed = self.closes = True
        self.opened_with = []

    def find(self):
        return self.installed or None

    def open(self, port):
        self.opened_with.append(port)
        self.computer.start(self.file)

    def close(self, pids):
        if self.closes:
            self.computer.running = {program for program in self.computer.running if program.name != self.file}


class FakeHelper:
    """Instead of the real one, which would look at what Epic is doing on this computer."""

    def __init__(self, relay, before=None):
        self.before, self.busy, self.trouble = before, False, ""

    def start(self):
        self.busy = True
        return self

    def stop(self):
        self.busy = False

    def story(self):
        return "Helping Epic: a long story."


class WholeCase(unittest.TestCase):
    def setUp(self):
        self.running, self.next_pid = {Program(4, "system"), Program(900, "explorer.exe", 4)}, 1000
        self.steam = FakeStore(self, "Steam", "steam.exe")
        self.epic = FakeStore(self, "Epic Games", "epicgameslauncher.exe", single=True, asks_windows=False)
        self.setting = FakeSetting()
        self.folder = tempfile.mkdtemp(prefix="two lane test ")
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.whole = WholeComputer(
            scan=lambda: [WIFI, PHONE], setting=self.setting, stores=(self.steam, self.epic),
            running=lambda: set(self.running), port=0, checks=(), journal=os.path.join(self.folder, "last-run.txt"), helper=FakeHelper,
        )
        self.addCleanup(self.whole.stop)

    def start(self, name, parent=900):
        self.next_pid += 1
        self.running.add(Program(self.next_pid, name, parent))
        return self.next_pid

    def comes_by(self, pid, name):
        """As if this program had used the relay."""
        self.whole.relay._users.add(Program(pid, name))

    def states(self):
        self.whole.look(force=True)
        return {view.store.name: view.state for view in self.whole.stores()}


class TurnOnCase(WholeCase):
    def test_on_and_off(self):
        self.assertFalse(self.whole.on)
        self.whole.turn_on()
        self.assertTrue(self.whole.on)
        self.assertTrue(self.setting.script.startswith(f"http://127.0.0.1:{self.whole.relay.port}/"))
        self.whole.turn_off()
        self.assertFalse(self.whole.on)
        self.assertIsNone(self.setting.script)
        first = self.whole.relay.port
        self.whole.turn_on()
        self.assertEqual(self.whole.relay.port, first)          # programs still know this one

    def test_every_program(self):
        self.whole.everything = True
        self.assertIsNone(self.setting.script)                  # it isn't on yet
        self.whole.turn_on()
        first = self.setting.script
        self.whole.everything = True
        self.assertEqual(self.setting.script, first)
        self.whole.everything = False
        self.assertNotEqual(self.setting.script, first)
        self.assertEqual(self.setting.script, self.whole.relay.script)
        self.assertFalse(self.whole.relay.everything)

    def test_a_proxy_in_use(self):
        self.setting.problem = InUse("Windows is set up to use a proxy")
        with self.assertRaises(InUse):
            self.whole.turn_on()
        self.assertFalse(self.whole.on)

    def test_the_relay_breaks_down(self):
        """It never should. But if it does, nothing may be sent to it any more."""
        self.whole.turn_on()
        with mock.patch("threading.excepthook"):
            self.whole.relay._loop.call_soon_threadsafe(self.whole.relay._loop.stop)
            self.whole.relay._thread.join(5)
        self.whole.look(force=True)
        self.assertFalse(self.whole.on)
        self.assertIsNone(self.setting.script)
        self.whole.turn_on()
        self.assertTrue(self.whole.relay.alive)

    def test_off_even_if_windows_refuses(self):
        self.whole.turn_on()
        with mock.patch.object(self.setting, "turn_off", side_effect=OSError("no")), self.assertRaises(OSError):
            self.whole.turn_off()
        self.assertFalse(self.whole.on)


class StoresCase(WholeCase):
    def setUp(self):
        super().setUp()
        self.whole.turn_on()

    def test_only_installed_ones(self):
        self.epic.installed = False
        self.assertEqual(self.states(), {"Steam": "closed"})

    def test_open(self):
        self.whole.open(self.epic)
        self.assertEqual(self.epic.opened_with, [self.whole.relay.port])
        self.assertEqual(self.states(), {"Steam": "closed", "Epic Games": "opening"})
        self.comes_by(self.next_pid, "epicgameslauncher.exe")
        self.assertEqual(self.states(), {"Steam": "closed", "Epic Games": "ready"})
        self.running = set()
        self.assertEqual(self.states(), {"Steam": "closed", "Epic Games": "closed"})

    def test_a_store_that_was_open_before(self):
        self.start("steam.exe")
        self.assertEqual(self.states()["Steam"], "outside")
        old = self.next_pid
        self.whole.restart(self.steam)
        self.until(lambda: self.states()["Steam"] == "opening")
        self.assertEqual(self.steam.opened_with, [self.whole.relay.port])
        self.assertNotIn(old, {program.pid for program in self.running})
        self.comes_by(self.next_pid, "steam.exe")
        self.assertEqual(self.states()["Steam"], "ready")

    def test_a_store_that_does_not_close(self):
        self.start("epicgameslauncher.exe")
        self.epic.closes = False
        with mock.patch.object(whole, "PATIENCE", 0.2), mock.patch.object(whole, "GIVE_UP", 1.0):
            self.whole.restart(self.epic)
            self.assertEqual(self.states()["Epic Games"], "closing")
            self.until(lambda: self.states()["Epic Games"] == "stuck")
            self.running = {program for program in self.running if program.name != self.epic.file}    # the user does it
            self.assertEqual(self.states()["Epic Games"], "opening")
            self.assertEqual(len(self.epic.opened_with), 1)
            self.comes_by(self.next_pid, "epicgameslauncher.exe")
            self.states()
            self.whole.restart(self.epic)
            self.until(lambda: self.states()["Epic Games"] == "ready")        # it is no longer waited for
        self.assertEqual(len(self.epic.opened_with), 1)

    def test_an_old_pid_means_nothing(self):
        self.comes_by(5555, "steam.exe")
        self.start("steam.exe")
        self.assertEqual(self.states()["Steam"], "outside")

    def test_a_store_that_cannot_be_opened(self):
        self.epic.open = mock.Mock(side_effect=FileNotFoundError("gone"))
        with self.assertRaises(OSError):
            self.whole.open(self.epic)
        self.assertEqual(self.states()["Epic Games"], "closed")

    def until(self, check, within=5):
        end = time.monotonic() + within
        while not check():
            self.assertLess(time.monotonic(), end, self.states())
            time.sleep(0.02)


class EpicHelpCase(WholeCase):
    """When Epic gets help. What the help does is tested in its own file."""

    def test_only_if_wanted(self):
        self.whole.turn_on()
        self.assertIsNone(self.whole.helper)
        self.whole.help_epic = True
        first = self.whole.helper
        self.assertTrue(first.busy)
        self.whole.help_epic = False
        self.assertFalse(first.busy)
        self.whole.help_epic = True
        self.assertTrue(self.whole.helper.busy)
        self.assertIs(self.whole.helper.before, first)      # so it still knows what the first one brought

    def test_comes_and_goes_with_the_rest(self):
        self.whole.help_epic = True
        self.assertIsNone(self.whole.helper)                # it isn't on yet
        self.whole.turn_on()
        self.assertTrue(self.whole.helper.busy)
        self.whole.turn_off()
        self.assertFalse(self.whole.helper.busy)
        self.whole.turn_on()
        self.assertTrue(self.whole.helper.busy)
        self.whole.stop()
        self.assertFalse(self.whole.helper.busy)

    def test_not_if_it_cannot_be_turned_on(self):
        self.whole.help_epic = True
        self.setting.problem = InUse("Windows is set up to use a proxy")
        with self.assertRaises(InUse):
            self.whole.turn_on()
        self.assertIsNone(self.whole.helper)

    def test_says_why_not(self):
        self.assertEqual(self.whole.trouble, "")
        self.whole.help_epic = True
        self.whole.turn_on()
        self.whole.helper.trouble = "it is an update"
        self.assertEqual(self.whole.trouble, "it is an update")
        self.whole.turn_off()
        self.assertEqual(self.whole.trouble, "")

    def test_only_if_epic_is_there(self):
        self.assertTrue(self.whole.has_epic)
        self.epic.installed = False
        self.assertFalse(self.whole.has_epic)

    def test_the_journal(self):
        self.whole.help_epic = True
        self.whole.turn_on()
        self.whole.turn_off()
        with open(os.path.join(self.folder, "last-run.txt"), encoding="utf-8") as file:
            self.assertIn("a long story", file.read())


class LeavingCase(WholeCase):
    """Some programs can't do without the relay any more. TwoLane must not leave before they do."""

    def setUp(self):
        super().setUp()
        self.whole.turn_on()

    def needed_by(self):
        self.whole.look(force=True)
        return self.whole.needed_by()

    def test_nobody(self):
        self.start("steam.exe")                             # open, but it never came by
        self.comes_by(900, "explorer.exe")                  # does what Windows says at any moment
        self.assertEqual(self.needed_by(), [])

    def test_stores(self):
        self.comes_by(self.start("steam.exe"), "steam.exe")
        self.assertEqual(self.needed_by(), ["Steam"])
        self.comes_by(self.start("epicgameslauncher.exe"), "epicgameslauncher.exe")
        self.assertEqual(self.needed_by(), ["Epic Games", "Steam"])
        self.running = set()
        self.assertEqual(self.needed_by(), [])

    def test_games_opened_by_epic(self):
        """They get Epic's settings, and with them the way through the relay."""
        epic = self.start("epicgameslauncher.exe")
        self.comes_by(epic, "epicgameslauncher.exe")
        helper = self.start("starter.exe", epic)
        self.whole.look(force=True)
        game = self.start("fine-game.exe", helper)
        self.comes_by(game, "fine-game.exe")
        self.whole.look(force=True)
        self.running = {program for program in self.running if program.pid == game}
        self.assertEqual(self.needed_by(), ["fine-game"])

    def test_the_journal(self):
        self.whole.relay.journal.append("12:00:00 steam.exe somewhere.example:443 over WiFi")
        self.whole.turn_off()
        with open(os.path.join(self.folder, "last-run.txt"), encoding="utf-8") as file:
            self.assertIn("somewhere.example", file.read())


class CloseTest(unittest.TestCase):
    """Closing a real program the polite way. It is a small window made for this."""
    WINDOW = """if True:
        import sys, tkinter
        root = tkinter.Tk(); root.geometry("+-3000+50")
        root.protocol("WM_SAVE_YOURSELF", lambda: root.after(50, root.destroy))     # what Windows asks before it shuts down
        root.protocol("WM_DELETE_WINDOW", root.withdraw)                            # hides next to the clock, like Epic
        root.after(20000, root.destroy)
        print("open", flush=True)
        root.mainloop()
        print("closed properly", flush=True)
    """

    def test_ask_to_close(self):
        window = subprocess.Popen([sys.executable, "-c", self.WINDOW], stdout=subprocess.PIPE, text=True)
        self.addCleanup(window.stdout.close)
        self.addCleanup(window.kill)
        self.assertEqual(window.stdout.readline(), "open\n")
        time.sleep(0.3)
        programs.ask_to_close({window.pid})
        self.assertEqual(window.stdout.readline(), "closed properly\n")
        self.assertEqual(window.wait(5), 0)

    def test_already_gone(self):
        window = subprocess.Popen([sys.executable, "-c", "pass"])
        window.wait()
        programs.ask_to_close({window.pid})
        programs.ask_to_close(set())


if __name__ == "__main__":
    unittest.main()
