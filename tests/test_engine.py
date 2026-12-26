"""Tests for whole downloads, over two fake connections from a site that can misbehave."""
import json
import os
import random
import ssl
import time
from unittest import mock

from tests.engine_case import MB, PHONE, WIFI, EngineCase
from tests.fakesite import PHONE_IP, WIFI_IP
from twolane import engine, web
from twolane.engine import Download, unfinished
from twolane.links import Link


class SpeedCase(EngineCase):
    def test_both_speeds_add_up(self):
        job = self.start()
        self.assertLess(self.finish(job), 2.8)               # one connection alone needs 4 s
        self.assertGreater(job.view().average, 1.4 * MB)
        self.assertLess(job.view().average, 2.4 * MB)
        for kind in ("wifi", "phone"):
            self.assertGreater(job.view().saved[kind], 0.35 * self.SIZE)

    def test_a_slow_connection_never_holds_it_up(self):
        self.speed(2 * MB, 30_000)
        self.assertLess(self.finish(self.start()), 3.0)      # WiFi alone needs 2 s

    def test_a_silent_connection_is_replaced(self):
        self.site.silent_after = {PHONE_IP: 400_000}
        self.assertLess(self.finish(self.start()), 9)

    def test_says_which_connection_went_quiet(self):
        self.speed(500_000, 1 * MB)
        self.site.silent_after = {PHONE_IP: 200_000}
        with mock.patch.object(engine, "QUIET", 1):
            job = self.start()
            self.until(lambda: self.lane(job, "phone").note, what="a note about the phone")
            self.assertEqual(self.lane(job, "wifi").note, "")
        self.assertEqual(job.view().state, "downloading")

    def test_works_with_one_connection(self):
        self.links = [PHONE]
        self.finish(self.start())

    def test_shows_speeds_while_running(self):
        job = self.start()
        self.until_share(job, 0.6)
        view = job.view()
        self.assertEqual(view.state, "downloading")
        self.assertAlmostEqual(view.speed, sum(lane.speed for lane in view.lanes))
        self.assertGreater(view.speed, 1.2 * MB)
        self.assertLess(view.speed, 3 * MB)
        self.assertLess(view.seconds_left, 5)


class PhoneRestCase(EngineCase):
    SIZE = 12 * MB

    def test_phone_rests_when_it_adds_almost_nothing(self):
        self.speed(3 * MB, 60_000)
        with mock.patch.object(engine.PhoneRest, "SETTLE", 1.0):
            job = self.start()
            self.until(lambda: self.lane(job, "phone").state == "resting", what="the phone to rest")
            self.until(lambda: self.lane(job, "phone").speed == 0, what="the phone to go quiet")
            sent = self.site.sent[PHONE_IP]
            self.finish(job)
        self.assertLess(self.site.sent[PHONE_IP] - sent, 70_000)


class ConnectionsCase(EngineCase):
    def test_phone_unplugged_halfway(self):
        job = self.start()
        self.until_share(job, 0.3)
        self.links = [WIFI]
        self.site.unplugged = {PHONE_IP}
        self.assertLess(self.finish(job), 6)
        self.assertEqual(self.lane(job, "phone").state, "offline")

    def test_phone_plugged_in_halfway(self):
        self.links = [WIFI]
        job = self.start()
        self.until_share(job, 0.2)
        self.links = [WIFI, PHONE]
        self.assertLess(self.finish(job), 3.9)
        self.assertGreater(job.view().saved["phone"], 0.15 * self.SIZE)

    def test_phone_comes_back_with_a_new_address(self):
        job = self.start()
        self.until_share(job, 0.2)
        self.site.unplugged = {PHONE_IP}
        self.links = [WIFI, Link(PHONE.id, PHONE.label, "phone", "127.0.0.3")]
        self.finish(job)
        self.assertGreater(self.site.sent["127.0.0.3"], 0)
        self.assertEqual(len(job.view().lanes), 2)

    def test_everything_drops_and_comes_back(self):
        job = self.start()
        self.until_share(job, 0.3)
        self.links, self.site.unplugged = [], {WIFI_IP, PHONE_IP}
        self.until(lambda: job.view().state == "waiting", what="it to notice")
        self.assertIn("connection", job.view().message)
        self.links, self.site.unplugged = [WIFI, PHONE], set()
        self.finish(job)

    def test_site_goes_away_for_a_moment(self):
        job = self.start()
        self.until_share(job, 0.3)
        self.site.unplugged = {WIFI_IP, PHONE_IP}
        time.sleep(1.5)
        self.site.unplugged = set()
        self.finish(job)

    def test_waits_for_a_connection_at_the_start(self):
        self.links = []
        job = self.start()
        self.until(lambda: job.view().state == "waiting", what="it to notice")
        self.links = [WIFI]
        self.finish(job)


