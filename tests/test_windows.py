"""Tests for the one setting of Windows that TwoLane changes. They use a made-up Windows, never the real one.

Only with TWOLANE_REAL_WINDOWS=1, some use the real one. That is for computers nobody works on, like those of GitHub.
"""
import json
import os
import shutil
import tempfile
import unittest
import uuid
import winreg
from unittest import mock

from twolane import windows
from twolane.windows import Proxy, Setting

NOTHING = Proxy(1, None, None, None)


class MadeUpWindows:
    """Remembers settings the way Windows does, but only here."""

    def __init__(self):
        self.settings = {}

    def read(self, name=None):
        assert name, "a test asked for the real setting"
        return self.settings.get(name, NOTHING)

    def write(self, proxy, name=None):
        assert name, "a test tried to change the real setting"
        self.settings[name] = proxy


class SettingCase(unittest.TestCase):
    def setUp(self):
        self.name, made_up = "made-up connection", MadeUpWindows()
        for what in ("read", "write"):
            patch = mock.patch.object(windows, what, getattr(made_up, what))
            patch.start()
            self.addCleanup(patch.stop)
        self.folder = tempfile.mkdtemp(prefix="two lane test ")
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.file = os.path.join(self.folder, "deep", "before.json")
        self.at_next_start = []
        self.setting = self.open()

    def open(self):
        return Setting(self.file, self.name, remind=self.at_next_start.append)

    def now(self):
        return windows.read(self.name)


class WindowsSettingTest(SettingCase):
    def test_on_and_off(self):
        self.assertEqual(self.now(), NOTHING)
        self.setting.turn_on("http://127.0.0.1:2626/1.pac")
        self.assertEqual(self.now(), Proxy(1 | 4, None, None, "http://127.0.0.1:2626/1.pac"))
        self.assertTrue(os.path.exists(self.file))
        self.setting.turn_off()
        self.assertEqual(self.now(), NOTHING)
        self.assertFalse(os.path.exists(self.file))
        self.assertEqual(self.at_next_start, [True, False])

    def test_keeps_what_was_there_but_not_in_use(self):
        before = Proxy(1, "10.0.0.1:8080", "<local>", None)          # a proxy that is filled in but switched off
        windows.write(before, self.name)
        self.setting.turn_on("http://127.0.0.1:2626/1.pac")
        self.assertEqual((self.now().flags, self.now().server), (1 | 4, "10.0.0.1:8080"))
        self.setting.turn_off()
        self.assertEqual(self.now(), before)

    def test_does_not_touch_a_proxy_in_use(self):
        """A university or a company may need it to reach the internet at all."""
        for before in (Proxy(1 | 2, "10.0.0.1:8080", "<local>", None), Proxy(1 | 4, None, None, "http://wpad.campus.example/proxy.pac")):
            windows.write(before, self.name)
            with self.assertRaises(windows.InUse) as problem:
                self.setting.turn_on("http://127.0.0.1:2626/1.pac")
            self.assertIn((before.server or before.script).split("/")[-1].split(":")[0], str(problem.exception))
            self.assertEqual(self.now(), before)
            self.assertFalse(os.path.exists(self.file))

    def test_automatic_detection_is_not_a_proxy_in_use(self):
        """Many computers have "automatically detect settings" switched on. It rarely finds anything."""
        before = Proxy(1 | 8, None, None, None)
        windows.write(before, self.name)
        self.setting.turn_on("http://127.0.0.1:2626/1.pac")
        self.assertEqual(self.now().flags, 1 | 4)
        self.setting.turn_off()
        self.assertEqual(self.now(), before)

    def test_puts_it_back_after_a_crash(self):
        before = Proxy(1 | 8, "10.0.0.1:8080", None, None)
        windows.write(before, self.name)
        self.setting.turn_on("http://127.0.0.1:2626/1.pac")
        self.open().turn_off()                          # TwoLane starts again and tidies up
        self.assertEqual(self.now(), before)

    def test_turning_on_twice_remembers_the_right_thing(self):
        self.setting.turn_on("http://127.0.0.1:2626/1.pac")
        self.open().turn_on("http://127.0.0.1:2626/2.pac")
        self.assertEqual(self.now().script, "http://127.0.0.1:2626/2.pac")
        self.setting.turn_off()
        self.assertEqual(self.now(), NOTHING)

    def test_leaves_it_alone_when_somebody_else_changed_it(self):
        self.setting.turn_on("http://127.0.0.1:2626/1.pac")
        theirs = Proxy(1 | 2, "127.0.0.1:7890", None, None)
        windows.write(theirs, self.name)
        self.setting.turn_off()
        self.assertEqual(self.now(), theirs)
        self.assertFalse(os.path.exists(self.file))

    def test_nothing_to_put_back(self):
        self.setting.turn_off()
        self.assertEqual(self.now(), NOTHING)
        self.assertEqual(self.at_next_start, [])

    def test_a_damaged_note(self):
        """If the file with the earlier setting is unreadable, at least our own script must go."""
        self.setting.turn_on("http://127.0.0.1:2626/1.pac")
        for text in ("", "[1]", '{"flags": "x"}'):
            with open(self.file, "w") as file:
                file.write(text)
            self.open().turn_off()
            self.assertEqual(self.now(), NOTHING)
            self.assertFalse(os.path.exists(self.file))
            self.setting.turn_on("http://127.0.0.1:2626/1.pac")

    def test_is_on(self):
        self.assertFalse(self.setting.is_on())
        self.setting.turn_on("http://127.0.0.1:2626/1.pac")
        self.assertTrue(self.setting.is_on())
        windows.write(NOTHING, self.name)
        self.assertFalse(self.setting.is_on())

    def test_does_not_change_anything_it_cannot_write_down(self):
        with mock.patch.object(windows.os, "replace", side_effect=PermissionError("no")), self.assertRaises(OSError):
            self.setting.turn_on("http://127.0.0.1:2626/1.pac")
        self.assertEqual(self.now(), NOTHING)


