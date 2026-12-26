"""Tests for the window, by pressing its buttons. It stays off the screen while they run."""
import ctypes
import os
import runpy
import time
import tkinter as tk
import unittest
from unittest import mock

from tests.engine_case import MB, PHONE, WIFI, EngineCase
from tests.fakesite import PHONE_IP
from tests.test_whole import FakeSetting
from twolane import app, settings, words
from twolane.app import App
from twolane.links import Link
from twolane.whole import WholeComputer

STARTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "TwoLane.pyw")


class WordsTest(unittest.TestCase):
    def test_speed(self):
        self.assertEqual(words.mbps(1_875_000), "15.0 Mbps")
        self.assertEqual(words.mbps(40_000_000), "320 Mbps")
        self.assertEqual(words.mbps(0), "0.0 Mbps")
        self.assertEqual(words.mbps(1_906_000, 1_781_000), "29.4 Mbps")      # 15.2 + 14.2, not the exact 29.5
        self.assertEqual(words.megabytes(3_660_000), "3.7 MB/s")

    def test_size(self):
        cases = {0: "0 KB", 900: "1 KB", 64_000: "64 KB", 35_700_000: "36 MB", 999_600_000: "1.0 GB", 4_321_000_000: "4.3 GB"}
        for number, text in cases.items():
            self.assertEqual(words.size(number), text)

    def test_time(self):
        cases = {3: "a few seconds", 42: "40 seconds", 58: "1 minute", 95: "2 minutes", 3500: "58 minutes", 3600: "1 hour", 8100: "2 h 15 min", 360_000: "100 hours"}
        for seconds, text in cases.items():
            self.assertEqual(words.about(seconds), text)


class SettingsTest(EngineCase):
    def test_remembers(self):
        file = os.path.join(self.folder, "deep", "settings.json")
        first = settings.load(file)
        self.assertTrue(os.path.isdir(first.folder))
        self.assertFalse(first.limit_on)
        first.folder, first.limit_on, first.limit_gb = self.folder, True, 0.5
        first.save()
        first.page, first.total_on, first.total_gb, first.everything, first.help_epic = "computer", True, 50, True, True
        first.save()
        again = settings.load(file)
        self.assertEqual((again.folder, again.limit_on, again.limit_gb), (self.folder, True, 0.5))
        self.assertEqual((again.page, again.total_on, again.total_gb, again.everything, again.help_epic), ("computer", True, 50, True, True))

    def test_survives_nonsense(self):
        file = os.path.join(self.folder, "settings.json")
        for text in ("", "[]", '{"folder": 3, "limit_on": "x", "limit_gb": -4, "page": 7, "total_gb": []}', '{"folder": "Q:\\\\gone", "limit_gb": "NaN"}'):
            with open(file, "w") as out:
                out.write(text)
            loaded = settings.load(file)
            self.assertTrue(os.path.isdir(loaded.folder))
            self.assertEqual((loaded.limit_on, loaded.limit_gb), (False, 2.0))
            self.assertEqual((loaded.page, loaded.total_on, loaded.total_gb, loaded.everything, loaded.help_epic), ("file", False, 10.0, False, False))


class MainTest(unittest.TestCase):
    """What happens before the window opens. Nothing here opens one."""

    def main(self, *arguments, open_already=False):
        with (
            mock.patch("twolane.app.sys.argv", ["TwoLane.pyw", *arguments]), mock.patch("twolane.app.windows.Setting") as setting,
            mock.patch("twolane.app.Door", return_value=mock.Mock(somebody_is_in=open_already)), mock.patch("twolane.app.open_window") as window,
        ):
            app.main()
        return setting.return_value.turn_off.call_count, window.call_count

    def test_tidies_up_after_a_crash(self):
        self.assertEqual(self.main(), (1, 1))

    def test_tidies_up_when_windows_starts(self):
        self.assertEqual(self.main("--tidy-up"), (1, 0))

    def test_never_while_it_is_open(self):
        self.assertEqual(self.main("--tidy-up", open_already=True), (0, 0))
        self.assertEqual(self.main(open_already=True), (0, 0))


class DoorTest(unittest.TestCase):
    def test_the_installer_can_see_that_it_is_open(self):
        """It must not replace or remove files that are in use."""
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.OpenMutexW.restype = ctypes.c_void_p
        with mock.patch.object(app, "NAME", f"TwoLane test {os.getpid()}"):
            sign = f"{app.NAME} is running"
            self.assertFalse(kernel32.OpenMutexW(0x100000, False, sign))
            door = app.Door()
            self.assertFalse(door.somebody_is_in)
            self.assertTrue(kernel32.OpenMutexW(0x100000, False, sign))
        with open("installer.iss", encoding="utf-8") as file:
            self.assertIn("CheckForMutexes('{#Name} is running')", file.read())