class PhoneLimitCase(EngineCase):
    def test_phone_stops_at_the_limit(self):
        job = self.start(phone_limit=1 * MB)
        self.finish(job)
        self.assertLessEqual(self.site.sent[PHONE_IP], 1.02 * MB)
        self.assertGreater(self.site.sent[PHONE_IP], 0.7 * MB)
        self.assertEqual(self.lane(job, "phone").state, "limit")
        self.assertLessEqual(job.view().phone_data, 1 * MB)

    def test_phone_alone_waits_until_the_limit_is_raised(self):
        self.links = [PHONE]
        job = self.start(phone_limit=1 * MB)
        self.until(lambda: job.view().state == "waiting", what="it to stop at the limit")
        self.assertIn("limit", job.view().message)
        self.assertLessEqual(self.site.sent[PHONE_IP], 1.02 * MB)
        job.phone_limit = None
        self.finish(job)

    def test_lowering_the_limit_stops_the_phone_at_once(self):
        job = self.start()
        self.until(lambda: self.site.sent[PHONE_IP] > 1 * MB)
        job.phone_limit = int(0.5 * MB)
        self.until(lambda: self.lane(job, "phone").state == "limit", within=1.5, what="the phone to stop")
        self.assertLess(self.site.sent[PHONE_IP], 1.4 * MB)
        self.finish(job)

    def test_the_limit_counts_data_from_before_a_pause(self):
        self.links = [PHONE]
        job = self.start(phone_limit=2 * MB)
        self.until_share(job, 0.25)
        job.pause()
        job.wait(10)
        job = self.start(phone_limit=2 * MB)
        self.until(lambda: job.view().state == "waiting", what="it to stop at the limit")
        self.assertLessEqual(self.site.sent[PHONE_IP], 2.3 * MB)       # a pause wastes what was on its way


class ResumeCase(EngineCase):
    def paused(self, share=0.5, **options):
        job = self.start(**options)
        self.until_share(job, share)
        job.pause()
        job.wait(10)
        self.assertEqual(job.state, "paused", job.message)
        return job

    def test_carries_on_where_it_stopped(self):
        done = self.paused().view().done
        before = sum(self.site.sent.values())
        self.finish(self.start())
        self.assertLess(sum(self.site.sent.values()) - before, 1.15 * (self.SIZE - done) + 200_000)
        self.assertEqual(os.listdir(self.folder), ["file.bin"])

    def test_carries_on_from_a_fresh_link(self):
        done = self.paused().view().done
        self.site.path = "/another/name.bin"
        job = self.start(self.site.url + "?ticket=new")
        self.until(lambda: job.view().state == "downloading")
        self.assertGreaterEqual(job.view().done, done)
        self.finish(job)
        self.assertEqual(os.listdir(self.folder), ["file.bin"])

    def test_remembers_what_each_connection_brought(self):
        self.paused()
        job = self.start()
        self.finish(job)
        self.assertEqual(sum(job.view().saved.values()), self.SIZE)

    def test_never_mixes_two_versions(self):
        self.paused()
        self.data = self.site.data = bytes(reversed(self.data))
        self.site.version, self.site.modified = '"v2"', "Sat, 26 Dec 2026 10:00:00 GMT"
        self.finish(self.start())

    def test_survives_a_damaged_notebook(self):
        self.paused()
        notes = os.path.join(self.folder, "file.bin.part.json")
        for text in ("", "{}", "[1, 2]", json.dumps({"made_by": "TwoLane", "needed": [[5, 1]]})):
            with open(notes, "w") as file:
                file.write(text)
            self.assertEqual(unfinished(self.folder), [])
        self.finish(self.start())

    def test_starts_over_when_the_unfinished_file_lost_data(self):
        self.paused()
        os.truncate(os.path.join(self.folder, "file.bin.part"), 1000)
        self.finish(self.start())
        self.assertEqual(os.listdir(self.folder), ["file.bin"])

    def test_lists_unfinished_downloads(self):
        self.paused()
        [item] = unfinished(self.folder)
        self.assertEqual((item.name, item.url, item.size), ("file.bin", self.site.url, self.SIZE))
        self.assertGreaterEqual(item.done, 0.5 * self.SIZE)
        self.assertEqual(unfinished(os.path.join(self.folder, "nowhere")), [])

    def test_cancel_leaves_nothing_behind(self):
        job = self.start()
        self.until_share(job, 0.2)
        job.cancel()
        job.wait(10)
        self.assertEqual((job.state, os.listdir(self.folder)), ("cancelled", []))

    def test_cancel_after_a_pause(self):
        self.paused().cancel()
        self.assertEqual(os.listdir(self.folder), [])