@unittest.skipUnless(os.environ.get("TWOLANE_REAL_WINDOWS") == "1", "it would change the setting of this computer")
class RealWindowsTest(unittest.TestCase):
    def test_changes_the_real_setting_and_puts_it_back(self):
        folder = tempfile.mkdtemp(prefix="two lane test ")
        self.addCleanup(shutil.rmtree, folder, True)
        before = windows.read()
        self.addCleanup(windows.write, before)
        setting = Setting(os.path.join(folder, "before.json"), remind=lambda on: None)
        setting.turn_on("http://127.0.0.1:2626/1.pac")
        self.assertEqual((windows.read().flags, windows.read().script), (1 | 4, "http://127.0.0.1:2626/1.pac"))
        setting.turn_off()
        self.assertEqual(windows.read(), before)


class ReminderTest(unittest.TestCase):
    """The note for Windows to tidy up at the next start, in case the power goes out."""

    def setUp(self):
        self.path = rf"Software\TwoLane test {uuid.uuid4().hex}"
        winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.path)
        self.addCleanup(winreg.DeleteKey, winreg.HKEY_CURRENT_USER, self.path)
        patch = mock.patch.object(windows, "_AT_NEXT_START", self.path)
        patch.start()
        self.addCleanup(patch.stop)

    def notes(self):
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.path) as key:
            return [winreg.EnumValue(key, i)[1] for i in range(winreg.QueryInfoKey(key)[1])]

    def test_comes_and_goes(self):
        windows.remind(True)
        (command,) = self.notes()
        self.assertIn("--tidy-up", command)
        self.assertLessEqual(len(command), 260)         # Windows ignores longer ones
        windows.remind(False)
        self.assertEqual(self.notes(), [])
        windows.remind(False)

    def test_windows_has_no_list_yet(self):
        """A new account may not have the key for such notes."""
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, self.path)
        windows.remind(False)
        windows.remind(True)
        self.assertEqual(len(self.notes()), 1)


if __name__ == "__main__":
    unittest.main()
