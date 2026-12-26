"""A made-up game, and a stand-in for Epic's launcher that installs it the way the real one does.

What the real one does was seen on 2026-12-26: it fetches pieces of 1 MB through one connection, 24 at a time, but takes a
piece from the game's folder if it is there. Files grow while they are being written.
"""
import hashlib
import http.client
import json
import os
import random
import shutil
import struct
import threading
import time
import zlib

PIECE = 50_000
SMALL = 100_000         # smaller files share pieces
IN_FLIGHT = 4


def text(words):
    return struct.pack("<i", len(words) + 1) + words.encode("latin-1") + b"\0" if words.isascii() else (
        struct.pack("<i", -(len(words) + 1)) + words.encode("utf-16-le") + b"\0\0")


def pack(contents, guid=bytes(16), number=0, stored=1):
    """A piece the way it travels."""
    body = zlib.compress(contents, 1) if stored & 1 else contents
    return struct.pack("<4I16sQB", 0xB1FE3AA2, 3, 66, len(body), guid, number, stored) + bytes(25) + body


def write_list(pieces, files, level=21, stored=1, tags=()):
    """Epic's list. pieces: (guid, hash, sha, group, size, size on the way) for each, files: path -> [(piece, offset, length)]."""
    def part(body):
        return struct.pack("<I", len(body) + 4) + body

    about = part(struct.pack("<BIBI", 0, level, 0, 0) + text("MadeUp") + text("1.0") + text("start.exe"))
    guids, hashes, shas, groups, sizes, packed = zip(*pieces)
    n = len(pieces)
    middle = part(
        struct.pack("<BI", 0, n) + b"".join(guids) + struct.pack(f"<{n}Q", *hashes) + b"".join(shas) + bytes(groups)
        + struct.pack(f"<{n}I", *sizes) + struct.pack(f"<{n}q", *packed)
    )
    n = len(files)
    end = part(
        struct.pack("<BI", 2, n) + b"".join(map(text, files)) + text("") * 0 + struct.pack("<i", 0) * n + bytes(20 * n) + bytes(n)
        + b"".join(struct.pack("<I", len(dict(tags).get(path, ()))) + b"".join(map(text, dict(tags).get(path, ()))) for path in files)
        + b"".join(
            struct.pack("<I", len(parts)) + b"".join(struct.pack("<I16s2I", 28, guids[piece], offset, length) for piece, offset, length in parts)
            for parts in files.values()
        ) + bytes(64 * n)
    )
    body = about + middle + end
    sent = zlib.compress(body) if stored & 1 else body
    return struct.pack("<4I20sBI", 0x44BEC00C, 41, len(body), len(sent), hashlib.sha1(body).digest(), stored, level) + sent


class FakeGame:
    """The files of a game, cut into pieces. `home` is where the launcher keeps its notes, `folder` where the game goes."""
    SCALE = 20          # how much smaller it is than a real one

    def __init__(self, home, folder, sizes, site=None, tags=(), kind="Install", app="MadeUp"):
        chance = random.Random(5)
        self.home, self.folder, self.app, self.kind = home, folder, app, kind
        self.cache = os.path.join(folder, ".egstore", "chunk_cache")
        self.files = {path: chance.randbytes(size) for path, size in sizes.items()}
        self.parts, contents = {path: [] for path in sizes}, []
        room = 0                                    # what is left in the last piece for small files
        for path, whole in self.files.items():
            if len(whole) <= SMALL:
                if len(whole) > room:
                    contents.append(b"")
                    shared, room = len(contents) - 1, PIECE
                self.parts[path].append((shared, PIECE - room, len(whole)))
                contents[shared] += whole
                room -= len(whole)
            else:
                for at in range(0, len(whole), PIECE):
                    self.parts[path].append((len(contents), 0, len(whole[at:at + PIECE])))
                    contents.append(whole[at:at + PIECE])
        self.contents = contents
        self.guids = [chance.randbytes(16) for _ in contents]
        self.names = ["%08X%08X%08X%08X" % struct.unpack("<4I", guid) for guid in self.guids]
        self.raw = [pack(piece, guid, number) for number, (piece, guid) in enumerate(zip(contents, self.guids))]
        self.pieces = [
            (guid, number, hashlib.sha1(piece).digest(), number % 100, len(piece), len(raw))
            for number, (guid, piece, raw) in enumerate(zip(self.guids, contents, self.raw))
        ]
        self.list = write_list(self.pieces, self.parts, tags=tags)
        self.paths = [f"/Builds/made-up/ChunksV4/{number % 100:02d}/{number:016X}_{name}.chunk" for number, name in enumerate(self.names)]
        if site:
            site.files = dict(zip(self.paths, self.raw))
        self.root = (site.root if site else "https://example.org") + "/Builds/made-up"

    def begin(self, told=True):
        """Epic has prepared everything and starts to download. `told`: and has noted down where it comes from."""
        os.makedirs(self.cache)
        os.makedirs(os.path.join(self.home, "logs"), exist_ok=True)
        with open(os.path.join(self.cache, ".resume_manifest.build"), "w") as file:
            file.write(f"{self.app}\n1.0")
        with open(os.path.join(self.cache, ".resume_manifest.bin"), "wb") as file:
            file.write(self.list)
        if told:
            self.tell_source()
        self.say("Active")

    def tell_source(self):
        self.note(f"CDN selector initialized cdn_count=3 first_cdn={self.root} category=Download.CdnSelectorInit count=3 url={self.root}")

    def note(self, words):
        """A line in the launcher's log."""
        with open(os.path.join(self.home, "logs", "EpicGamesLauncher_2026-12-26_08-56-19.log"), "a") as file:
            file.write(f"2026-12-26T08:56:30Z DEBUG x: {words}\n")

    def say(self, state):
        """What the launcher notes down about this download."""
        os.makedirs(os.path.join(self.home, "download"), exist_ok=True)
        job = {"kind": self.kind, "state": state, "dir": self.folder, "app_id": {"namespaceId": "n", "itemId": "i", "appName": self.app}}
        with open(os.path.join(self.home, "download", "queue.json"), "w") as file:
            json.dump({"version": 1, "operations": [job] if state else []}, file)

    def piece_file(self, piece):
        return os.path.join(self.cache, self.names[piece] + ".chunk")

    def waiting(self):
        """The pieces in the folder."""
        return {piece for piece, name in enumerate(self.names) if os.path.exists(os.path.join(self.cache, name + ".chunk"))}

    def damaged(self):
        """Files that aren't what they should be."""
        def read(path):
            try:
                with open(os.path.join(self.folder, path), "rb") as file:
                    return file.read()
            except OSError:
                return None
        return [path for path, whole in self.files.items() if read(path) != whole]


