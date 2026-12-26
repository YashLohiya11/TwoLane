"""Finds out which program is which, and opens game stores so that they use both connections."""
import ctypes
import os
import re
import struct
import subprocess
import threading
import winreg
from ctypes import wintypes
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Program:
    pid: int
    name: str           # like "steam.exe", in small letters. Empty if Windows keeps it to itself
    parent: int = field(default=0, compare=False)       # the program that opened it


@dataclass(frozen=True)
class Store:
    """A program that downloads games."""
    name: str
    file: str
    link: str           # the kind of link it opens, which tells us where it is installed
    leaving: str        # how people really close it
    goodbye: str = ""   # what it understands as a request to close
    single: bool = False        # downloads a whole game through one connection
    asks_windows: bool = True   # for the way to the internet

    def find(self):
        """Where it is installed, or None."""
        try:
            command = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, rf"{self.link}\shell\open\command")
        except OSError:
            return None
        path = re.match(r'"([^"]+)"|(.+?\.exe)', command, re.I)
        path = path and (path[1] or path[2])
        return path if path and os.path.basename(path).lower() == self.file and os.path.isfile(path) else None

    def open(self, port):
        """Opens it. A store that doesn't ask Windows for the way gets it from us, until it closes."""
        path = self.find()
        if not path:
            raise FileNotFoundError(self.name)
        way = f"http://127.0.0.1:{port}"
        extra = {} if self.asks_windows else {"HTTP_PROXY": way, "HTTPS_PROXY": way, "NO_PROXY": "localhost,127.0.0.1,::1"}
        subprocess.Popen(
            [path], cwd=os.path.dirname(path), env=os.environ | extra, close_fds=True,
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        )

    def close(self, pids):
        """Asks it to close. That takes a while, and it may not want to."""
        path = self.find()
        if self.goodbye and path:
            subprocess.Popen([path, self.goodbye], cwd=os.path.dirname(path), close_fds=True)
        else:
            threading.Thread(target=ask_to_close, args=(pids,), daemon=True).start()


STEAM = Store("Steam", "steam.exe", "steam", "In Steam, choose Steam › Exit.", "-shutdown")
EPIC = Store(
    "Epic Games", "epicgameslauncher.exe", "com.epicgames.launcher", "Right-click the Epic icon next to the clock and choose Exit.",
    single=True, asks_windows=False,
)
STORES = (STEAM, EPIC)

# --- Asking Windows ---

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.OpenProcess.restype = _kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
_MAY_ASK_NAME, _ALL_PROCESSES, _TOO_SMALL = 0x1000, 0x2, 122
_CONNECTIONS_WITH_OWNER, _IPV4 = 4, 2


def _connections():
    """(state, own ip, own port, other ip, other port, pid) of every connection in this computer."""
    ask = ctypes.windll.iphlpapi.GetExtendedTcpTable
    size = wintypes.DWORD(64 * 1024)
    for _ in range(5):
        room = ctypes.create_string_buffer(size.value)
        result = ask(room, ctypes.byref(size), False, _IPV4, _CONNECTIONS_WITH_OWNER, 0)
        if result != _TOO_SMALL:
            break
    if result:
        return []
    count = struct.unpack_from("I", room)[0]
    return struct.iter_unpack("6I", room.raw[4:4 + 24 * count])


def who(port, own_port):
    """The program that opened a connection to us, from its port."""
    here, there = socket_order(port), socket_order(own_port)
    for _, _, local, _, remote, pid in _connections():
        if local == here and remote == there:
            return Program(pid, _name(pid))
    return Program(0, "")


def socket_order(port):
    return (port & 0xFF) << 8 | port >> 8


def _name(pid):
    handle = _kernel32.OpenProcess(_MAY_ASK_NAME, False, pid)
    if not handle:                      # it belongs to Windows or another user. The list of programs knows it too, but takes longer
        return next((program.name for program in running() if program.pid == pid), "")
    try:
        path, length = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        if not _kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(length)):
            return ""
        return os.path.basename(path.value).lower()
    finally:
        _kernel32.CloseHandle(handle)


class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD), ("heap", ctypes.c_void_p),
        ("module", wintypes.DWORD), ("threads", wintypes.DWORD), ("parent", wintypes.DWORD), ("priority", wintypes.LONG),
        ("flags", wintypes.DWORD), ("file", wintypes.WCHAR * 260),
    ]


def running():
    """Every program that is open right now."""
    snapshot = _kernel32.CreateToolhelp32Snapshot(_ALL_PROCESSES, 0)
    if snapshot in (None, wintypes.HANDLE(-1).value):
        return set()
    try:
        entry = _ProcessEntry()
        entry.size = ctypes.sizeof(entry)
        found, more = set(), _kernel32.Process32FirstW(wintypes.HANDLE(snapshot), ctypes.byref(entry))
        while more:
            found.add(Program(entry.pid, entry.file.lower(), entry.parent))
            more = _kernel32.Process32NextW(wintypes.HANDLE(snapshot), ctypes.byref(entry))
        return found
    finally:
        _kernel32.CloseHandle(snapshot)


class _Unique(ctypes.Structure):
    _fields_ = [("pid", wintypes.DWORD), ("born", wintypes.FILETIME)]


def ask_to_close(pids):
    """Asks programs to close the way an installer does: they can tidy up first, and nothing is forced. May take half a minute."""
    asked = []
    for pid in pids:
        handle = _kernel32.OpenProcess(_MAY_ASK_NAME, False, pid)
        if handle:
            born, *others = [wintypes.FILETIME() for _ in range(4)]
            if _kernel32.GetProcessTimes(wintypes.HANDLE(handle), ctypes.byref(born), *(ctypes.byref(other) for other in others)):
                asked.append(_Unique(pid, born))
            _kernel32.CloseHandle(handle)
    if not asked:
        return
    manager = ctypes.WinDLL("rstrtmgr")                 # the Restart Manager of Windows
    session, key = wintypes.DWORD(), ctypes.create_unicode_buffer(33)
    if manager.RmStartSession(ctypes.byref(session), 0, key):
        return
    try:
        if manager.RmRegisterResources(session, 0, None, len(asked), (_Unique * len(asked))(*asked), 0, None) == 0:
            manager.RmShutdown(session, 0, None)
    finally:
        manager.RmEndSession(session)
