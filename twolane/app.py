"""The window."""
import ctypes
import os
import sys
import time
import tkinter as tk
from tkinter import messagebox

from . import NAME, links, settings, windows
from .computer_page import ComputerPage
from .file_page import FilePage
from .look import Look, Tabs, show, windows_is_dark
from .whole import WholeComputer

ICON = os.path.join(os.path.dirname(__file__), "icon.ico")


class App:
    """The window, with one page for a single file, and one for games and apps."""

    def __init__(self, root, scan=links.scan, remembered=None, whole=None):
        self.root, self.scan = root, scan
        self.settings = remembered or settings.load()
        self.look = Look(root, windows_is_dark())
        self.links, self.vpn, self._looked_at = [], False, -1
        self.hidden = self._gone = False
        self._last_oops = None
        root.report_callback_exception = lambda kind, error, trace: self.oops(error)
        root.title(NAME)
        root.configure(bg=self.look.page)
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.protocol("WM_SAVE_YOURSELF", self.shutting_down)
        px = self.look.px
        body = self.look.frame(root)
        body.grid(padx=px(24), pady=(px(14), px(20)))
        self.tabs = Tabs(body, self.look, self.turn_to)
        self.tabs.grid(sticky="w", pady=(0, px(18)))
        self.file = FilePage(self, body)
        self.computer = ComputerPage(self, body, whole or WholeComputer(scan))
        self.tabs.add("file", "One file")
        self.tabs.add("computer", "Games and apps")
        for page in (self.file, self.computer):
            page.grid(row=1, column=0, sticky="nw")
        self.turn_to(self.settings.page)
        self._tick()

    def turn_to(self, page):
        self.tabs.set(page)
        show(self.file, page == "file")
        show(self.computer, page == "computer")
        if page != self.settings.page:
            self.settings.page = page
            self.settings.save()

    # --- Keeping it up to date ---

    def _tick(self):
        try:
            self._refresh()
        finally:
            if not self._gone:
                self.root.after(200, self._tick)

    def _refresh(self):
        if self.hidden:
            return self._leave_when_possible()
        now = time.monotonic()
        if now - self._looked_at >= 1:
            self._looked_at = now
            try:
                self.links, self.vpn = self.scan(), links.vpn_on()
            except OSError:
                pass                            # what we saw last is the best guess
        self.file.refresh()
        self.computer.refresh()
        self.tabs.rename("computer", "Games and apps · on" if self.computer.whole.on else "Games and apps")
        if self.root.title() != self.file.title():
            self.root.title(self.file.title())

    # --- Closing ---

    def close(self):
        self.computer.whole.look(force=True)
        for question in (self.file.question(), self.computer.question()):
            if question and not messagebox.askokcancel(NAME, question, parent=self.root):
                return
        self.file.leave()
        self.computer.leave()
        self.hidden = True
        self.root.withdraw()
        self._leave_when_possible()

    def _leave_when_possible(self):
        """Some programs would lose their internet without us. We wait for them, out of sight."""
        whole = self.computer.whole
        whole.look()
        if not whole.needed_by():
            self._gone = True
            whole.stop()
            self.root.destroy()

    def come_back(self):
        self.hidden = False
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def shutting_down(self):
        """Windows is about to close everything."""
        self.computer.leave()

    def oops(self, error):
        """Tells the user about a mistake in the window itself, once."""
        text = f"Something unexpected went wrong ({type(error).__name__}: {error})."
        if text != self._last_oops:
            self._last_oops = text
            messagebox.showerror(NAME, text, parent=self.root)


class Door:
    """Lets a second start of TwoLane find the window that is already open."""

    def __init__(self):
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel32.CreateMutexW.restype = self._kernel32.CreateEventW.restype = ctypes.c_void_p
        self._sign = ctypes.c_void_p(self._kernel32.CreateMutexW(None, False, f"{NAME} is running"))      # for the installer
        self._bell = ctypes.c_void_p(self._kernel32.CreateEventW(None, False, False, f"{NAME} is open"))
        self.somebody_is_in = ctypes.get_last_error() == 183

    def knock(self):
        ctypes.windll.user32.AllowSetForegroundWindow(-1)
        self._kernel32.SetEvent(self._bell)

    def somebody_knocked(self):
        return self._kernel32.WaitForSingleObject(self._bell, 0) == 0


def main():
    door = Door()
    tidy_up = "--tidy-up" in sys.argv           # Windows has just started, after an unexpected end
    if door.somebody_is_in:
        if not tidy_up:
            door.knock()                        # the open window comes to the front
        return
    try:
        windows.Setting().turn_off()            # in case we didn't get to it last time
    except OSError:
        pass
    if not tidy_up:
        open_window(door)


def open_window(door):
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(NAME)
    root = tk.Tk()
    root.withdraw()
    app = App(root)
    if os.path.exists(ICON):
        root.iconbitmap(default=ICON)
    dress(root, app.look)
    root.deiconify()

    def answer_the_door():
        if door.somebody_knocked():
            app.come_back()
        root.after(300, answer_the_door)

    answer_the_door()
    root.mainloop()


def dress(root, look):
    """Gives the title bar the colours of the window."""
    root.update_idletasks()
    dark = ctypes.c_int(look.dark)
    ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(int(root.wm_frame(), 16)), 20, ctypes.byref(dark), 4)