class StarterTest(unittest.TestCase):
    def test_opens_the_window(self):
        with mock.patch("twolane.app.main") as main:
            runpy.run_path(STARTER)
        main.assert_called_once_with()

    def test_says_why_it_cannot_start(self):
        with mock.patch("twolane.app.main", side_effect=OSError("no screen")), mock.patch.object(ctypes.windll.user32, "MessageBoxW") as box:
            runpy.run_path(STARTER)
        self.assertIn("no screen", box.call_args[0][1])


class WindowCase(EngineCase):
    def setUp(self):
        super().setUp()
        self.memory = os.path.join(self.folder, "memory")
        self.folder = os.path.join(self.folder, "saved here")
        os.mkdir(self.folder)
        self.app = self.open()

    def open(self):
        remembered = settings.load(os.path.join(self.memory, "settings.json"))
        remembered.folder = self.folder
        root = tk.Tk()
        root.geometry("+-4000+100")
        app = App(root, lambda: list(self.links), remembered, self.whole())
        app.oops = self.fail_later
        self.addCleanup(self.shut, app)
        return app

    @property
    def page(self):
        return self.app.file

    def whole(self):
        """A whole-computer mode that doesn't touch this computer."""
        return WholeComputer(lambda: list(self.links), FakeSetting(), (), lambda: set(), 0, (), os.path.join(self.memory, "last-run.txt"))

    def fail_later(self, error):
        self.addCleanup(self.fail, f"the window ran into {error!r}")

    def shut(self, app):
        if app.file.job:
            self.stop(app.file.job)
        app.computer.whole.stop()
        try:
            app.root.destroy()
        except tk.TclError:
            pass

    def pump(self, check, within=15, what="that"):
        end = time.monotonic() + within
        while not check():
            self.assertLess(time.monotonic(), end, f"gave up waiting for {what}. The window says: {self.text()}")
            self.app.root.update()
            time.sleep(0.01)

    def text(self, widget=None):
        """Everything that can be read in the window right now."""
        found = []
        for child in (widget or self.app.root).winfo_children():
            if isinstance(child, tk.Menu) or not child.winfo_manager():
                continue
            if "text" in child.keys():
                found.append(str(child.cget("text")))
            found.append(self.text(child))
        return " | ".join(filter(None, found))

    def says(self, *all_of):
        self.pump(lambda: all(words in self.text() for words in all_of), what=" and ".join(all_of))

    def press(self, label, widget=None):
        """Presses the button with this label, if a user could."""
        for child in (widget or self.app.root).winfo_children():
            if not child.winfo_manager():
                continue
            if isinstance(child, tk.Button) and child.cget("text") == label and str(child.cget("state")) != "disabled":
                child.invoke()
                self.app.root.update()
                return True
            if self.press(label, child):
                return True
        if widget is None:
            self.fail(f"no button {label!r} to press. The window says: {self.text()}")
        return False

    def download(self, url=None):
        self.page.link.set(url or self.site.url)
        self.press("Download")

    def files(self):
        return sorted(os.listdir(self.folder))


class WindowDownloadCase(WindowCase):
    def test_from_link_to_file(self):
        self.download()
        self.says("file.bin", "WiFi", "Phone (USB)", "Together", "of 4 MB", "left")
        self.says("Finished", "on average")
        self.assertEqual(self.files(), ["file.bin"])
        self.assertEqual(self.page.link.get(), "")
        with mock.patch("twolane.file_page.subprocess.Popen") as run:
            self.press("Show in folder")
        self.assertIn(self.page.job.path, run.call_args[0][0])

    def test_the_sum_is_right_at_every_moment(self):
        self.page.limit.text.set("0.001")                          # so that the phone stops half-way
        self.download()
        sums = set()

        def add_up():
            *each, total = [tile.speed.cget("text") for tile in self.page.tiles.each]
            if total != "–":
                numbers = [float(text.split()[0]) for text in each if text != "–"]
                self.assertAlmostEqual(float(total.split()[0]), sum(numbers), places=5, msg=f"{each} = {total}")
                sums.add(len(numbers))
            return self.page.job.state == "done"

        self.pump(add_up)
        self.assertLessEqual({1, 2}, sums)

    def test_explains_a_bad_link(self):
        self.download("hello there")
        self.says("doesn't look like a download link")
        self.download(self.site.root + "/page")
        self.says("copy its link")
        before = len(self.site.requests)
        self.press("Try again")
        self.pump(lambda: len(self.site.requests) > before, what="another try")

    def test_pause_and_resume(self):
        self.download()
        self.pump(lambda: self.page.job.view().done > 1 * MB)
        self.press("Pause")
        self.says("Paused")
        self.assertIn("file.bin.part", self.files())
        self.press("Resume")
        self.says("Finished")
        self.assertEqual(self.files(), ["file.bin"])

    def test_cancel_asks_first(self):
        self.download()
        self.pump(lambda: self.page.job.view().done > 1 * MB)
        with mock.patch("twolane.app.messagebox.askyesno", return_value=False):
            self.press("Cancel")
        self.assertIn(self.page.job.state, ("downloading", "done"))
        with mock.patch("twolane.app.messagebox.askyesno", return_value=True):
            self.press("Cancel")
        self.pump(lambda: self.files() == [], what="the unfinished file to go")
        self.pump(lambda: "file.bin" not in self.text(), what="the window to forget it")

    def test_a_kept_part_can_be_deleted(self):
        self.download()
        self.pump(lambda: self.page.job.view().done > 1 * MB)
        self.press("Pause")
        self.says("Paused")
        with mock.patch("twolane.app.messagebox.askyesno", return_value=True):
            self.press("Delete")
        self.pump(lambda: self.files() == [], what="the unfinished file to go")


