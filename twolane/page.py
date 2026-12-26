"""What both pages of the window have in common."""
import tkinter as tk

from . import NAME, words
from .look import SMALL, STRONG, WIDTH, Tiles, show


class Page(tk.Frame):
    def __init__(self, app, parent):
        super().__init__(parent, bg=app.look.page)
        self.app, self.root, self.look, self.settings = app, app.root, app.look, app.settings
        self.columnconfigure(0, minsize=self.look.px(WIDTH))

    def add_line(self):
        tk.Frame(self, height=self.look.px(1), bg=self.look.line).grid(sticky="ew", pady=self.look.px(18))

    def add_connections(self):
        self.tiles = Tiles(self, self.look)
        self.tiles.grid(sticky="w")
        self.hint = self.look.label(self, "", SMALL, self.look.soft, wraplength=self.look.px(WIDTH))
        self.hint.grid(sticky="w", pady=(self.look.px(12), 0))

    def show_connections(self, view, hints=()):
        """view: what is being downloaded, or None to only show what is connected."""
        connected = {link.kind for link in self.app.links}
        self.tiles.set(self._lanes(view) if view else [(link.label, link.kind, None, "Connected") for link in self.app.links])
        first = []
        if not connected and not view:
            first.append("No internet connection. Turn on WiFi, or plug in your phone and turn on USB tethering.")
        elif connected == {"phone"}:
            first.append("Only your phone is on. Turn on WiFi to use both.")
        elif connected and "phone" not in connected:
            first.append("Only one connection is on. Plug in your phone and turn on USB tethering to use both.")
        text = "\n".join(first or hints)
        if self.app.vpn:
            text = f"{text}\nA VPN is on. {NAME} downloads go around it.".strip()
        self.hint.configure(text=text)
        show(self.hint, bool(text))

    def _lanes(self, view):
        """(name, kind, speed or None, words) for every connection."""
        on = {lane.label for lane in view.lanes if lane.state != "offline"}
        shown = []
        for lane in view.lanes:
            if lane.state == "offline" and lane.label in on:
                continue                        # the same phone, plugged in again
            speed = lane.speed if lane.state == "on" and not lane.note else None
            if lane.state in ("checking", "checked"):
                text = lane.note or "Checking…"         # still true until we know better
            elif lane.state == "resting":
                text = "Resting: too slow to help"
            elif lane.state == "limit":
                text = "Reached your data limit"
            elif lane.note:
                text = lane.note
            elif lane.kind == "phone":
                text = f"{words.size(view.phone_data)} of mobile data"
            else:
                text = f"{words.size(view.saved.get(lane.kind, 0))} so far"
            shown.append((lane.label, lane.kind, speed, text))
        return shown

    def add_message(self, parent):
        self.message = self.look.frame(parent)
        self._icon = self.look.label(self.message, "", STRONG)
        self._icon.grid(row=0, column=0, sticky="n", padx=(0, self.look.px(8)))
        self._words = self.look.label(self.message, "", wraplength=self.look.px(WIDTH - 30))
        self._words.grid(row=0, column=1)
        self.message.grid(sticky="w", pady=(self.look.px(8), 0))

    def say(self, text, icon="", colour=None):
        self._icon.configure(text=icon, fg=colour or self.look.ink)
        self._words.configure(text=text)
        show(self._icon, bool(icon))
        show(self.message, bool(text))
