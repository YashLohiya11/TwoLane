"""Games and apps over both connections: puts the relay, the Windows setting and the game stores together."""
import os
import time
from dataclasses import dataclass

from . import NAME, VERSION, links, programs, settings, windows
from .epic import Helper
from .relay import CHECKS, PORT, AppView, Relay, friendly

JOURNAL = os.path.join(os.path.dirname(settings.FILE), "last-run.txt")
OPENING = 60.0          # seconds a store may take before we stop waiting for it
PATIENCE = 15.0         # seconds a store may take to close before the user is asked to help
GIVE_UP = 180.0


@dataclass(frozen=True)
class StoreView:
    store: programs.Store
    state: str              # closed, opening, closing, stuck (doesn't want to close), outside (opened without us) or ready
    app: AppView | None     # what it is downloading right now


class WholeComputer:
    def __init__(
        self, scan=links.scan, setting=None, stores=programs.STORES, running=programs.running, port=PORT, checks=CHECKS, journal=JOURNAL, helper=Helper,
    ):
        self.relay = Relay(scan, port=port, checks=checks)
        self.setting = setting or windows.Setting()
        self.helper = None              # the latest one that helped Epic, if any
        self._make_helper, self._help_epic, self._helping = helper, False, False
        self._stores, self._running, self._journal = stores, running, journal
        self._open = False              # the relay. Once open it stays, because programs may hold on to it
        self._now = set()               # the programs that are open
        self._family = set()            # those that got their way to the internet from a store we opened
        self._moves = {}                # store -> ("closing" or "opening", since when)
        self._looked = self._written = 0.0

    @property
    def on(self):
        return self.relay.on

    def turn_on(self):
        """Raises windows.InUse or an OSError if that isn't possible."""
        if not self._open:
            self.relay.start()
            self._open = True
        self.relay.on = True
        try:
            self.setting.turn_on(self.relay.script)
        except BaseException:
            self.relay.on = False
            raise
        self._arrange_help()

    @property
    def everything(self):
        """Whether all programs take part, or only game stores."""
        return self.relay.everything

    @everything.setter
    def everything(self, everything):
        before, self.relay.everything = self.relay.script, everything
        if self.on and self.relay.script != before:
            self.setting.turn_on(self.relay.script)

    @property
    def help_epic(self):
        """Whether Epic gets help. It uses one connection for a whole game, so the other one would have nothing to do."""
        return self._help_epic

    @help_epic.setter
    def help_epic(self, wanted):
        self._help_epic = wanted
        self._arrange_help()

    def _arrange_help(self):
        wanted = self.on and self._help_epic
        if wanted and not self._helping:
            self.helper = self._make_helper(self.relay, before=self.helper).start()
        elif self._helping and not wanted:
            self.helper.stop()
        self._helping = wanted

    @property
    def trouble(self):
        """Why we can't help Epic with what it is downloading, if there is a reason."""
        return self.helper.trouble if self._helping else ""

    @property
    def has_epic(self):
        return any(store.single and store.find() for store in self._stores)

    def turn_off(self):
        self.relay.on = False
        self._arrange_help()
        self._moves.clear()
        self._write_journal()
        self.setting.turn_off()

    def stop(self):
        """Afterwards, nothing passes through here any more."""
        self.relay.on = False
        self._arrange_help()
        if self._open:
            self.relay.stop()
            self._open = False

    def view(self):
        return self.relay.view()

    # --- Game stores ---

    def look(self, force=False):
        """Looks which programs are open. To be called often, it takes its time by itself."""
        now = time.monotonic()
        if not force and now - self._looked < 1:
            return
        self._looked, self._now = now, self._running()
        if self._open and not self.relay.alive:         # this should never happen
            self._open = False
            self.turn_off()
        came_by = self.relay.users()
        self._family |= {user.pid for user in came_by for store in self._stores if not store.asks_windows and user.name == store.file}
        self._family |= {program.pid for program in self._now if program.parent in self._family}
        for store in self._stores:
            self._go_on(store, now)
        if self.on and now - self._written > 10:
            self._write_journal()

    def stores(self):
        apps = {app.name: app for app in self.view().apps}
        return [StoreView(store, self._state(store), apps.get(friendly(store.file))) for store in self._stores if store.find()]

    def open(self, store):
        store.open(self.relay.port)
        self._moves[store.name] = "opening", time.monotonic()

    def restart(self, store):
        """A store decides how to reach the internet when it opens. So it has to open again."""
        store.close(self._pids(store))
        self._moves[store.name] = "closing", time.monotonic()

    def _go_on(self, store, now):
        """The next step of opening or closing a store."""
        move, since = self._moves.get(store.name, (None, 0))
        pids = self._pids(store)
        if move == "closing" and not pids:
            self.open(store)
        elif move == "closing" and now - since > GIVE_UP or move == "opening" and (now - since > OPENING or pids & self._came_by(store)):
            del self._moves[store.name]

    def _state(self, store):
        move, since = self._moves.get(store.name, (None, 0))
        if move == "closing" and time.monotonic() - since > PATIENCE:
            return "stuck"
        pids = self._pids(store)
        return move or ("closed" if not pids else "ready" if pids & self._came_by(store) else "outside")

    def _pids(self, store):
        return {program.pid for program in self._now if program.name == store.file}

    def _came_by(self, store):
        return {user.pid for user in self.relay.users() if user.name == store.file}

    # --- Leaving ---

    def needed_by(self):
        """The names of open programs that would lose their internet if the relay stopped.

        Most programs ask Windows for the way each time. Stores remember it until they close, and pass it on to their games.
        """
        stores = {store.file for store in self._stores}
        needing = [program.name for program in self.relay.users() & self._now if program.name in stores or program.pid in self._family]
        return sorted({friendly(name) for name in needing}, key=str.lower)

    def _write_journal(self):
        """Writes down what happened, for when something doesn't work. It stays on this computer."""
        self._written, view = time.monotonic(), self.view()
        lanes = ", ".join(f"{lane.label} {lane.state}" for lane in view.lanes)
        saved = ", ".join(f"{kind} {n / 1e6:.1f} MB" for kind, n in view.saved.items())
        lines = [f"{NAME} {VERSION}, {time.strftime('%Y-%m-%d %H:%M:%S')}. Connections: {lanes or 'none'}. So far: {saved or 'nothing'}."]
        if self.helper:
            lines.append(self.helper.story())
        lines += self.relay.journal
        try:
            os.makedirs(os.path.dirname(self._journal), exist_ok=True)
            with open(self._journal, "w", encoding="utf-8") as file:
                file.write("\n".join(lines) + "\n")
        except OSError:
            pass
