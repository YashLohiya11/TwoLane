"""Shared set-up for the engine tests: a fake site, and two fake internet connections to reach it."""
import random
import shutil
import tempfile
import time
import unittest

from tests.fakesite import PHONE_IP, WIFI_IP, FakeSite
from twolane.engine import Download
from twolane.links import Link

WIFI = Link("wifi-adapter", "WiFi", "wifi", WIFI_IP)
PHONE = Link("phone-adapter", "Phone (USB)", "phone", PHONE_IP)
MB = 1_000_000


class EngineCase(unittest.TestCase):
    SIZE = 4 * MB

    def setUp(self):
        self.data = random.Random(7).randbytes(self.SIZE)
        self.site = FakeSite(self.data)
        self.addCleanup(self.site.close)
        self.folder = tempfile.mkdtemp(prefix="twolane-test-")
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.links = [WIFI, PHONE]           # what is plugged in right now
        self.speed(1 * MB, 1 * MB)

    def speed(self, wifi, phone):
        self.site.rate = {WIFI_IP: wifi, PHONE_IP: phone}

    def start(self, url=None, **options):
        job = Download(url or self.site.url, self.folder, scan=lambda: list(self.links), **options)
        self.addCleanup(self.stop, job)
        self.began = time.monotonic()
        return job.start()

    def stop(self, job):
        job.pause()
        job.wait(15)

    def finish(self, job, within=20):
        """Waits for the end, checks every byte, and returns the seconds it took."""
        job.wait(within)
        took = time.monotonic() - self.began
        self.assertEqual(job.state, "done", job.message)
        with open(job.path, "rb") as file:
            self.assertTrue(file.read() == self.data, "the file is damaged")
        return took

    def fail_with(self, job, words, within=15):
        job.wait(within)
        self.assertEqual(job.state, "failed", job.message)
        self.assertIn(words, job.message)

    def until(self, check, within=10, what="that"):
        end = time.monotonic() + within
        while not check():
            self.assertLess(time.monotonic(), end, f"gave up waiting for {what}")
            time.sleep(0.02)

    def until_share(self, job, share):
        self.until(lambda: job.view().done >= share * self.SIZE, what=f"{share:.0%} of the file")

    def lane(self, job, kind):
        def find():
            return [lane for lane in job.view().lanes if lane.kind == kind]
        self.until(find, what=f"the {kind} connection")
        return find()[0]