class SitesCase(EngineCase):
    def test_site_that_cannot_split(self):
        self.site.splits = False
        self.speed(500_000, 3 * MB)
        job = self.start()
        self.assertLess(self.finish(job), 6)                 # WiFi alone needs 8 s
        self.assertIn("faster connection", job.view().message + self.seen)
        self.assertEqual(self.lane(job, "wifi").note, "Not used for this file")
        self.assertEqual({k: n for k, n in job.view().saved.items() if n}, {"phone": self.SIZE})

    def finish(self, job, within=20):
        self.seen = ""
        while job.state not in ("done", "failed") and within > 0:
            self.seen += job.view().message
            time.sleep(0.05)
            within -= 0.05
        return super().finish(job, 1)

    def test_site_that_hides_the_size(self):
        self.site.splits = self.site.sends_size = False
        job = self.start()
        self.finish(job)
        self.assertIn("can't check", job.message)

    def test_site_that_cannot_split_and_drops_once(self):
        self.site.splits = False
        self.links = [WIFI]
        job = self.start()
        self.until(lambda: self.site.sent[WIFI_IP] > 1 * MB)
        self.site.unplugged = {WIFI_IP}
        time.sleep(0.5)
        self.site.unplugged = set()
        self.finish(job)

    def test_unsplittable_file_bigger_than_the_phone_limit(self):
        self.site.splits = False
        self.finish(self.start(phone_limit=1 * MB))
        self.assertLess(self.site.sent[PHONE_IP], 1 * MB)
        self.links = [PHONE]
        self.fail_with(self.start(phone_limit=1 * MB), "phone data limit")

    def test_limit_set_while_an_unsplittable_file_comes_in(self):
        self.site.splits = False
        self.links = [PHONE]
        job = self.start()
        self.until(lambda: self.site.sent[PHONE_IP] > 1 * MB)
        job.phone_limit = 2 * MB
        self.fail_with(job, "phone data limit")
        self.assertLess(self.site.sent[PHONE_IP], 2 * MB)
        self.assertEqual(os.listdir(self.folder), [])

    def test_site_that_is_too_busy(self):
        self.site.max_connections = 0
        self.fail_with(self.start(), "busy")

    def test_link_to_a_web_page(self):
        self.fail_with(self.start(self.site.root + "/page"), "opens a web page")
        self.assertEqual(os.listdir(self.folder), [])

    def test_missing_file(self):
        self.fail_with(self.start(self.site.root + "/missing"), "doesn't exist")

    def test_site_that_is_not_there(self):
        self.site.close()
        self.fail_with(self.start(), "Couldn't reach")

    def test_empty_file(self):
        self.data = self.site.data = b""
        self.finish(self.start())


