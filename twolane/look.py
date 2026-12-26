"""The colours, fonts and kinds of widgets the window is made of."""
import tkinter as tk
import tkinter.font
import winreg

from . import words

WIDTH = 600
TEXT, SMALL = ("Segoe UI", 10), ("Segoe UI", 9)
STRONG, NUMBER = ("Segoe UI Semibold", 11), ("Segoe UI Semibold", 18)
ORDER = ("wifi", "cable", "phone")

LIGHT = dict(
    page="#ffffff", field="#ffffff", button="#ececec", hover="#dcdcdc", line="#c2c2c2", ink="#191919", soft="#666666", track="#e7e7e7",
    wifi="#257de0", phone="#f47230", cable="#00b894", good="#006c10", warning="#b45f06", bad="#dc3c3d",
)
DARK = dict(
    page="#191919", field="#242424", button="#2e2e2e", hover="#424242", line="#474747", ink="#efefef", soft="#9c9c9c", track="#303030",
    wifi="#338ced", phone="#e76624", cable="#00a888", good="#53c556", warning="#fbb315", bad="#eb6263",
)


def windows_is_dark():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def show(widget, visible):
    """Shows or hides a widget that lives in a grid."""
    if visible != bool(widget.winfo_manager()):
        widget.grid() if visible else widget.grid_remove()


