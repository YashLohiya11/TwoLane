"""Tests for the help that Epic's launcher gets. The game, the launcher and the internet are made up."""
import hashlib
import http.client
import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

from tests.engine_case import MB, PHONE, WIFI
from tests.fakeepic import PIECE, FakeEpic, FakeGame, pack, write_list
from tests.fakesite import PHONE_IP, WIFI_IP, FakeSite
from twolane import epic, relay
from twolane.epic import Game, GameList, Helper, Strange
from twolane.programs import EPIC, Program
from twolane.relay import Relay


class EpicCase(unittest.TestCase):
    """Everything is 20 times smaller than in real life, so that nothing takes long."""
    FILES = {"a.txt": 10, "Data/one.pak": 700_000, "Data/two.pak": 1_600_000, "b.txt": 30_000, "Data/three.pak": 2_000_000, "c.txt": 30_000, "Data/four.pak": 500_000}

    def setUp(self):
        self.scratch = tempfile.mkdtemp(prefix="two lane test ")
        self.addCleanup(shutil.rmtree, self.scratch, True)
        for name, value in dict(BIG=100_000, HUGE=1_000_000, KEEP=0.3).items():
            patch = mock.patch.object(epic, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def made_up(self, files=None, site=None, **options):
        game = FakeGame(os.path.join(self.scratch, "home"), os.path.join(self.scratch, "My Game"), files or self.FILES, site, **options)
        game.begin()
        return game


class ListCase(EpicCase):
    def test_reads_a_list(self):
        game = self.made_up({"a.txt": 10, "Größe/big.pak": 230_000, "b.txt": 20}, tags={"b.txt": ("extra",)})
        read = GameList(game.list)
        self.assertEqual([read.name(piece) for piece in range(len(read.sizes))], game.names)
        self.assertEqual([read.path(piece) for piece in range(len(read.sizes))], ["/ChunksV4/" + path.split("/ChunksV4/")[1] for path in game.paths])
        self.assertEqual(list(read.sizes), [len(piece) for piece in game.contents])
        self.assertEqual(list(read.packed), [len(raw) for raw in game.raw])
        self.assertEqual([(file.path, file.size, list(file.ends), file.optional) for file in read.files], [
            ("a.txt", 10, [10], False), ("Größe\\big.pak", 230_000, [50_000, 100_000, 150_000, 200_000, 230_000], False), ("b.txt", 20, [20], True),
        ])
        self.assertEqual(list(read.files[1].pieces), [piece for piece, _, _ in game.parts["Größe/big.pak"]])

    def test_older_games(self):
        game = self.made_up({"a.pak": 120_000})
        for level, folder in {2: "Chunks", 5: "ChunksV2", 14: "ChunksV3", 15: "ChunksV4"}.items():
            self.assertEqual(GameList(write_list(game.pieces, game.parts, level)).path(1).split("/")[1], folder)

    def test_leaves_what_it_does_not_know_alone(self):
        game = self.made_up({"a.pak": 120_000})
        good = game.list
        for name, raw in {
            "empty": b"", "something else": b'{"ManifestFileVersion": "013000000000"}', "cut off": good[:-9], "damaged": good[:60] + b"\1" + good[61:],
            "encrypted": write_list(game.pieces, game.parts, stored=3), "a way out": write_list(game.pieces, {"../a.pak": game.parts["a.pak"]}),
            "another disk": write_list(game.pieces, {"C:/a.pak": game.parts["a.pak"]}),
        }.items():
            with self.subTest(name), self.assertRaises(Strange):
                GameList(raw)

    def test_unpacks_a_piece(self):
        contents = b"seven" * 9000
        sha = hashlib.sha1(contents).digest()
        for stored in (0, 1):
            self.assertEqual(epic.unpack(pack(contents, stored=stored), len(contents), sha), contents)
        with self.assertRaises(Strange):
            epic.unpack(pack(contents, stored=3), len(contents), sha)
        whole = pack(contents)
        for damaged in (b"", whole[:50], whole[:-20], whole[:200] + b"\1\2\3" + whole[203:], pack(b"something else"), pack(contents + b"more")):
            self.assertIsNone(epic.unpack(damaged, len(contents), sha))


class NotesCase(EpicCase):
    """What the launcher writes down."""

    def test_the_game_it_installs(self):
        game = self.made_up()
        self.assertEqual(epic.current_job(game.home), (game.folder, "MadeUp", True))
        self.assertEqual(epic.source(game.home), (game.root, {"example.org"}))
        game.say("Paused")
        self.assertIsNone(epic.current_job(game.home))
        game.say(None)
        self.assertIsNone(epic.current_job(game.home))

    def test_an_update(self):
        self.assertFalse(epic.current_job(self.made_up(kind="Update").home)[2])

    def test_no_epic_and_nonsense(self):
        home = os.path.join(self.scratch, "home")
        self.assertIsNone(epic.current_job(home))
        self.assertEqual(epic.source(home), (None, set()))
        self.made_up()
        for words in ("", "[]", "{", '{"operations": 3}', '{"operations": [{"state": "Active"}]}', '{"operations": [7]}'):
            with open(os.path.join(home, "download", "queue.json"), "w") as file:
                file.write(words)
            self.assertIsNone(epic.current_job(home), words)

    def test_the_last_download_counts(self):
        game = self.made_up()
        log = os.path.join(game.home, "logs", "EpicGamesLauncher_2026-12-26_08-56-19.log")
        with open(log, "a") as file:
            file.write("x first_cdn=https://second.example/Builds/x/default category=y\nz: chunk CDN host Third.example answered in HTTP/2.0 category=y\n")
        self.assertEqual(epic.source(game.home), ("https://second.example/Builds/x/default", {"example.org", "second.example", "third.example"}))
        with open(log.replace("08-56", "09-30"), "w") as file:
            file.write("x first_cdn=https://third.example/Builds/z category=y\n")
        os.utime(log, (1, 1))
        self.assertEqual(epic.source(game.home), ("https://third.example/Builds/z", {"third.example"}))


    def test_how_much_epic_took_from_the_folder(self):
        game = self.made_up()
        self.assertIsNone(epic.taken(game.home))
        for words in ("a spill_read_mb=7 b", "a spill_read_mb=56 bp_waits=0", "x" * 200_000, "spill_read_mb=74 bp_waits=0", "y" * 5000):
            game.note(words)
        self.assertEqual(epic.taken(game.home), 74e6)
        self.assertIsNone(epic.taken(os.path.join(self.scratch, "nowhere")))


class GameCase(EpicCase):
    """Which piece comes next, and what happens to it."""

    def setUp(self):
        super().setUp()
        self.fake = self.made_up()
        self.game = Game(self.fake.folder, "MadeUp")
        self.game.look()

    def write(self, path, size=None):
        path, contents = os.path.normpath(os.path.join("\\\\?\\" + self.fake.folder, path)), self.fake.files[path]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as file:
            file.write(contents[:size])

    def numbers(self, path):
        return [piece for piece, _, _ in self.fake.parts[path]]

    def take_all(self, ahead=0):
        found = []
        while (piece := self.game.take(ahead)) is not None:
            found.append(piece)
        return found

    def test_the_order(self):
        """Huge files first, the largest one before the others. Then as listed, and small files at the very end."""
        self.assertEqual(self.take_all(), [
            piece for path in ("Data/three.pak", "Data/two.pak", "Data/one.pak", "Data/four.pak") for piece in self.numbers(path)
        ] + sorted({piece for path in ("a.txt", "b.txt", "c.txt") for piece in self.numbers(path)}))

    def test_leaves_the_next_pieces_to_epic(self):
        three = self.numbers("Data/three.pak")
        self.assertEqual(self.game.take(10), three[10])
        self.assertEqual(self.game.take(10), three[11])

    def test_every_kind_of_file_keeps_its_distance(self):
        """We don't know when Epic switches between the huge files, the small ones and the others."""
        taken = self.take_all(ahead=3)
        for kind in (("Data/three.pak", "Data/two.pak"), ("Data/one.pak", "Data/four.pak"), ("a.txt", "b.txt", "c.txt")):
            pieces = list(dict.fromkeys(piece for path in kind for piece in self.numbers(path)))
            self.assertEqual([piece for piece in pieces if piece not in taken], pieces[:3])

    def test_keeps_away_from_every_file_epic_is_writing(self):
        """Even if it isn't its turn, as far as we know."""
        self.write("Data/four.pak", 2 * PIECE)
        self.game.look()
        taken, rest = self.take_all(ahead=3), self.numbers("Data/four.pak")[2:]
        self.assertEqual([piece for piece in rest if piece not in taken], rest[:3])

    def test_a_folder_it_may_not_write_to(self):
        with mock.patch.object(epic, "ENOUGH", 3), mock.patch.object(epic.os, "replace", side_effect=PermissionError("no")):
            for _ in range(3):
                with self.assertRaises(PermissionError):
                    piece = self.game.take(0)
                    self.game.put(piece, self.fake.contents[piece])
            with self.assertRaises(Strange):
                self.game.put(piece, self.fake.contents[piece])
        self.assertEqual([name for name in os.listdir(self.fake.cache) if name.endswith(".new")], [])

    def test_a_piece_with_many_small_files_counts_once(self):
        shutil.rmtree(self.fake.folder)
        self.fake = self.made_up({f"small{number:02d}.txt": 5000 for number in range(60)})     # ten in each piece
        self.game = Game(self.fake.folder, "MadeUp")
        self.assertEqual(self.take_all(ahead=4), [4, 5])

    def test_pieces_that_are_there_do_not_count(self):
        """Epic skips them, so it gets to the next ones sooner."""
        three = self.numbers("Data/three.pak")
        for piece in three[2:8]:
            with open(self.fake.piece_file(piece), "wb") as file:
                file.write(self.fake.contents[piece])
        game = Game(self.fake.folder, "MadeUp")
        game.look()
        self.assertEqual(game.take(10), three[16])

    def test_goes_along_with_epic(self):
        self.write("Data/three.pak")
        self.write("Data/two.pak", 7 * PIECE + 20)
        self.game.look()
        self.assertEqual(self.game.take(3), self.numbers("Data/two.pak")[10])
        self.assertEqual(self.game.came, sum(len(self.fake.raw[piece]) for piece in self.numbers("Data/three.pak") + self.numbers("Data/two.pak")[:7]))

    def test_what_was_there_before_does_not_count_as_coming(self):
        self.write("Data/three.pak")
        game = Game(self.fake.folder, "MadeUp")
        game.look()
        self.assertEqual(game.came, 0)

    def test_very_long_paths(self):
        """Windows only takes more than 260 characters if it is asked the right way."""
        shutil.rmtree(self.fake.folder)
        self.assertEqual(epic._long("C:\\Games"), "\\\\?\\C:\\Games")
        self.assertEqual(epic._long("\\\\server\\games"), "\\\\server\\games")
        name = "/".join(["a folder with quite a long name"] * 9) + "/big.pak"
        self.fake = self.made_up({name: 300_000, "b.pak": 200_000})
        self.game = Game(self.fake.folder, "MadeUp")
        for everywhere in (False, True):
            self.write(name, (2 + everywhere) * PIECE)
            self.game.look(everywhere)
            self.assertEqual(self.game.came, sum(map(len, self.fake.raw[:2 + everywhere])))

    def many_small_files(self, n=400):
        shutil.rmtree(self.fake.folder)
        self.fake = self.made_up({f"small/{number:03d}.txt": 2500 for number in range(n)})        # 20 in each piece
        self.game = Game(self.fake.folder, "MadeUp")

    def test_looks_only_where_epic_is(self):
        """A game can have 20,000 files. Looking at all of them takes a while, on a slow disk even many seconds."""
        self.many_small_files()
        with (
            mock.patch.object(epic, "FURTHER", 20, create=True), mock.patch.object(epic.os, "stat", side_effect=os.stat) as stat,
            mock.patch.object(epic.os, "scandir", side_effect=AssertionError("it shouldn't look everywhere")),
        ):
            self.game.look()
            self.assertLess(stat.call_count, 25)
            for number in range(100):
                self.write(f"small/{number:03d}.txt")
            stat.reset_mock()
            self.game.look()
            self.assertLess(stat.call_count, 125)
        self.assertEqual(self.game.take(0), 5)              # the first 100 files are 5 pieces
        self.assertEqual(self.game.came, sum(map(len, self.fake.raw[:5])))

    def test_looks_everywhere_now_and_then(self):
        """In case Epic doesn't keep to the order."""
        self.many_small_files()
        with mock.patch.object(epic, "FURTHER", 20, create=True), mock.patch.object(epic, "EVERYWHERE", 0.3, create=True):
            self.game.look(everywhere=True)
            self.write("small/390.txt")
            self.game.look()
            self.assertEqual(self.game.came, 0)
            time.sleep(0.35)
            self.game.look()
            self.assertGreater(self.game.came, 0)
        self.assertEqual(len(self.game._todo[2]), 399)

    def test_nothing_left(self):
        self.take_all()
        with mock.patch.object(epic, "bisect_right", side_effect=AssertionError("it shouldn't look through everything again")):
            self.assertIsNone(self.game.take(0))
        self.write("Data/three.pak", 3 * PIECE)
        self.game.look()
        self.assertIsNone(self.game.take(0))

    def test_knows_its_own_pieces_after_a_break(self):
        ours, gone = self.game.take(0), self.game.take(0)
        for piece in (ours, gone):
            self.game.put(piece, self.fake.contents[piece])
        os.remove(self.fake.piece_file(gone))
        again = Game(self.fake.folder, "MadeUp", before=self.game)
        self.assertEqual(set(again.brought), {ours})
        self.assertEqual(again.take(0), gone)
        os.remove(self.fake.piece_file(ours))
        other = FakeGame(self.fake.home, os.path.join(self.scratch, "Other"), {"x.pak": 300_000})
        other.begin()
        self.assertEqual(Game(other.folder, "MadeUp", before=self.game).brought, {})

    def test_removes_half_written_pieces_of_a_sudden_end(self):
        half = self.fake.piece_file(3) + ".new"
        foreign = os.path.join(self.fake.cache, "notes.new")
        for path in (half, foreign):
            open(path, "w").close()
        Game(self.fake.folder, "MadeUp")
        self.assertEqual([os.path.exists(path) for path in (half, foreign)], [False, True])

    def test_gives_a_piece_back(self):
        first = self.game.take(0)
        self.game.release(first)
        self.assertEqual(self.game.take(0), first)

    def test_puts_a_piece_where_epic_looks(self):
        piece = self.game.take(5)
        self.game.put(piece, self.fake.contents[piece])
        with open(self.fake.piece_file(piece), "rb") as file:
            self.assertEqual(file.read(), self.fake.contents[piece])
        self.assertEqual(len(os.listdir(self.fake.cache)), 3)           # Epic's two notes and this

    def test_too_late(self):
        piece = self.game.take(0)
        self.write("Data/three.pak", 3 * PIECE)
        self.game.look()
        self.game.put(piece, self.fake.contents[piece])
        self.assertEqual(self.fake.waiting(), set())

    def test_tidies_up_only_its_own_pieces(self):
        three = self.numbers("Data/three.pak")
        epics = three[-1]
        with open(self.fake.piece_file(epics), "wb") as file:
            file.write(self.fake.contents[epics])
        game = Game(self.fake.folder, "MadeUp")
        game.look()
        ours = [game.take(0) for _ in range(3)]
        for piece in ours:
            game.put(piece, self.fake.contents[piece])
        self.write("Data/three.pak", 2 * PIECE)
        game.look()
        game.tidy()
        self.assertEqual(self.fake.waiting(), {*ours, epics})           # Epic may not have finished with them
        time.sleep(0.4)
        game.tidy()
        self.assertEqual(self.fake.waiting(), {ours[2], epics})
        self.assertEqual(game.helped, sum(len(self.fake.raw[piece]) for piece in ours[:2]))
        self.write("Data/three.pak")
        for _ in range(2):
            game.look()
            game.tidy()
            time.sleep(0.4)
        self.assertEqual(self.fake.waiting(), {epics})

    def test_a_piece_for_several_files_stays_until_the_last_one(self):
        shared = self.numbers("a.txt")[0]
        self.assertEqual(shared, self.numbers("b.txt")[0])
        while (piece := self.game.take(0)) != shared:
            pass
        self.game.put(piece, self.fake.contents[piece])
        self.write("a.txt")
        for _ in range(2):
            self.game.look()
            self.game.tidy()
            time.sleep(0.4)
        self.assertEqual(self.fake.waiting(), {shared})
        self.write("b.txt")
        for _ in range(2):
            self.game.look()
            self.game.tidy()
            time.sleep(0.4)
        self.assertEqual(self.fake.waiting(), set())

    def test_optional_files(self):
        """Another language, for example. We can't tell whether the user has chosen it, so we don't fetch it, but we do keep what it needs."""
        shutil.rmtree(self.fake.folder)
        self.fake = self.made_up(tags={"b.txt": ("german",), "Data/one.pak": ("german",)})
        self.game = Game(self.fake.folder, "MadeUp")
        shared = self.numbers("a.txt")[0]
        taken = self.take_all()
        self.assertFalse(set(taken) & set(self.numbers("Data/one.pak")))
        self.game.put(shared, self.fake.contents[shared])
        self.write("a.txt")
        for _ in range(2):
            self.game.look()
            self.game.tidy()
            time.sleep(0.4)
        self.assertEqual(self.fake.waiting(), {shared})     # b.txt may need it as well
        self.write("b.txt")
        for _ in range(2):
            self.game.look(everywhere=True)
            self.game.tidy()
            time.sleep(0.4)
        self.assertEqual(self.fake.waiting(), set())

    def test_never_makes_a_folder(self):
        """The user may have cancelled the download, and Epic has removed everything."""
        piece = self.game.take(0)
        shutil.rmtree(self.fake.folder)
        with self.assertRaises(OSError):
            self.game.put(piece, self.fake.contents[piece])
        self.game.look()
        self.game.tidy()
        self.assertFalse(os.path.exists(self.fake.folder))

    def test_another_game(self):
        with self.assertRaises(Strange):
            Game(self.fake.folder, "SomethingElse")

    def test_not_ready_yet(self):
        os.remove(os.path.join(self.fake.cache, ".resume_manifest.bin"))
        with self.assertRaises(FileNotFoundError):
            Game(self.fake.folder, "MadeUp")


class HelpCase(EpicCase):
    """The whole thing: a relay, a site with both connections, a launcher and the help."""
    FILES = {
        "start.exe": 90_000, "Data/a.pak": 600_000, "Data/huge.pak": 2_000_000, "x.txt": 40_000, "y.txt": 45_000, "Data/b.pak": 1_300_000, "z.txt": 60_000,
    }
    SIZE = sum(FILES.values())          # 4.1 MB

    def setUp(self):
        super().setUp()
        for name, value in dict(TEAM=3, IN_FLIGHT=6, REACTION=0.4, PROOF=0.2 * MB, DOUBT=0.35 * MB, UNUSED=0.15 * MB, TAKES=0.2, LONG=1.0, SPARE=0.1, READ_AGAIN=0.2, PAUSE=0.05, BUSY_SPEED=1000, ROOM=1e6, STILL=0.8).items():
            patch = mock.patch.object(epic, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.usual, self.links = PHONE_IP, [WIFI, PHONE]
        patch = mock.patch.object(epic, "taken", side_effect=lambda home, real=epic.taken: real(home) and real(home) / FakeGame.SCALE)
        patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch.object(relay, "usual_ip", side_effect=lambda: self.usual)
        patch.start()
        self.addCleanup(patch.stop)
        self.site = FakeSite(b"")
        self.addCleanup(self.site.close)
        self.site.rate = {WIFI_IP: 1 * MB, PHONE_IP: 1 * MB}
        self.relay = Relay(
            scan=lambda: list(self.links), who=lambda port, own: Program(77, EPIC.file), port=0, checks=[(self.site.root + "/check", 200, b"all is well")],
        ).start()
        self.addCleanup(lambda: self.assertEqual(self.relay.mistakes, []))
        self.addCleanup(self.relay.stop)
        self.relay.on = True
        self.until(lambda: [lane.state for lane in self.relay.view().lanes] == ["on", "on"], what="both connections")

    def until(self, check, within=10, what="that"):
        end = time.monotonic() + within
        while not check():
            self.assertLess(time.monotonic(), end, f"gave up waiting for {what}")
            time.sleep(0.02)

    def until_it_rests(self):
        """Waits until all helpers have finished their pieces and left. After that, nothing may come in."""
        self.until(lambda: not self.workers(), what="the helpers to leave")
        return self.site.sent[WIFI_IP]

    def install(self, help_it=True, **options):
        """Starts an installation, and helps with it."""
        made_up = {name: options.pop(name) for name in ("kind", "tags") if name in options}
        self.game = self.made_up(site=self.site, **made_up)
        self.epic = FakeEpic(self.game, self.relay.port, **options)
        self.helper = Helper(self.relay, self.game.home)
        self.addCleanup(lambda: self.assertEqual(self.helper.mistakes, []))
        self.addCleanup(self.helper.stop)
        if help_it:
            self.helper.start()
        self.began = time.monotonic()
        self.epic.start()

    def finish(self, within=20):
        """Waits until the game is installed, checks every file, and returns the seconds it took."""
        self.epic.join(within)
        took = time.monotonic() - self.began
        self.assertFalse(self.epic.is_alive(), "Epic is still busy")
        self.assertEqual(self.game.damaged(), [])
        self.assertEqual(self.epic.mistakes, [])
        return took

    def workers(self):
        return [thread for thread in threading.enumerate() if thread.name.startswith("helps Epic")]

    def twice(self):
        """How much came more than once, as a part of the game."""
        once = sum(map(len, self.game.raw))
        return (sum(self.site.sent.values()) - once) / once


class BothSpeedsCase(HelpCase):
    def test_both_speeds(self):
        self.install()
        self.assertLess(self.finish(), 3.5)                 # 4.3 seconds without help. The game is tiny, and its last pieces are left to Epic
        self.assertGreater(len(self.epic.taken), 20)
        self.assertLess(self.twice(), 0.03)
        self.assertEqual(self.helper.trouble, "")

    def test_without_help(self):
        self.install(help_it=False)
        self.assertGreater(self.finish(), 3.8)
        self.assertEqual(self.site.sent[WIFI_IP], 0)

    def test_the_other_way_round(self):
        """Windows prefers WiFi, so the phone helps."""
        self.usual = WIFI_IP
        self.install()
        self.assertLess(self.finish(), 3.5)
        self.assertGreater(self.site.sent[PHONE_IP], 0.25 * self.SIZE)

    def test_epic_got_the_slow_one(self):
        self.site.rate = {WIFI_IP: 0.4 * MB, PHONE_IP: 2 * MB}
        self.usual = WIFI_IP
        self.install()
        self.assertLess(self.finish(), 5.6)                 # 10 seconds without help

    def test_shows_both(self):
        self.install()
        self.until(lambda: any(app.name == "Epic Games" and set(app.ways) == {"wifi", "phone"} for app in self.relay.view().apps), what="both ways")
        self.until(lambda: all(lane.speed > 0.3 * MB for lane in self.relay.view().lanes), what="both speeds")
        view = self.relay.view()
        self.assertAlmostEqual(view.apps[0].speed, sum(lane.speed for lane in view.lanes), delta=0.2 * MB)
        self.finish()
        self.until(lambda: sum(self.relay.view().saved.values()) >= self.SIZE)

    def test_leaves_nothing_behind(self):
        self.install()
        seen = []
        while self.epic.is_alive():
            seen.append(len(self.game.waiting()))
            time.sleep(0.05)
        self.finish()
        self.assertLess(max(seen), 45)                      # used pieces go away in between, there are 85 in all
        self.assertFalse(os.path.exists(os.path.join(self.game.folder, ".egstore")))
        self.until(lambda: not self.workers(), what="the helpers to leave")
        self.until(lambda: self.relay.open_connections == 0, what="their connections")


class DistanceCase(HelpCase):
    """How far ahead of Epic we fetch. Too close, and it gets there before us. Too far, and there is little left for us at the end."""

    def distance(self, takes, speed=1 * MB):
        helper = Helper(self.relay, "nowhere")
        for _ in range(50):
            helper._took(takes)
        helper._game = mock.Mock(average=PIECE)
        return helper._distance(speed, 0) * PIECE / speed       # in seconds

    def test_depends_on_how_long_a_piece_takes(self):
        self.assertLess(self.distance(0.1), 0.8)
        self.assertGreater(self.distance(0.9), 1.8)
        self.assertLess(self.distance(0.9), 2.4)

    def test_a_slow_connection_is_in_time(self):
        self.FILES = {**self.FILES, "Data/more.pak": 3_000_000}
        self.SIZE = sum(self.FILES.values())
        self.site.rate = {WIFI_IP: 0.2 * MB, PHONE_IP: 1.5 * MB}        # three pieces at a time take 0.8 seconds, that is 15 in real life
        self.install()
        self.finish()
        game = self.helper._game
        self.assertGreater(game.good, 5)
        self.assertLessEqual(game.late, 1)
        self.assertLess(self.twice(), 0.02)

    def test_measures_with_a_single_piece_first(self):
        """With a whole team, every piece takes longer."""
        helper = Helper(self.relay, "nowhere")
        helper._took(0.2)
        self.assertAlmostEqual(helper._takes, 0.2 * epic.TEAM)
        self.site.rate = {WIFI_IP: 0.1 * MB, PHONE_IP: 1 * MB}
        self.install()
        self.until(lambda: self.workers(), what="a helper")
        time.sleep(0.2)
        self.assertEqual(len(self.workers()), 1)
        self.until(lambda: len(self.workers()) == epic.TEAM, what="the others")
        self.finish()

    def test_a_connection_gets_slower(self):
        helper = Helper(self.relay, "nowhere")
        for seconds in (0.2, 0.2, 1):
            helper._took(seconds)
        self.assertEqual(helper._takes, 1)                  # at once, because being late costs data
        for _ in range(40):
            helper._took(0.2)
        self.assertLess(helper._takes, 0.3)                 # and slowly back
        helper._took(500)
        self.assertEqual(helper._takes, epic.LONG)          # or else there would be nothing far enough away

    def test_small_files_in_between(self):
        self.FILES = {"Data/huge.pak": 1_500_000, **{f"small{number}.bin": 40_000 for number in range(60)}, "Data/b.pak": 1_300_000}
        self.SIZE = sum(self.FILES.values())
        self.install()
        self.finish()
        self.assertGreater(len(self.epic.taken), 15)
        self.assertLess(self.twice(), 0.02)


class WhenNotToHelpCase(HelpCase):
    def helps(self):
        return self.site.sent[WIFI_IP] > 0

    def only_when_it_grows(self):
        """TwoLane has more reasons to stop during a break. Without those, this shows whether it notices that a game stands still."""
        for patch in (mock.patch.object(Helper, "_seems_wrong", return_value=False), mock.patch.object(relay, "BUSY", 60)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_download_is_paused(self):
        self.install()
        self.until(self.helps, what="help")
        self.epic.paused.set()
        self.game.say("Paused")
        before = self.until_it_rests()
        time.sleep(0.6)
        self.assertEqual(self.site.sent[WIFI_IP], before)
        self.epic.paused.clear()
        self.game.say("Active")
        self.finish()
        self.assertGreater(self.site.sent[WIFI_IP], before)

    def test_a_refusal_lasts(self):
        """Also after a break. Otherwise every break would cost mobile data once more."""
        self.quick_to_judge()
        self.install(looks=False)
        self.until(lambda: self.helper.trouble, what="an explanation")
        self.epic.paused.set()
        self.game.say("Paused")
        self.until(lambda: not self.helper.trouble, what="the helper to notice the break")
        before = self.site.sent[WIFI_IP]
        self.epic.paused.clear()
        self.game.say("Active")
        self.until(lambda: self.helper.trouble, what="the same explanation")
        self.finish()
        self.assertLess(self.site.sent[WIFI_IP] - before, 0.02 * MB)

    def test_epic_stands_still(self):
        """Whatever the reason is, for example a full disk."""
        self.only_when_it_grows()
        self.install()
        self.until(self.helps, what="help")
        self.epic.paused.set()
        before = self.until_it_rests()
        time.sleep(1)
        self.assertEqual(self.site.sent[WIFI_IP], before)
        self.epic.paused.clear()
        self.finish()
        self.assertGreater(self.site.sent[WIFI_IP], before)

    def test_paused_but_busy_with_something_else(self):
        """The real launcher goes on calling a paused download active, and loads pictures of its shop meanwhile."""
        def pictures():
            while self.epic.paused.is_set():
                shop = http.client.HTTPConnection("127.0.0.1", self.relay.port, timeout=10)
                try:
                    shop.set_tunnel("localhost", int(self.site.root.split(":")[2]))
                    while self.epic.paused.is_set():
                        shop.request("GET", "/picture")
                        shop.getresponse().read()
                except (OSError, http.client.HTTPException):
                    pass
                finally:
                    shop.close()

        self.only_when_it_grows()
        self.install()
        self.site.files["/picture"] = bytes(300_000)
        self.until(self.helps, what="help")
        self.epic.paused.set()
        threading.Thread(target=pictures, daemon=True).start()
        before = self.until_it_rests()
        time.sleep(1)
        self.assertEqual(self.site.sent[WIFI_IP], before)
        self.epic.paused.clear()
        self.finish()
        self.assertGreater(self.site.sent[WIFI_IP], before)

    def test_turned_off(self):
        self.install()
        self.until(self.helps, what="help")
        self.helper.stop()
        time.sleep(0.2)
        before = self.site.sent[WIFI_IP]
        self.finish()
        self.assertEqual(self.site.sent[WIFI_IP], before)
        self.until(lambda: not self.workers(), what="the helpers to leave")

    def test_the_relay_is_turned_off(self):
        self.install()
        self.until(self.helps, what="help")
        self.relay.on = False
        time.sleep(0.3)
        before = self.site.sent[WIFI_IP]
        self.finish()
        self.assertEqual(self.site.sent[WIFI_IP], before)

    def test_the_mobile_data_limit(self):
        self.usual = WIFI_IP
        self.relay.phone_limit = 0.5 * MB
        self.install()
        self.finish()
        self.assertGreater(self.site.sent[PHONE_IP], 0.3 * MB)
        self.assertLess(self.site.sent[PHONE_IP], 0.9 * MB)

    def test_an_update(self):
        """Files are there already then, but old. We can't tell how far Epic is."""
        self.install(kind="Update")
        self.until(lambda: self.helper.trouble, what="an explanation")
        self.assertIn("update", self.helper.trouble)
        self.finish()
        self.assertFalse(self.helps())

    def test_epic_does_not_look_into_the_folder(self):
        """In a new version, perhaps. Then our pieces would only cost mobile data."""
        self.quick_to_judge()
        self.install(looks=False)
        self.until(lambda: self.helper.trouble, what="an explanation")
        self.finish()
        self.assertLess(self.twice(), 0.35)

    def test_and_does_not_tell_either(self):
        self.quick_to_judge()
        self.FILES = {**self.FILES, "Data/more.pak": 3_000_000}
        self.SIZE = sum(self.FILES.values())
        self.install(looks=False, tells=False)
        self.until(lambda: self.helper.trouble, what="an explanation")
        self.finish()
        self.assertLess(self.twice(), 0.35)

    def test_slow_disk(self):
        """What Epic has fetched may take a while to arrive in the game. As long as it uses our pieces, that is no trouble."""
        with mock.patch.object(epic, "DOUBT", 0), mock.patch.object(epic, "REACTION", 0.1):
            self.install()
            self.finish()
        self.assertEqual(self.helper.trouble, "")
        self.assertGreater(len(self.epic.taken), 15)

    def quick_to_judge(self):
        patch = mock.patch.object(epic, "REACTION", 0.1)
        patch.start()
        self.addCleanup(patch.stop)

    def test_another_server_takes_over(self):
        """Epic switches when the first one has trouble, and writes that down."""
        self.install()
        self.until(self.helps, what="help")
        self.helper._meter.window = 0.5
        self.game.note("chunk CDN host localhost answered in HTTP/1.1 category=Download.CdnProtocol")
        self.epic.host = "localhost"
        time.sleep(0.5)
        before = self.site.sent[WIFI_IP]
        self.finish()
        self.assertGreater(self.site.sent[WIFI_IP], before + 0.3 * MB)
        self.assertEqual(self.helper.trouble, "")

    def test_epic_hides_how_far_it_is(self):
        self.install(shows=False)
        self.until(lambda: self.helper.trouble, what="an explanation")
        self.finish()
        self.assertFalse(self.helps())

    def test_pieces_that_are_not_for_everybody(self):
        self.site.refuses = "TwoLane"
        self.install()
        self.until(lambda: self.helper.trouble, what="an explanation")
        self.finish()
        self.assertEqual(self.epic.taken, [])

    def test_no_room_on_the_disk(self):
        with mock.patch.object(epic.Game, "room", return_value=0.5e6):
            self.install()
            self.until(lambda: self.helper.trouble, what="an explanation")
            self.assertIn("disk", self.helper.trouble)
            time.sleep(0.3)
            self.assertFalse(self.helps())
        self.finish()
        self.assertTrue(self.helps())                       # the user has made room
        self.assertEqual(self.helper.trouble, "")


class TroubleCase(HelpCase):
    def test_a_connection_comes_and_goes(self):
        def unplug():
            self.until(lambda: self.site.sent[WIFI_IP] > 0.3 * MB)
            self.links, self.site.unplugged = [PHONE], {WIFI_IP}
            time.sleep(0.8)
            self.links, self.site.unplugged = [WIFI, PHONE], set()

        self.FILES = {**self.FILES, "Data/more.pak": 3_000_000}
        self.install()
        threading.Thread(target=unplug, daemon=True).start()
        self.finish()
        self.assertGreater(self.site.sent[WIFI_IP], 0.6 * MB)

    def test_epic_loses_its_connection(self):
        """It goes on over the other one, and there is nothing left to help with."""
        def unplug():
            self.until(lambda: self.site.sent[WIFI_IP] > 0.3 * MB)
            self.usual, self.links, self.site.unplugged = WIFI_IP, [WIFI], {PHONE_IP}

        self.install()
        threading.Thread(target=unplug, daemon=True).start()
        self.finish()

    def test_damaged_pieces(self):
        """Something on the way changes every third piece. Epic must never see one of those."""
        self.install()
        damaged = [number for number in range(len(self.game.raw)) if number % 3 == 0]
        self.site.other_files = {(WIFI_IP, self.game.paths[number]): self.game.raw[number][:-30] + bytes(30) for number in damaged}
        self.finish()
        self.assertGreater(len(self.epic.taken), 5)
        self.assertFalse(set(self.epic.taken) & set(damaged))

    def test_everything_arrives_damaged(self):
        self.install()
        self.site.other_files = {(WIFI_IP, path): raw[:-30] + bytes(30) for path, raw in zip(self.game.paths, self.game.raw)}
        with mock.patch.object(epic, "ENOUGH", 4):
            self.until(lambda: self.helper.trouble, what="an explanation")
        self.finish()
        self.assertEqual(self.epic.taken, [])

    def test_pieces_that_are_missing_there(self):
        """A few are not a reason to give up. Epic has to see to them, and we don't ask again."""
        self.install()
        missing = {self.game.paths[piece]: piece for piece, _, _ in self.game.parts["Data/b.pak"][14:24]}
        self.site.refused = {(WIFI_IP, path) for path in missing}
        self.finish()
        self.assertEqual(self.helper.trouble, "")
        self.assertLessEqual(set(missing.values()), set(self.epic.fetched))
        asked = [path for ip, path, _, _ in self.site.requests if ip == WIFI_IP and path in missing]
        self.assertGreater(len(asked), 0)
        self.assertEqual(len(asked), len(set(asked)))

    def test_epics_notes_are_unreadable_for_a_moment(self):
        """Perhaps it is just writing them. That is no reason to start all over."""
        self.install()
        self.until(lambda: self.helper._joined, what="help")
        game, real, asked = self.helper._game, epic.current_job, []

        def once(home):
            asked.append(home)
            return None if len(asked) == 1 else real(home)

        with mock.patch.object(epic, "current_job", once):
            self.until(lambda: len(asked) > 3)
        self.assertIs(self.helper._game, game)
        self.assertTrue(self.helper._joined)
        self.finish()

    def test_news_about_what_epic_took(self):
        """Other news can push it out of sight. And after a break, Epic starts counting again."""
        helper = Helper(self.relay, "nowhere")
        helper._taken = 5
        for told, used in ((7, 2), (None, 2), (9, 4), (1, 5), (3, 7)):
            with mock.patch.object(epic, "taken", return_value=told):
                self.assertFalse(helper._seems_wrong(mock.Mock(helped=0), 0))
            self.assertEqual(helper._used, used)
        with mock.patch.object(epic, "taken", return_value=3):
            self.assertTrue(helper._seems_wrong(mock.Mock(helped=10 * MB), 0))

    def test_a_busy_site(self):
        self.site.max_connections = 2
        self.install()
        self.finish()
        self.assertGreater(len(self.epic.taken), 5)

    def test_two_games_in_a_row(self):
        self.install()
        self.finish()
        first = len(self.epic.taken)
        self.assertGreater(first, 20)
        again = FakeGame(self.game.home, os.path.join(self.scratch, "Another"), {"new.pak": 2_600_000}, self.site, app="Another")
        again.begin()
        second = FakeEpic(again, self.relay.port)
        second.start()
        second.join(20)
        self.assertEqual(again.damaged(), [])
        self.assertGreater(len(second.taken), 8)
        self.assertIn("Another", self.helper.story())
        self.until(lambda: not self.helper._job, what="the end")
        self.assertIn("joined in", self.helper.story())     # the numbers stay, for when somebody asks later
        self.assertNotIn("itself brought 0 MB", self.helper.story())

    def test_the_next_game_starts_from_zero(self):
        """What an earlier one brought from the same server doesn't count for it, even if Epic tells late where it comes from."""
        self.install(help_it=False)
        self.finish()
        shutil.rmtree(os.path.join(self.game.home, "logs"))
        again = FakeGame(self.game.home, os.path.join(self.scratch, "Another"), {"new.pak": 5_000_000}, self.site, app="Another")
        again.begin(told=False)
        second = FakeEpic(again, self.relay.port)
        self.helper.start()
        second.start()
        time.sleep(0.5)
        again.tell_source()
        second.join(20)
        self.assertEqual(self.helper.trouble, "")
        self.assertEqual(again.damaged(), [])
        self.assertGreater(len(second.taken), 8)

    def test_turned_off_and_on(self):
        """It goes on where it was, and still knows its own pieces."""
        self.install()
        self.until(lambda: len(self.game.waiting()) > 5, what="pieces")
        self.helper.stop()
        self.until(lambda: not self.workers(), what="the helpers to leave")
        self.helper = Helper(self.relay, self.game.home, before=self.helper)
        self.addCleanup(self.helper.stop)
        waiting = self.game.waiting()
        self.helper.start()
        self.until(lambda: self.helper._joined, what="help")
        self.assertGreater(len(waiting & set(self.helper._game.brought)), 3)
        self.finish()

    def test_rests_while_there_is_nothing_to_do(self):
        self.game = self.made_up(site=self.site)
        self.game.say(None)
        with mock.patch.object(epic, "_log", side_effect=epic._log) as log:
            helper = Helper(self.relay, self.game.home).start()
            self.addCleanup(helper.stop)
            time.sleep(0.5)
            self.assertEqual(log.call_count, 0)             # it can be long
            self.game.say("Active")                         # but nothing comes in
            time.sleep(1)
            self.assertLess(log.call_count, 8)

    def test_helps_from_the_middle_on(self):
        """The user ticks the box while a download is running."""
        self.install(help_it=False)
        self.until(lambda: self.site.sent[PHONE_IP] > 1.2 * MB)
        self.helper.start()
        self.assertLess(self.finish(), 3.7)
        self.assertGreater(len(self.epic.taken), 10)


if __name__ == "__main__":
    unittest.main()