class TrickySitesCase(EngineCase):
    def test_wifi_with_a_login_page(self):
        self.site.login_page = {WIFI_IP}
        job = self.start()
        self.until(lambda: self.lane(job, "wifi").state == "trouble")
        self.assertIn("log in", self.lane(job, "wifi").note.lower())
        self.finish(job)

    def test_wifi_that_fakes_the_secure_connection(self):
        real, faked = web.probe, {WIFI_IP}
        def probe(ip, *rest):
            if ip in faked:
                raise ssl.SSLCertVerificationError("self-signed certificate")
            return real(ip, *rest)
        with mock.patch.object(web, "probe", probe):
            job = self.start()
            self.until(lambda: self.lane(job, "wifi").state == "trouble")
            self.assertIn("log in", self.lane(job, "wifi").note.lower())
            self.finish(job)
            faked.add(PHONE_IP)
            self.fail_with(self.start(), "secure connection")

    def test_wifi_logs_out_halfway(self):
        real, logged_out = web.Session._connect, set()
        def connect(session, *rest):
            if session.ip in logged_out:
                raise ssl.SSLCertVerificationError("the login page of the WiFi")
            real(session, *rest)
        self.speed(400_000, 400_000)
        with mock.patch.object(web.Session, "_connect", connect), mock.patch.object(engine, "LOOK_AGAIN", 0.3):
            job = self.start()
            self.until_share(job, 0.2)
            logged_out.add(WIFI_IP)
            self.site.unplugged = {WIFI_IP}                  # the network cuts what was open
            self.until(lambda: self.lane(job, "wifi").state == "trouble", what="it to notice")
            self.assertIn("log in", self.lane(job, "wifi").note.lower())
            notes = {self.lane(job, "wifi").note for _ in range(60) if not time.sleep(0.02)}
            self.assertEqual(len(notes), 1, f"the note keeps changing: {notes}")
            logged_out.clear()
            self.site.unplugged = set()
            self.until(lambda: self.lane(job, "wifi").state == "on", what="the WiFi to join again")
            self.speed(3 * MB, 3 * MB)
            self.finish(job)

    def test_wifi_joins_after_logging_in(self):
        self.site.login_page = {WIFI_IP}
        with mock.patch.object(engine, "LOOK_AGAIN", 0.3):
            job = self.start()
            self.until(lambda: self.lane(job, "wifi").state == "trouble")
            self.site.login_page = set()
            self.finish(job)
        self.assertGreater(job.view().saved["wifi"], 0.1 * self.SIZE)

    def test_site_that_allows_few_connections(self):
        self.site.max_connections = 2
        self.assertLess(self.finish(self.start()), 6)

    def test_private_link_for_every_connection(self):
        self.site.signed = True
        job = self.start()
        self.assertLess(self.finish(job), 3.2)
        self.assertGreater(job.view().saved["phone"], 0.3 * self.SIZE)

    def test_links_that_expire_halfway(self):
        self.site.signed = True
        job = self.start()
        for share in (0.2, 0.5):
            self.until_share(job, share)
            self.site.ticket += 1
        self.finish(job)

    def test_different_file_on_one_connection_is_never_mixed_in(self):
        self.site.other_data = {PHONE_IP: bytes(reversed(self.data))}
        self.site.version_for = {PHONE_IP: '"other"'}
        self.links = [WIFI]
        job = self.start()
        self.until(lambda: job.view().state == "downloading")
        self.links = [WIFI, PHONE]
        self.finish(job)
        self.assertNotIn("phone", {k for k, n in job.view().saved.items() if n})

    def test_file_replaced_on_the_site_halfway(self):
        job = self.start()
        self.until_share(job, 0.3)
        self.site.version, self.site.modified = '"v2"', "Sat, 26 Dec 2026 10:00:00 GMT"
        self.site.data = bytes(reversed(self.data))
        self.fail_with(job, "now gives a different file")

    def test_link_that_stops_working_keeps_what_there_is(self):
        self.site.signed = True
        job = self.start()
        self.until_share(job, 0.3)
        self.site.signed, path = False, self.site.path
        self.site.path = "/elsewhere.bin"
        self.fail_with(job, "kept")
        self.site.path = path
        self.finish(self.start())