class WindowMemoryCase(WindowCase):
    def test_unfinished_downloads_come_back(self):
        self.download()
        self.pump(lambda: self.page.job.view().done > 1 * MB)
        with mock.patch("twolane.app.messagebox.askokcancel", return_value=True):
            self.app.close()
        self.assertEqual(self.files(), ["file.bin.part", "file.bin.part.json"])
        self.app = self.open()
        self.says("Unfinished", "file.bin")
        self.press("Resume")
        self.says("Finished")
        self.assertNotIn("Unfinished", self.text())
        self.assertEqual(self.files(), ["file.bin"])

    def test_closing_can_be_called_off(self):
        self.download()
        self.pump(lambda: self.page.job.view().done > 0.5 * MB)
        with mock.patch("twolane.app.messagebox.askokcancel", return_value=False):
            self.app.close()
        self.says("Finished")

    def test_an_unfinished_download_can_be_deleted(self):
        self.download()
        self.pump(lambda: self.page.job.view().done > 1 * MB)
        self.press("Pause")
        self.says("Paused")
        self.download("not a link")
        self.says("Unfinished")
        with mock.patch("twolane.app.messagebox.askyesno", return_value=True):
            self.press("Delete")
        self.assertEqual(self.files(), [])
        self.assertNotIn("Unfinished", self.text())

    def test_remembers_the_limit(self):
        self.page.limit.text.set("0.5")
        self.app.root.update()
        self.assertTrue(self.page.limit.on.get())
        again = settings.load(os.path.join(self.memory, "settings.json"))
        self.assertEqual((again.limit_on, again.limit_gb), (True, 0.5))


class WindowLimitCase(WindowCase):
    def test_limit_can_change_during_a_download(self):
        self.links = [PHONE]
        self.page.limit.text.set("0,001")                          # 1 MB, with a comma
        self.download()
        self.says("limit", "Raise the limit")
        self.assertLessEqual(self.site.sent[PHONE_IP], 1.02 * MB)
        self.page.limit.text.set("")                               # half-way through typing: the old limit still counts
        self.app.root.update()
        self.assertEqual(self.page.job.phone_limit, 1 * MB)
        self.page.limit.text.set("0.01")
        self.says("Finished")

    def test_will_not_start_without_knowing_the_limit(self):
        self.page.limit.text.set("lots")
        self.download()
        self.says("how many GB")
        self.assertIsNone(self.page.job)
        self.page.limit.on.set(False)
        self.download()
        self.says("Finished")

    def test_unticking_lifts_the_limit(self):
        self.links = [PHONE]
        self.page.limit.text.set("0.001")
        self.download()
        self.says("Raise the limit")
        self.page.limit.on.set(False)
        self.says("Finished")


class WindowConnectionsCase(WindowCase):
    def test_says_what_is_missing(self):
        self.pump(lambda: self.text().count("Connected") == 2)
        self.links = [WIFI]
        self.says("Not connected", "Plug in your phone and turn on USB tethering")
        self.links = [PHONE]
        self.says("Not connected", "Turn on WiFi")
        self.links = []
        self.says("No internet connection")
        self.links = [WIFI, PHONE]
        self.pump(lambda: "Not connected" not in self.text())

    def test_shows_a_cable_too(self):
        self.links = [Link("cable-adapter", "Cable", "cable", "127.0.0.4"), PHONE]
        self.pump(lambda: "Cable" in self.text() and "WiFi" not in self.text(), what="the cable instead of the WiFi")
        self.download()
        self.says("Finished")

    def test_explains_where_to_get_a_link(self):
        self.says("Copy link")
        self.page.link.set(self.site.url)
        self.pump(lambda: "Copy link" not in self.text())

    def test_survives_trouble_reading_the_connections(self):
        self.pump(lambda: self.text().count("Connected") == 2)
        self.app.scan = mock.Mock(side_effect=OSError("no answer from Windows"))
        self.pump(lambda: self.app.scan.call_count >= 2, what="two more looks")
        self.assertEqual(self.text().count("Connected"), 2)

    def test_mentions_a_vpn(self):
        with mock.patch("twolane.app.links.vpn_on", return_value=True):
            self.says("VPN")

    def test_shows_a_problem_with_one_connection(self):
        self.site.login_page = {"127.0.0.1"}
        self.download()
        self.says("Log in to this network first")
        self.says("Finished")


if __name__ == "__main__":
    unittest.main()
