"""The one setting of Windows that TwoLane changes, and only while games and apps use both connections.

It is the "setup script" under Settings > Network & internet > Proxy: a small script that tells programs how to
reach the internet. What was there before is written down first, and put back afterwards.
"""
import ctypes
import json
import os
import re
import sys
import winreg
from ctypes import wintypes
from dataclasses import asdict, dataclass, replace

from . import NAME, settings

FILE = os.path.join(os.path.dirname(settings.FILE), "windows-before.json")
_DIRECTLY, _SERVER, _SCRIPT = 1, 2, 4                               # and 8: look for a proxy automatically
_OURS = re.compile(r"http://127\.0\.0\.1:\d+/\d+\.pac")
_AT_NEXT_START = r"Software\Microsoft\Windows\CurrentVersion\RunOnce"


class InUse(Exception):
    """This computer needs a proxy of its own."""


@dataclass(frozen=True)
class Proxy:
    flags: int
    server: str | None
    bypass: str | None
    script: str | None


class Setting:
    def __init__(self, file=FILE, name=None, remind=None):
        """`name` is a connection to change instead of the real setting, for the tests."""
        self.file, self.name = file, name
        self._remind = remind or globals()["remind"]

    def is_on(self):
        return _is_ours(read(self.name))

    def turn_on(self, script):
        now = read(self.name)
        before = (self._written_down() or replace(now, flags=_DIRECTLY, script=None)) if _is_ours(now) else now
        if before.flags & (_SERVER | _SCRIPT):
            raise InUse(f"Windows is set up to use a proxy ({before.script if before.flags & _SCRIPT else before.server}). Your network may need it, so TwoLane leaves it alone.")
        self._write_down(before)
        self._remind(True)
        write(replace(before, flags=_DIRECTLY | _SCRIPT, script=script), self.name)
        if read(self.name).script != script:
            self.turn_off()
            raise OSError("Windows didn't accept the setting.")

    def turn_off(self):
        """Puts back what was there. Does nothing if there is nothing to put back."""
        now = read(self.name)
        if _is_ours(now):
            write(self._written_down() or replace(now, flags=_DIRECTLY, script=None), self.name)
        elif not os.path.exists(self.file):
            return
        if os.path.exists(self.file):
            os.remove(self.file)
        self._remind(False)

    def _write_down(self, before):
        os.makedirs(os.path.dirname(self.file), exist_ok=True)
        with open(self.file + ".new", "w", encoding="utf-8") as file:
            json.dump(asdict(before), file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(self.file + ".new", self.file)

    def _written_down(self):
        try:
            with open(self.file, encoding="utf-8") as file:
                before = Proxy(**json.load(file))
        except (OSError, ValueError, TypeError):
            return None
        texts = (before.server, before.bypass, before.script)
        return before if type(before.flags) is int and all(text is None or isinstance(text, str) for text in texts) else None


def _is_ours(proxy):
    return bool(proxy.flags & _SCRIPT and proxy.script and _OURS.fullmatch(proxy.script))


def remind(on):
    """Has Windows put the setting back at its next start, in case the power goes out before we can."""
    if on:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _AT_NEXT_START, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, " ".join(f'"{part}"' for part in us()) + " --tidy-up")
        return
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _AT_NEXT_START, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, NAME)
    except FileNotFoundError:
        pass


def us():
    """The command that starts TwoLane."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    home = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    quiet = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return [quiet if os.path.exists(quiet) else sys.executable, os.path.join(home, f"{NAME}.pyw")]


# --- Asking and telling Windows ---

_ONE_CONNECTION, _CHANGED, _REFRESH = 75, 39, 37
_FLAGS, _SERVER_NAME, _BYPASS, _SCRIPT_URL, _FLAGS_AS_SHOWN = 1, 2, 3, 4, 10


class _Value(ctypes.Union):
    _fields_ = [("number", wintypes.DWORD), ("text", ctypes.c_void_p), ("time", wintypes.FILETIME)]


class _Option(ctypes.Structure):
    _fields_ = [("id", wintypes.DWORD), ("value", _Value)]


class _Options(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD), ("connection", wintypes.LPWSTR), ("count", wintypes.DWORD),
        ("error", wintypes.DWORD), ("options", ctypes.POINTER(_Option)),
    ]


_wininet = ctypes.WinDLL("wininet", use_last_error=True)
_wininet.InternetSetOptionW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
_wininet.InternetQueryOptionW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
_free = ctypes.WinDLL("kernel32").GlobalFree
_free.argtypes, _free.restype = [ctypes.c_void_p], ctypes.c_void_p


def _options(name, *ids):
    options = (_Option * len(ids))()
    for option, number in zip(options, ids):
        option.id = number
    return _Options(ctypes.sizeof(_Options), name, len(ids), 0, options), options


def read(name=None):
    asked, options = _options(name, _FLAGS_AS_SHOWN, _SERVER_NAME, _BYPASS, _SCRIPT_URL)
    size = wintypes.DWORD(ctypes.sizeof(asked))
    if not _wininet.InternetQueryOptionW(None, _ONE_CONNECTION, ctypes.byref(asked), ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    texts = []
    for option in options[1:]:
        texts.append(ctypes.wstring_at(option.value.text) or None if option.value.text else None)
        _free(option.value.text)
    return Proxy(options[0].value.number, *texts)


def write(proxy, name=None):
    told, options = _options(name, _FLAGS, _SERVER_NAME, _BYPASS, _SCRIPT_URL)
    options[0].value.number = proxy.flags
    texts = [ctypes.create_unicode_buffer(text or "") for text in (proxy.server, proxy.bypass, proxy.script)]
    for option, text in zip(options[1:], texts):
        option.value.text = ctypes.cast(text, ctypes.c_void_p)
    if not _wininet.InternetSetOptionW(None, _ONE_CONNECTION, ctypes.byref(told), ctypes.sizeof(told)):
        raise ctypes.WinError(ctypes.get_last_error())
    if name is None:                    # programs that are open already should notice
        _wininet.InternetSetOptionW(None, _CHANGED, None, 0)
        _wininet.InternetSetOptionW(None, _REFRESH, None, 0)