class ChaosCase(EngineCase):
    """Everything goes wrong at random for a while. The file must still come out perfect."""
    SIZE = 6 * MB

    def chaos(self, seed):
        rng = random.Random(seed)
        self.site.signed = seed % 2 == 0
        self.site.silent_after = {}
        with mock.patch.multiple(engine, LOOK_AGAIN=0.3, LOOK_AGAIN_REFUSED=0.6), mock.patch.object(web, "TIMEOUT", 1.5):
            job, events = self.start(), []
            end = time.monotonic() + 9
            while time.monotonic() < end and job.state not in ("done", "failed"):
                ip, link = rng.choice([(WIFI_IP, WIFI), (PHONE_IP, PHONE)])
                event = rng.choice(["speed", "speed", "unplug", "plug", "silent", "talk", "expire", "strict", "relaxed", "login", "pause"])
                events.append(event)
                if event == "speed":
                    self.site.rate[ip] = rng.choice([50_000, 300_000, 900_000])
                elif event == "unplug":
                    self.links = [other for other in self.links if other is not link]
                    self.site.unplugged = self.site.unplugged | {ip}
                elif event == "plug":
                    self.links = [other for other in (WIFI, PHONE) if other is link or other in self.links]
                    self.site.unplugged = self.site.unplugged - {ip}
                elif event == "silent":
                    self.site.silent_after = {ip: self.site.sent[ip] + rng.randrange(200_000)}
                elif event == "talk":
                    self.site.silent_after = {}
                elif event == "expire":
                    self.site.ticket += 1
                elif event == "strict":
                    self.site.max_connections = rng.randrange(1, 4)
                elif event == "relaxed":
                    self.site.max_connections = None
                elif event == "login":
                    self.site.login_page = self.site.login_page ^ {ip}
                elif event == "pause":
                    job.pause()
                    job.wait(10)
                    if job.state != "done":
                        job = self.start()
                time.sleep(rng.random() * 0.3)
            self.links, self.site.unplugged, self.site.login_page = [WIFI, PHONE], set(), set()
            self.site.silent_after, self.site.max_connections = {}, None
            self.speed(3 * MB, 3 * MB)
            if job.state == "failed":
                job = self.start()
            self.finish(job, within=30)
        self.assertEqual(os.listdir(self.folder), ["file.bin"], events)
        self.assertLessEqual(sum(job.view().saved.values()), self.SIZE)

    def test_chaos_1(self):
        self.chaos(1)

    def test_chaos_2(self):
        self.chaos(2)

    def test_chaos_3(self):
        self.chaos(3)

    def test_chaos_4(self):
        self.chaos(4)

    def test_chaos_5(self):
        self.chaos(5)

    def test_chaos_6(self):
        self.chaos(6)


class FilesCase(EngineCase):
    SIZE = 1 * MB

    def test_never_overwrites_a_file(self):
        mine = os.path.join(self.folder, "file.bin")
        with open(mine, "w") as file:
            file.write("precious")
        job = self.start()
        self.finish(job)
        self.assertEqual(os.path.basename(job.path), "file (1).bin")
        with open(mine) as file:
            self.assertEqual(file.read(), "precious")

    def test_leaves_other_peoples_part_files_alone(self):
        theirs = os.path.join(self.folder, "file.bin.part")
        with open(theirs, "w") as file:
            file.write("not ours")
        self.finish(self.start())
        with open(theirs) as file:
            self.assertEqual(file.read(), "not ours")

    def test_not_enough_room(self):
        with mock.patch.object(engine.shutil, "disk_usage", return_value=mock.Mock(free=1000)):
            self.fail_with(self.start(), "free space")
            self.site.splits = False
            self.fail_with(self.start(), "free space")
        self.assertEqual(os.listdir(self.folder), [])

    def test_missing_folder(self):
        self.folder = os.path.join(self.folder, "gone")
        self.fail_with(self.start(), "folder", within=1)

    def test_starts_without_filling_the_disk_first(self):
        self.speed(200_000, 200_000)
        job = self.start()
        self.until_share(job, 0.1)
        self.assertLess(os.path.getsize(os.path.join(self.folder, "file.bin.part")), self.SIZE)
        self.speed(3 * MB, 3 * MB)
        self.finish(job)

    def test_disk_fails_halfway(self):
        def broken(job, offset, data):
            raise engine.Problem("Couldn't write to the disk.")
        with mock.patch.object(Download, "_write", broken):
            self.fail_with(self.start(), "Couldn't write")

    def test_windows_knows_it_came_from_the_internet(self):
        job = self.start()
        self.finish(job)
        with open(job.path + ":Zone.Identifier") as mark:
            self.assertIn("ZoneId=3", mark.read())

    def test_refuses_a_bad_link_at_once(self):
        with self.assertRaises(engine.Problem):
            Download("not a link", self.folder)