def shorten(text, font, room, widget):
    """Cuts out the middle of a text that is too long for the room there is."""
    font = tkinter.font.Font(widget, font)
    if font.measure(text) <= room:
        return text
    keep = len(text)
    while keep > 2 and font.measure(text[:keep // 2] + "…" + text[-(keep // 2):]) > room:
        keep -= 2
    return text[:keep // 2] + "…" + text[-(keep // 2):]


class Look:
    """Makes widgets in light or dark colours, at the size the screen needs."""

    def __init__(self, root, dark):
        self.dark, self.colours = dark, DARK if dark else LIGHT
        self._zoom = root.winfo_fpixels("1i") / 96

    def __getattr__(self, name):
        try:
            return self.colours[name]
        except KeyError:
            raise AttributeError(name) from None

    def px(self, n):
        return round(n * self._zoom)

    def frame(self, parent, **options):
        return tk.Frame(parent, bg=self.page, **options)

    def label(self, parent, text="", font=TEXT, colour=None, **options):
        return tk.Label(
            parent, text=text, font=font, bg=self.page, fg=colour or self.ink, bd=0, padx=0, pady=0,
            anchor="w", justify="left", **options,
        )

    def button(self, parent, text, command, main=False):
        back, ink = (self.ink, self.page) if main else (self.colours["button"], self.ink)
        hover = self.soft if main else self.hover
        button = tk.Button(
            parent, text=text, command=command, font=TEXT, bg=back, fg=ink, activebackground=hover, activeforeground=ink,
            disabledforeground=self.soft, relief="flat", overrelief="flat", bd=0, padx=self.px(14), pady=self.px(3),
            highlightthickness=0,
        )

        def paint(lit):
            usable = str(button.cget("state")) != "disabled"
            button.configure(bg=hover if lit and usable else back if usable or not main else self.track)

        for event, lit in (("<Enter>", True), ("<Leave>", False), ("<FocusIn>", True), ("<FocusOut>", False)):
            button.bind(event, lambda _, lit=lit: paint(lit))
        button.bind("<Return>", lambda _: button.invoke())
        button.repaint = lambda: paint(False)
        return button

    def text_box(self, parent, variable, **options):
        """A text box, with the right-click menu people expect."""
        box = tk.Frame(parent, bg=self.field, highlightthickness=self.px(1), highlightbackground=self.line)
        entry = tk.Entry(
            box, textvariable=variable, font=TEXT, bg=self.field, fg=self.ink, insertbackground=self.ink, relief="flat",
            bd=0, highlightthickness=0, disabledbackground=self.field, disabledforeground=self.soft,
            selectbackground=self.wifi, selectforeground="#ffffff", **options,
        )
        entry.pack(fill="x", padx=self.px(8), pady=self.px(5))
        entry.bind("<FocusIn>", lambda _: box.configure(highlightbackground=self.wifi))
        entry.bind("<FocusOut>", lambda _: box.configure(highlightbackground=self.line))
        menu = tk.Menu(entry, tearoff=False)
        for name in ("Cut", "Copy", "Paste"):
            menu.add_command(label=name, command=lambda name=name: entry.event_generate(f"<<{name}>>"))
        entry.bind("<Button-3>", lambda event: (entry.focus_set(), menu.tk_popup(event.x_root, event.y_root)))
        box.entry = entry
        return box

    def tick_box(self, parent, text, variable):
        return tk.Checkbutton(
            parent, text=text, variable=variable, font=TEXT, bg=self.page, fg=self.ink, activebackground=self.page,
            activeforeground=self.ink, selectcolor=self.field, bd=0, padx=0, pady=0, highlightthickness=0,
        )


class Tile(tk.Frame):
    """One connection, or all of them together: a name, a speed, and a few words."""

    def __init__(self, parent, look, name, colour=None, width=170):
        super().__init__(parent, bg=look.page, width=look.px(width))
        title = look.frame(self)
        title.pack(anchor="w")
        if colour:
            tk.Frame(title, width=look.px(10), height=look.px(10), bg=colour).pack(side="left", padx=(0, look.px(7)))
        look.label(title, name, TEXT).pack(side="left")
        self._look = look
        self.speed = look.label(self, "–", NUMBER)
        self.speed.pack(anchor="w")
        self.words = look.label(self, "", SMALL, look.soft, wraplength=look.px(width))
        self.words.pack(anchor="w")

    def set(self, speed, words):
        self.speed.configure(text=speed, fg=self._look.soft if speed == "–" else self._look.ink)
        self.words.configure(text=words)


class Tiles(tk.Frame):
    """WiFi + Phone = Together, with a tile for every connection there is."""
    SIGN = 44

    def __init__(self, parent, look):
        super().__init__(parent, bg=look.page)
        self._look, self._names, self.each = look, None, []

    def set(self, connections):
        """connections: (name, kind, bytes per second or None, a few words) for each."""
        shown = list(connections)
        kinds = {kind for _, kind, *_ in shown}
        if not kinds & {"wifi", "cable"}:
            shown.append(("WiFi", "wifi", None, "Not connected"))
        if "phone" not in kinds:
            shown.append(("Phone (USB)", "phone", None, "Not connected"))
        shown.sort(key=lambda item: ORDER.index(item[1]))
        self._arrange([(name, kind) for name, kind, *_ in shown])
        for tile, (_, _, speed, text) in zip(self.each, shown):
            tile.set("–" if speed is None else words.mbps(speed), text)
        speeds = [speed for _, _, speed, _ in shown if speed is not None]
        self.each[-1].set(words.mbps(*speeds) if speeds else "–", words.megabytes(sum(speeds)) if speeds else "")

    def _arrange(self, names):
        if names == self._names:
            return
        self._names = names
        for old in self.winfo_children():
            old.destroy()
        look, width = self._look, (WIDTH - self.SIGN * len(names)) // (len(names) + 1)
        self.each = []
        for number, (name, kind) in enumerate(names + [("Together", None)]):
            if number:
                sign = look.label(self, "=" if kind is None else "+", NUMBER, look.soft)
                sign.configure(anchor="center")
                sign.grid(row=0, column=2 * number - 1, sticky="n", pady=(look.px(19), 0))
                self.columnconfigure(2 * number - 1, minsize=look.px(self.SIGN))
            tile = Tile(self, look, name, getattr(look, kind) if kind else None, width)
            tile.grid(row=0, column=2 * number, sticky="nw")
            self.columnconfigure(2 * number, minsize=look.px(width))
            self.each.append(tile)


class Limit(tk.Frame):
    """A box to tick and a number of GB, for the mobile data."""

    def __init__(self, parent, look, before, after, on, gb, changed):
        super().__init__(parent, bg=look.page)
        self.on, self.text = tk.BooleanVar(self, on), tk.StringVar(self, f"{gb:g}")
        look.tick_box(self, " " + before, self.on).pack(side="left")
        look.text_box(self, self.text, width=5, justify="center").pack(side="left", padx=look.px(8))
        look.label(self, after).pack(side="left")
        self.text.trace_add("write", lambda *_: self.on.set(True))      # whoever types a limit wants it
        self.on.trace_add("write", lambda *_: changed())

    def gb(self):
        """The number in the box, or None if it isn't one."""
        try:
            gb = float(self.text.get().strip().replace(",", "."))
        except ValueError:
            return None
        return gb if 0 < gb < 1e6 else None

    def bytes(self):
        """None if there is no limit."""
        return int(self.gb() * 1e9) if self.on.get() and self.gb() else None

    def is_clear(self):
        return bool(self.gb()) or not self.on.get()


class Tabs(tk.Frame):
    """The choice between the pages of the window."""

    def __init__(self, parent, look, choose):
        super().__init__(parent, bg=look.page)
        self._look, self._choose, self._tabs, self._chosen = look, choose, {}, None

    def add(self, name, text):
        look = self._look
        tab = look.frame(self)
        tab.pack(side="left", padx=(0, look.px(24)))
        button = tk.Button(
            tab, text=text, command=lambda: self._choose(name), font=STRONG, bg=look.page, activebackground=look.page,
            activeforeground=look.ink, relief="flat", overrelief="flat", bd=0, padx=0, pady=look.px(3), highlightthickness=0,
        )
        button.pack()
        line = tk.Frame(tab, height=look.px(2))
        line.pack(fill="x")
        self._tabs[name] = button, line
        for event, lit in (("<Enter>", True), ("<Leave>", False), ("<FocusIn>", True), ("<FocusOut>", False)):
            button.bind(event, lambda _, lit=lit: self._paint(name, lit))
        button.bind("<Return>", lambda _: button.invoke())
        self._paint(name, False)

    def set(self, chosen):
        self._chosen = chosen
        for name in self._tabs:
            self._paint(name, False)

    def rename(self, name, text):
        button = self._tabs[name][0]
        if button.cget("text") != text:
            button.configure(text=text)

    def _paint(self, name, lit):
        look, (button, line) = self._look, self._tabs[name]
        button.configure(fg=look.ink if lit or name == self._chosen else look.soft)
        line.configure(bg=look.ink if name == self._chosen else look.line if lit else look.page)


class Bar(tk.Canvas):
    """How much of the file is there, in the colours of the connections that brought it."""

    def __init__(self, parent, look, width):
        self._size = look.px(width), look.px(8)
        super().__init__(parent, width=self._size[0], height=self._size[1], bg=look.track, bd=0, highlightthickness=0)
        self._look, self._shown = look, None

    def set(self, parts):
        """parts: (kind of connection, share of the whole file) for each."""
        if parts == self._shown:
            return
        self._shown = parts
        self.delete("all")
        width, height = self._size
        gap, left = self._look.px(2), 0
        for kind, share in parts:
            right = left + share * width
            if right - left > gap:
                self.create_rectangle(left, 0, right, height, fill=getattr(self._look, kind), width=0)
                if right < width - 1:
                    self.create_rectangle(right - gap, 0, right, height, fill=self._look.page, width=0)
            left = right
