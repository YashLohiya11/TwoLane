"""The first page of the window: one file, from its link."""
import ctypes
import os
import subprocess
import tkinter as tk
from tkinter import filedialog, messagebox

from . import NAME, VERSION, engine, words
from .look import ORDER, SMALL, STRONG, TEXT, WIDTH, Bar, Limit, shorten, show
from .page import Page
from .web import Problem

RUNNING = ("checking", "downloading", "waiting")
BUTTONS = {                     # what can be done with a download, per state
    "checking": ("Cancel",),
    "downloading": ("Pause", "Cancel"),
    "waiting": ("Pause", "Cancel"),
    "paused": ("Resume", "Delete"),
    "failed": ("Try again",),
    "done": ("Show in folder",),
}
MOST_UNFINISHED = 3             # rows in the list


class FilePage(Page):
    """The one download it is working on, and those that are not finished."""

    def __init__(self, app, parent):
        super().__init__(app, parent)
        self.job = None
        self.notice = ""            # something to say while there is no download
        self._state = None
        self._build()
        self._list_unfinished()

    # --- What it looks like ---

    def _build(self):
        look, px = self.look, self.look.px
        look.label(self, "Download link").grid(sticky="w")
        row = look.frame(self)
        row.grid(sticky="ew", pady=(px(4), px(14)))
        self.link = tk.StringVar(self.root)
        box = look.text_box(row, self.link)
        box.pack(side="left", fill="x", expand=True)
        self.link_box = box.entry
        self.link_box.bind("<Return>", lambda _: self._download())
        self.link_box.focus_set()
        self.paste_button = look.button(row, "Paste", self._paste)
        self.paste_button.pack(side="left", padx=px(8), fill="y")
        self.start_button = look.button(row, "Download", self._download, main=True)
        self.start_button.pack(side="left", fill="y")

        row = look.frame(self)
        row.grid(sticky="ew")
        look.label(row, "Save in", colour=look.soft).pack(side="left")
        self.folder_label = look.label(row)
        self.folder_label.pack(side="left", padx=px(6))
        self.folder_button = look.button(row, "Change", self._change_folder)
        self.folder_button.pack(side="right")
        self._show_folder()

        self.limit = Limit(self, look, "Use at most", "GB of mobile data per download", self.settings.limit_on, self.settings.limit_gb, self._limit_changed)
        self.limit.grid(sticky="w", pady=(px(10), 0))

        self.add_line()
        self.add_connections()

        self.job_area = area = look.frame(self)
        area.grid(sticky="ew", pady=(px(18), 0))
        area.columnconfigure(0, weight=1)
        self.name = look.label(area, "", STRONG)
        self.bar = Bar(area, look, WIDTH)
        self.details = look.label(area, "", SMALL, look.soft)
        self.name.grid(sticky="w")
        self.bar.grid(sticky="w", pady=(px(8), px(6)))
        self.details.grid(sticky="w")
        self.add_message(area)
        buttons = look.frame(area)
        buttons.grid(sticky="w", pady=(px(12), 0))
        self.buttons = {
            "Pause": look.button(buttons, "Pause", self._pause),
            "Resume": look.button(buttons, "Resume", self._again),
            "Try again": look.button(buttons, "Try again", self._again),
            "Show in folder": look.button(buttons, "Show in folder", self._show_in_folder),
            "Cancel": look.button(buttons, "Cancel", self._delete),
            "Delete": look.button(buttons, "Delete", self._delete),
        }
        for column, button in enumerate(self.buttons.values()):
            button.grid(row=0, column=column, padx=(0, px(8)))

        self.unfinished = look.frame(self)
        self.unfinished.grid(sticky="ew", pady=(px(18), 0))
        self.unfinished.columnconfigure(0, weight=1)

    # --- Keeping it up to date ---

    @property
    def running(self):
        return self.job is not None and self.job.view().state in RUNNING

    def refresh(self):
        view = self.job.view() if self.job else None
        if view and view.state == "cancelled":
            self.job = view = None
        state = view.state if view else None
        if state != self._state:
            self._state = state
            self._new_state(view)
        hint = "On any website, right-click the download button and choose “Copy link”. Then press Paste."
        self.show_connections(view if view and state in RUNNING else None, [hint] if not view and not self.link.get() else [])
        self._show_download(view)

    def title(self):
        view = self.job.view() if self.job else None
        if view and view.name and view.size is not None and view.state != "done":
            return f"{view.done * 100 // max(view.size, 1)}% · {NAME}"
        return f"{NAME} {VERSION}"

    def _new_state(self, view):
        running = view is not None and view.state in RUNNING
        for widget in (self.link_box, self.paste_button, self.start_button, self.folder_button):
            widget.configure(state="disabled" if running else "normal")
        for button in (self.paste_button, self.start_button, self.folder_button):
            button.repaint()
        possible = BUTTONS[view.state] if view else ()
        if view and view.state == "failed" and view.can_resume:
            possible = BUTTONS["paused"]
        for name, button in self.buttons.items():
            show(button, name in possible)
        if view and view.state == "done":
            self.link.set("")
        if view and view.state in ("done", "failed") and self.root.focus_displayof() is None:
            ctypes.windll.user32.FlashWindow(int(self.root.wm_frame(), 16), True)
        self._list_unfinished()

    def _show_download(self, view):
        look = self.look
        icon, colour, text = "", look.ink, self.notice
        if view is None:
            if text:
                icon, colour = "⚠", look.warning
        elif view.state == "done":
            icon, colour, text = "✓", look.good, f"Finished, at {words.mbps(view.average)} on average. {view.message}".strip()
        elif view.state == "failed":
            icon, colour, text = "✕", look.bad, view.message
        elif view.state == "waiting":
            icon, colour, text = "⚠", look.warning, view.message
        else:
            text = "Paused." if view.state == "paused" else view.message
        self.say(text, icon, colour)

        named = view is not None and bool(view.name)
        for widget in (self.name, self.bar, self.details):
            show(widget, named)
        show(self.job_area, named or bool(text))
        if named:
            self.name.configure(text=shorten(view.name, STRONG, look.px(WIDTH), self.root))
            size = view.size or view.done or 1
            self.bar.set([(kind, view.saved.get(kind, 0) / size) for kind in ORDER])
            details = words.size(view.done)
            if view.size is not None and view.state != "done":
                details += f" of {words.size(view.size)} · {view.done * 100 // max(view.size, 1)}%"
            if view.state == "downloading" and view.seconds_left is not None:
                details += f" · {words.about(view.seconds_left)} left"
            if view.state not in RUNNING:
                split = [(kind, view.saved.get(kind, 0)) for kind in ORDER if view.saved.get(kind)]
                names = {"wifi": "WiFi", "cable": "cable", "phone": "phone"}
                if split:
                    details += " · " + ", ".join(f"{words.size(n)} over {names[kind]}" for kind, n in split)
            self.details.configure(text=details)

    def _list_unfinished(self):
        look, px = self.look, self.look.px
        for old in self.unfinished.winfo_children():
            old.destroy()
        view = self.job.view() if self.job else None
        items = []
        if not (view and view.state in RUNNING):
            current = view.part if view and view.can_resume else None
            items = [item for item in engine.unfinished(self.settings.folder) if item.part != current]
        show(self.unfinished, bool(items))
        if not items:
            return
        look.label(self.unfinished, "Unfinished downloads", STRONG).grid(sticky="w", pady=(0, px(4)))
        for item in items[:MOST_UNFINISHED]:
            row = look.frame(self.unfinished)
            row.grid(sticky="ew", pady=px(4))
            row.columnconfigure(0, weight=1)
            look.label(row, shorten(item.name, TEXT, px(WIDTH - 200), self.root)).grid(row=0, column=0, sticky="w")
            look.label(row, f"{words.size(item.done)} of {words.size(item.size)}", SMALL, look.soft).grid(row=1, column=0, sticky="w")
            look.button(row, "Resume", lambda item=item: self._start(item.url)).grid(row=0, column=1, rowspan=2, padx=px(8))
            look.button(row, "Delete", lambda item=item: self._forget(item)).grid(row=0, column=2, rowspan=2)
        if len(items) > MOST_UNFINISHED:
            look.label(self.unfinished, f"and {len(items) - MOST_UNFINISHED} more", SMALL, look.soft).grid(sticky="w")

    def _show_folder(self):
        self.folder_label.configure(text=shorten(self.settings.folder, TEXT, self.look.px(WIDTH - 170), self.root))

    # --- What the buttons do ---

    def _paste(self):
        try:
            self.link.set(self.root.clipboard_get().strip())
        except tk.TclError:
            pass                                # nothing to paste, or a picture
        self.link_box.focus_set()

    def _download(self):
        if not self.running:
            self._start(self.link.get())

    def _start(self, url, folder=None):
        if not self.limit.is_clear():
            return self._tell("Type how many GB the phone may use, like 2 or 0.5.")
        try:
            job = engine.Download(url, folder or self.settings.folder, self.limit.bytes(), self.app.scan)
        except Problem as problem:
            return self._tell(str(problem))
        self.job, self.notice = job.start(), ""
        self.link.set(url)
        self.refresh()

    def _tell(self, text):
        self.job, self.notice, self._state = None, text, "new"
        self.refresh()

    def _pause(self):
        self.job.pause()

    def _again(self):
        self._start(self.job.url, self.job.folder)

    def _delete(self):
        """Cancel, or delete what was kept."""
        done = self.job.view().done
        if done and not messagebox.askyesno(NAME, f"Delete the {words.size(done)} downloaded so far?", parent=self.root):
            return
        self.job.cancel()

    def _forget(self, item):
        if messagebox.askyesno(NAME, f"Delete the unfinished download of {item.name}?", parent=self.root):
            engine.forget(item)
            self._list_unfinished()

    def _show_in_folder(self):
        subprocess.Popen(f'explorer /select,"{self.job.path}"')

    def _change_folder(self):
        folder = filedialog.askdirectory(parent=self.root, initialdir=self.settings.folder, mustexist=True)
        if folder:
            self.settings.folder = os.path.normpath(folder)
            self.settings.save()
            self._show_folder()
            self._list_unfinished()

    def _limit_changed(self):
        self.settings.limit_on = self.limit.on.get()
        self.settings.limit_gb = self.limit.gb() or self.settings.limit_gb
        self.settings.save()
        if self.job and self.limit.is_clear():
            self.job.phone_limit = self.limit.bytes()

    # --- Closing ---

    def question(self):
        """What to ask before the window closes, if anything."""
        view = self.job.view() if self.job else None
        if not view or view.state not in RUNNING:
            return None
        if view.done and not view.can_resume:
            return f"This site can't resume downloads, so closing {NAME} means starting over. Close it?"
        return f"Close {NAME}? The download stops, and you can resume it next time."

    def leave(self):
        if self.running:
            self.job.pause()
            self.job.wait(5)
