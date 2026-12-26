"""The second page of the window: games and apps over both connections."""
import time
import tkinter as tk
from tkinter import messagebox

from . import NAME, words
from .look import SMALL, STRONG, TEXT, WIDTH, Limit, show
from .page import Page
from .windows import InUse

ALONE = 10.0            # seconds a store may use one connection before we mention it
NAMES = {"wifi": "WiFi", "cable": "cable", "phone": "phone"}


class ComputerPage(Page):
    """A switch, what goes over each connection, and the game stores."""

    def __init__(self, app, parent, whole):
        super().__init__(app, parent)
        self.whole = whole
        self.notice = ""                # a problem to tell about
        self._rows = {}                 # store -> (name, words, button)
        self._alone = {}                # store -> since when it uses only one connection
        self._build()

    # --- What it looks like ---

    def _build(self):
        look, px = self.look, self.look.px
        top = look.frame(self)
        top.grid(sticky="ew")
        top.columnconfigure(1, weight=1)
        self.mark = look.label(top, "✓", STRONG, look.good)
        self.mark.grid(row=0, column=0, padx=(0, px(6)))
        self.headline = look.label(top, "", STRONG)
        self.headline.grid(row=0, column=1, sticky="w")
        self.explanation = look.label(top, "", TEXT, look.soft, wraplength=px(WIDTH - 120))
        self.explanation.grid(row=1, column=0, columnspan=2, sticky="w", pady=(px(2), 0))
        self.on_button = look.button(top, "Turn on", self._turn_on, main=True)
        self.off_button = look.button(top, "Turn off", self._turn_off)
        for button in (self.on_button, self.off_button):
            button.grid(row=0, column=2, rowspan=2, sticky="e")
        self.limit = Limit(self, look, "Stop using the phone after", "GB of mobile data", self.settings.total_on, self.settings.total_gb, self._limit_changed)
        self.limit.grid(sticky="w", pady=(px(14), 0))
        self.everything = tk.BooleanVar(self, self.settings.everything)
        self.whole.everything = self.settings.everything
        row = look.frame(self)
        row.grid(sticky="w", pady=(px(8), 0))
        look.tick_box(row, " Speed up all other programs too", self.everything).grid(row=0, column=0, sticky="w")
        look.label(row, "Apps from the Microsoft Store can then take 20 seconds to go online.", SMALL, look.soft).grid(row=1, column=0, sticky="w", padx=(px(26), 0))
        self.everything.trace_add("write", self._everything_changed)
        self.help_epic = tk.BooleanVar(self, self.settings.help_epic)
        self.whole.help_epic = self.settings.help_epic
        if self.whole.has_epic:
            row = look.frame(self)
            row.grid(sticky="w", pady=(px(8), 0))
            look.tick_box(row, " Use both connections for Epic games too", self.help_epic).grid(row=0, column=0, sticky="w")
            look.label(
                row, f"Epic downloads each game through one connection. {NAME} then fetches parts of it over the other one and puts them into the "
                "game's folder. Epic checks them.", SMALL, look.soft, wraplength=px(WIDTH - 26),
            ).grid(row=1, column=0, sticky="w", padx=(px(26), 0))
        self.help_epic.trace_add("write", self._help_epic_changed)
        self.add_message(self)

        self.add_line()
        self.add_connections()
        self.list = look.frame(self)
        self.list.grid(sticky="ew", pady=(px(18), 0))
        self.list.columnconfigure(0, weight=1)
        self.others = look.label(self, "", SMALL, look.soft, wraplength=px(WIDTH))
        self.others.grid(sticky="w", pady=(px(10), 0))

    def _list_stores(self, stores):
        look, px = self.look, self.look.px
        for old in self.list.winfo_children():
            old.destroy()
        self._rows = {}
        for number, store in enumerate(stores):
            row = look.frame(self.list)
            row.grid(sticky="ew", pady=(px(10) if number else 0, 0))
            row.columnconfigure(0, weight=1, minsize=px(WIDTH - 110))
            row.rowconfigure(0, minsize=px(20))
            name = look.label(row, store.name)
            name.grid(row=0, column=0, sticky="w")
            about = look.label(row, "", SMALL, look.soft, wraplength=px(WIDTH - 110))
            about.grid(row=1, column=0, sticky="w")
            button = look.button(row, "Open", None)
            button.grid(row=0, column=1, rowspan=2, sticky="e")
            self._rows[store] = about, button

    # --- Keeping it up to date ---

    def refresh(self):
        on = self.whole.on
        if on:
            self.whole.look()
        view = self.whole.view() if on else None
        self.headline.configure(text="On" if on else "Steam, Epic and other game stores")
        self.explanation.configure(text=(
            f"Keep {NAME} open while you download. Your browser and online games stay as they are." if on
            else "Their downloads get the speed of WiFi and phone together, without a link."
        ))
        show(self.mark, on)
        show(self.on_button, not on)
        show(self.off_button, on)
        self.say(self.notice, "⚠", self.look.warning)
        self.show_connections(view)
        self._show_stores(view)

    def _show_stores(self, view):
        stores = self.whole.stores() if view else []
        if [item.store for item in stores] != list(self._rows):
            self._list_stores([item.store for item in stores])
        both = view is not None and sum(lane.state == "on" for lane in view.lanes) > 1
        busy = [app for app in view.apps if _worth_telling(app)] if view else []
        self._several = len(busy) > 1           # then it matters who gets how much
        for item in stores:
            about, button = self._rows[item.store]
            text, action = self._about(item, both)
            about.configure(text=text)
            if action:
                button.configure(text=action, command=lambda store=item.store, action=action: self._store_button(store, action))
            show(button, bool(action))
        show(self.list, bool(stores))
        names = {item.store.name for item in stores}
        others = [app for app in busy if app.name not in names][:3]
        self.others.configure(text="\n".join(f"{app.name}: {self._downloading(app)}" for app in others))
        show(self.others, bool(others))

    def _downloading(self, app):
        ways = " and ".join(NAMES[kind] for kind in app.ways) or "one connection"
        return f"downloading over {ways}" + f" at {words.mbps(app.speed)}" * self._several

    def _about(self, item, both):
        """(words, button) for a store."""
        busy = item.state == "ready" and item.app and _worth_telling(item.app)
        if not (busy and both and len(item.app.ways) < 2):
            self._alone.pop(item.store, None)
        if busy:
            text = "D" + self._downloading(item.app)[1:]
            if both and len(item.app.ways) < 2 and time.monotonic() - self._alone.setdefault(item.store, time.monotonic()) > ALONE:
                text += self._why_only_one(item.store)
            return text, None
        return {
            "closed": ("Not open", "Open"),
            "opening": ("Opening…", None),
            "closing": ("Closing…", None),
            "stuck": (f"It is still open. {item.store.leaving} Then it opens again by itself.", None),
            "outside": ("Open, but it uses one connection until it starts again.", "Restart"),
            "ready": ("Ready. Start or resume a download.", None),
        }[item.state]

    def _why_only_one(self, store):
        if not store.single:
            return ". Pause and resume the download to use both connections."
        if not self.whole.help_epic:
            return ". Epic uses one connection. To use both, tick the box for Epic above."
        return f". {NAME} can't help with this download: {self.whole.trouble}." if self.whole.trouble else ""

    # --- What the buttons do ---

    def _turn_on(self):
        self.notice = ""
        if not self.limit.is_clear():
            self.notice = "Type how many GB the phone may use, like 10 or 0.5."
        else:
            self.whole.relay.phone_limit = self.limit.bytes()
            try:
                self.whole.turn_on()
            except InUse as problem:
                self.notice = str(problem)
            except OSError as problem:
                self.notice = f"That didn't work: {problem}"
        self.refresh()

    def _turn_off(self):
        self.notice = ""
        try:
            self.whole.turn_off()
        except OSError as problem:
            self.notice = f"Windows didn't take its setting back ({problem}). Look under Settings, Network & internet, Proxy, and switch off “Use setup script”."
        self.refresh()

    def _store_button(self, store, action):
        self.notice = ""
        try:
            if action == "Open":
                self.whole.open(store)
            elif messagebox.askokcancel(
                NAME, f"Close {store.name} and open it again? Its downloads go on afterwards. If you are playing one of its games, finish first.", parent=self.root,
            ):
                self.whole.restart(store)
        except OSError as problem:
            self.notice = f"{NAME} couldn't open {store.name}: {problem}"
        self.refresh()

    def _limit_changed(self):
        self.settings.total_on = self.limit.on.get()
        self.settings.total_gb = self.limit.gb() or self.settings.total_gb
        self.settings.save()
        if self.limit.is_clear():
            self.whole.relay.phone_limit = self.limit.bytes()

    def _everything_changed(self, *_):
        self.settings.everything = self.everything.get()
        self.settings.save()
        self.notice = ""
        try:
            self.whole.everything = self.everything.get()
        except (InUse, OSError) as problem:
            self.notice = f"That didn't work: {problem}"
        self.refresh()

    def _help_epic_changed(self, *_):
        self.settings.help_epic = self.whole.help_epic = self.help_epic.get()
        self.settings.save()
        self.refresh()

    # --- Closing ---

    def question(self):
        """What to ask before the window closes, if anything."""
        if not self.whole.on:
            return None
        text = f"Close {NAME}? Downloads in other programs go back to one connection."
        needing = self.whole.needed_by()
        if needing:
            text += f"\n\n{NAME} stays in the background until {' and '.join(needing)} {'is' if len(needing) == 1 else 'are'} closed, so that nothing loses its internet."
        return text

    def leave(self):
        if self.whole.on:
            self._turn_off()


def _worth_telling(app):
    return app.speed >= 12_500          # 0.1 Mbps
