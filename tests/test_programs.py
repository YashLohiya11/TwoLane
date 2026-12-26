"""Tests for finding programs, and for opening game stores."""
import os
import shutil
import socket
import sys
import tempfile
import time
import unittest
from unittest import mock

from twolane import programs
from twolane.programs import EPIC, STEAM, Program, Store


class ProgramsTest(unittest.TestCase):
    def test_knows_who_is_calling(self):
        with socket.create_server(("127.0.0.1", 0)) as door, socket.create_connection(door.getsockname()) as line:
            began = time.perf_counter()
            caller = programs.who(line.getsockname()[1], door.getsockname()[1])
            self.assertLess(time.perf_counter() - began, 0.1)
        self.assertEqual(caller, Program(os.getpid(), os.path.basename(sys.executable).lower()))

    def test_knows_programs_of_windows_too(self):
        of_windows = [program for program in programs.running() if program.name == "svchost.exe"]
        for program in of_windows:
            self.assertEqual(programs._name(program.pid), "svchost.exe")
        self.assertTrue(of_windows)

    def test_nobody_there(self):
        self.assertEqual(programs.who(1, 2), Program(0, ""))

    def test_what_is_running(self):
        everything = programs.running()
        self.assertIn(Program(os.getpid(), os.path.basename(sys.executable).lower()), everything)
        self.assertIn("explorer.exe", {program.name for program in everything})


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="two lane test ")
        self.addCleanup(shutil.rmtree, self.folder, True)

    def installed(self, store, command):
        return mock.patch.object(programs.winreg, "QueryValue", side_effect=lambda root, path: command if path == rf"{store.link}\shell\open\command" else self.fail(path))

    def test_finds_a_store(self):
        path = os.path.join(self.folder, "Steam.exe")
        open(path, "w").close()
        for command in (f'"{path}" -- "%1"', f'"{path}" %1', f"{path} %1", path):
            with self.installed(STEAM, command):
                self.assertEqual(STEAM.find(), path, command)

    def test_not_installed(self):
        for command in ('"C:\\gone\\steam.exe" "%1"', "", "nonsense", '"C:\\Windows\\explorer.exe" "%1"'):
            with self.installed(STEAM, command):
                self.assertIsNone(STEAM.find(), command)
        with mock.patch.object(programs.winreg, "QueryValue", side_effect=FileNotFoundError):
            self.assertIsNone(STEAM.find())
            with self.assertRaises(FileNotFoundError):
                STEAM.open(1)

    def opened_with(self, store):
        """Really opens a stand-in for the store, and returns the settings it was given."""
        path, result = os.path.join(self.folder, store.file), os.path.join(self.folder, "settings.txt")
        with open(path[:-4] + ".cmd", "w") as stand_in:
            stand_in.write(f'@set > "{result}.new"\n@move "{result}.new" "{result}" > nul\n')
        with mock.patch.object(Store, "find", return_value=path[:-4] + ".cmd"):
            store.open(2626)
        end = time.monotonic() + 10
        while not os.path.exists(result):
            self.assertLess(time.monotonic(), end)
            time.sleep(0.02)
        with open(result) as file:
            return dict(line.rstrip("\n").split("=", 1) for line in file if "=" in line)

    def test_tells_epic_the_way(self):
        given = self.opened_with(EPIC)
        self.assertEqual((given["HTTPS_PROXY"], given["HTTP_PROXY"]), ("http://127.0.0.1:2626",) * 2)
        self.assertEqual([name for name in given if name.startswith("EGL_")], [])       # Epic's own switches are not ours to touch
        self.assertIn("localhost", given["NO_PROXY"])
        self.assertEqual(given["PATH"], os.environ["PATH"])
        self.assertNotIn("HTTPS_PROXY", os.environ)

    def test_steam_asks_windows_itself(self):
        self.assertNotIn("HTTPS_PROXY", self.opened_with(STEAM))


if __name__ == "__main__":
    unittest.main()