class FakeEpic(threading.Thread):
    """Installs a made-up game: huge files first, then the others in the order of the list."""

    def __init__(self, game, port, looks=True, shows=True, tells=True, huge=1_000_000):
        """`looks` into the folder, `shows` how far it is, and `tells` how much it has taken from there."""
        super().__init__(daemon=True)
        self.game, self.port, self.looks, self.shows, self.tells, self.huge = game, port, looks, shows, tells, huge
        self.fetched, self.taken, self.paused, self.mistakes = [], [], threading.Event(), []
        self._line = self.host = None

    def run(self):
        game = self.game
        order = sorted((path for path in game.files if len(game.files[path]) >= self.huge), key=lambda path: -len(game.files[path]))
        order += [path for path in game.files if path not in order]
        steps = [(path, *part) for path in order for part in game.parts[path]]
        pieces = list(dict.fromkeys(step[1] for step in steps))
        place, there, written = {piece: number for number, piece in enumerate(pieces)}, {}, 0
        for number, piece in enumerate(pieces + [None] * IN_FLIGHT):
            while self.paused.is_set():
                time.sleep(0.02)
            if piece is not None:
                there[piece] = self._look(piece) or self._fetch(piece)
            while written < len(steps) and place[steps[written][1]] <= number - IN_FLIGHT:
                path, one, offset, length = steps[written]
                self._write(path, there[one][offset:offset + length])
                written += 1
            if self.tells and number % 5 == 0:
                game.note(f"Eager assembly progress assembled_mb=1 spill_read_mb={sum(len(game.contents[one]) for one in self.taken) * game.SCALE // 10**6} bp_waits=0")
        if self._line:
            self._line.close()
        if not self.shows:
            for path in game.files:
                os.makedirs(os.path.dirname(os.path.join(game.folder, path)), exist_ok=True)
                os.replace(os.path.join(game.folder, ".egstore", "hidden", path), os.path.join(game.folder, path))
        game.say(None)
        shutil.rmtree(os.path.join(game.folder, ".egstore"), ignore_errors=True)

    def _write(self, path, contents):
        path = os.path.join(self.game.folder, *([] if self.shows else [".egstore", "hidden"]), path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "ab") as file:
            file.write(contents)

    def _look(self, piece):
        """Takes a piece from the folder, if it is there and in order."""
        try:
            with open(self.game.piece_file(piece), "rb") as file:
                contents = file.read()
        except OSError:
            return None
        if not self.looks:
            return None
        if contents != self.game.contents[piece]:
            self.mistakes.append(piece)
            return None
        self.taken.append(piece)
        return contents

    def _fetch(self, piece):
        game = self.game
        usual, port = game.root.split("/")[2].split(":")
        while True:
            try:
                if self._line and self._to != (self.host or usual):
                    self._line.close()
                    self._line = None
                if not self._line:
                    self._to = self.host or usual
                    self._line = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
                    self._line.set_tunnel(self._to, int(port))
                self._line.request("GET", game.paths[piece])
                answer = self._line.getresponse()
                raw = answer.read()
                if answer.status == 200 and raw == game.raw[piece]:
                    self.fetched.append(piece)
                    return game.contents[piece]
            except (OSError, http.client.HTTPException):
                pass
            self._line and self._line.close()
            self._line = None
            time.sleep(0.05)
