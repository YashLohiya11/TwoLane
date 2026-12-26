"""Tests for the building blocks: connections, pieces, speeds and talking to websites."""
import random
import threading
import time
import unittest
from email.message import Message

from tests.fakesite import PHONE_IP, WIFI_IP, FakeSite
from twolane import links, web
from twolane.links import Adapter
from twolane.pace import Meter, PhoneRest
from twolane.pieces import BLOCK, PieceMap


def adapter(description, type=6, up=True, ips=("10.0.0.5",), has_gateway=True, id=None):
    return Adapter(id or description, description, type, up, ips, has_gateway)


class LinksTest(unittest.TestCase):
    def kinds(self, *adapters):
        return [(l.label, l.kind) for l in links.links_from(adapters)]

    def test_tells_connections_apart(self):
        self.assertEqual(
            self.kinds(
                adapter("Realtek PCIe GbE Family Controller"),
                adapter("Remote NDIS based Internet Sharing Device #2"),
                adapter("MediaTek Wi-Fi 6 MT7921 Wireless LAN Card", type=71),
            ),
            [("WiFi", "wifi"), ("Phone (USB)", "phone"), ("Cable", "cable")],
        )

    def test_knows_other_phones(self):
        for name in ("UsbNcm Host Device", "Apple Mobile Device Ethernet", "SAMSUNG Mobile USB Remote NDIS Network Device"):
            self.assertEqual(self.kinds(adapter(name)), [("Phone (USB)", "phone")], name)
        self.assertEqual(self.kinds(adapter("Bluetooth Device (Personal Area Network)")), [("Phone (Bluetooth)", "phone")])
        self.assertEqual(self.kinds(adapter("Generic Mobile Broadband Adapter", type=243)), [("SIM card", "phone")])

    def test_two_phones_get_different_names(self):
        self.assertEqual(
            [label for label, _ in self.kinds(adapter("Remote NDIS A"), adapter("Remote NDIS B"))],
            ["Phone (USB)", "Phone (USB) 2"],
        )

    def test_skips_what_cannot_download(self):
        self.assertEqual(
            self.kinds(
                adapter("Intel WiFi", type=71, up=False),
                adapter("Intel WiFi 2", type=71, has_gateway=False),
                adapter("Intel WiFi 3", type=71, ips=("169.254.10.1",)),
                adapter("Hyper-V Virtual Ethernet Adapter"),
                adapter("VirtualBox Host-Only Ethernet Adapter"),
                adapter("WireGuard Tunnel", type=53),
                adapter("Software Loopback Interface 1", type=24),
            ),
            [],
        )

    def test_notices_a_vpn(self):
        self.assertTrue(links.vpn_in([adapter("TAP-Windows Adapter V9")]))
        self.assertTrue(links.vpn_in([adapter("WireGuard Tunnel", type=53, has_gateway=False)]))
        self.assertFalse(links.vpn_in([adapter("TAP-Windows Adapter V9", up=False)]))
        self.assertFalse(links.vpn_in([adapter("Microsoft Teredo Tunneling Adapter", type=131), adapter("Intel WiFi", type=71)]))

    def test_reads_this_computer(self):
        adapters = links.read_adapters()
        self.assertTrue(adapters)
        self.assertTrue(all(a.description and a.id for a in adapters))
        for link in links.scan():
            self.assertRegex(link.ip, r"^\d+\.\d+\.\d+\.\d+$")


class PieceMapTest(unittest.TestCase):
    def setUp(self):
        self.now = 100.0

    def map(self, size, needed=None):
        return PieceMap(size, needed, clock=lambda: self.now)

    def fill(self, pieces, piece, n):
        n = pieces.claim(piece, n)
        pieces.wrote(piece, n)
        return n

    def test_hands_out_the_file_front_first(self):
        pieces = self.map(10 * BLOCK)
        a, b = pieces.take("wifi", 3 * BLOCK, 1), pieces.take("phone", 4 * BLOCK, 1)
        self.assertEqual([(a.pos, a.end), (b.pos, b.end)], [(0, 3 * BLOCK), (3 * BLOCK, 7 * BLOCK)])

    def test_leaves_no_crumbs(self):
        piece = self.map(3 * BLOCK + 10).take("wifi", 3 * BLOCK, 1)
        self.assertEqual(piece.end, 3 * BLOCK + 10)

    def test_never_goes_over_a_limit(self):
        piece = self.map(3 * BLOCK + 10).take("phone", 3 * BLOCK, 1, limit=1000)
        self.assertEqual(piece.left, 1000)

    def test_released_piece_keeps_what_was_written(self):
        pieces = self.map(1000)
        piece = pieces.take("wifi", 1000, 1)
        self.fill(pieces, piece, 300)
        pieces.release(piece)
        self.assertEqual(pieces.needed(), [[300, 1000]])
        self.assertEqual(pieces.done(), 300)

    def test_bytes_not_yet_on_disk_are_still_needed(self):
        pieces = self.map(1000)
        piece = pieces.take("wifi", 1000, 1)
        self.assertEqual(pieces.claim(piece, 400), 400)
        self.assertEqual(pieces.needed(), [[0, 1000]])
        pieces.wrote(piece, 400)
        self.assertEqual(pieces.needed(), [[400, 1000]])

    def test_finished_only_when_everything_is_written(self):
        pieces = self.map(1000)
        piece = pieces.take("wifi", 1000, 1)
        pieces.claim(piece, 1000)
        self.assertFalse(pieces.finished())
        pieces.wrote(piece, 1000)
        self.assertTrue(pieces.finished())
        self.assertTrue(self.map(0).finished())

    def test_carries_on_from_saved_gaps(self):
        pieces = self.map(5000, [[1000, 2000], [4000, 5000]])
        self.assertEqual(pieces.done(), 3000)
        self.assertEqual(pieces.take("wifi", 9000, 1).end, 2000)
        self.assertEqual(pieces.take("wifi", 9000, 1).pos, 4000)
        self.assertIsNone(pieces.take("wifi", 9000, 1))

    def test_shares_the_last_piece_by_speed(self):
        pieces = self.map(1_000_000)
        slow = pieces.take("wifi", 1_000_000, 100_000)
        self.now += 2
        self.fill(pieces, slow, 200_000)                   # 100 KB/s, 8 s to go
        helper = pieces.steal("phone", 300_000)            # three times as fast
        self.assertEqual((slow.pos, slow.end), (200_000, 400_000))
        self.assertEqual((helper.pos, helper.end), (400_000, 1_000_000))

    def test_takes_over_a_silent_piece(self):
        pieces = self.map(1_000_000)
        silent = pieces.take("wifi", 1_000_000, 100_000)
        self.fill(pieces, silent, 100_000)
        self.now += 10
        helper = pieces.steal("phone", 50_000)
        self.assertEqual((helper.pos, helper.end), (100_000, 1_000_000))
        self.assertEqual(silent.left, 0)

    def test_leaves_a_nearly_finished_piece_alone(self):
        pieces = self.map(1_000_000)
        piece = pieces.take("wifi", 1_000_000, 100_000)
        self.now += 9.8
        self.fill(pieces, piece, 980_000)
        self.assertIsNone(pieces.steal("phone", 5_000_000))

    def test_gives_a_new_piece_time_to_start(self):
        pieces = self.map(100_000)
        pieces.take("wifi", 100_000, 1_000_000)            # should need only 0.1 s
        self.assertIsNone(pieces.steal("phone", 1_000_000))

    def test_a_helper_obeys_its_limit(self):
        pieces = self.map(1_000_000)
        pieces.take("wifi", 1_000_000, 1000)
        self.now += 10
        helper = pieces.steal("phone", 1_000_000, limit=5000)
        self.assertEqual((helper.pos, helper.end), (995_000, 1_000_000))

    def test_a_lost_connection_gives_its_pieces_back_at_once(self):
        pieces = self.map(1000)
        lost = pieces.take("phone", 400, 1, limit=400)
        kept = pieces.take("wifi", 600, 1)
        self.fill(pieces, lost, 100)
        pieces.claim(lost, 50)                             # arrived, but not on disk yet
        pieces.abandon("phone")
        self.assertEqual((lost.left, kept.left), (0, 600))
        self.assertEqual(pieces.claim(lost, 10), 0)
        again = pieces.take("wifi", 1000, 1)
        self.assertEqual((again.pos, again.end), (150, 400))
        pieces.release(lost)                               # its last write never happened
        self.assertEqual(pieces.needed(), [[100, 1000]])

    def test_outstanding_counts_one_owner(self):
        pieces = self.map(1000)
        a = pieces.take("phone", 100, 1, limit=100)
        pieces.take("wifi", 200, 1, limit=200)
        self.fill(pieces, a, 30)
        self.assertEqual(pieces.outstanding("phone"), 70)

    def test_random_downloads_write_every_byte_once(self):
        for seed in range(30):
            rng = random.Random(seed)
            size = rng.randrange(1, 40) * 50_000 + rng.randrange(1000)
            pieces, written, held = self.map(size), bytearray(size), []
            for _ in range(200_000):
                if pieces.finished():
                    break
                self.now += rng.random() * 0.3
                action = rng.random()
                if action < 0.3 and len(held) < 8:
                    speed = rng.choice([1000, 50_000, 5_000_000])
                    limit = rng.choice([None, None, 70_000])
                    piece = pieces.take("x", rng.randrange(1, 400_000), speed, limit) or pieces.steal("x", speed, limit)
                    if piece:
                        held.append(piece)
                elif held:
                    piece = rng.choice(held)
                    at = piece.pos
                    n = pieces.claim(piece, rng.randrange(1, 70_000))
                    if n and rng.random() < 0.95:          # sometimes the write fails
                        written[at:at + n] = bytes(b + 1 for b in written[at:at + n])
                        pieces.wrote(piece, n)
                        failed = False
                    else:
                        failed = True
                    if failed or piece.left == 0 or rng.random() < 0.1:
                        pieces.release(piece)
                        held.remove(piece)
            self.assertTrue(pieces.finished(), f"seed {seed} never finished")
            self.assertEqual(written.count(1), size, f"seed {seed}: some bytes were missed or written twice")


class PaceTest(unittest.TestCase):
    def test_speed_over_the_last_seconds(self):
        meter = Meter(window=3)
        self.assertEqual(meter.speed(), 0)
        for second in range(11):
            meter.add(second, second * 100 if second < 5 else 400 + (second - 4) * 1000)
        self.assertAlmostEqual(meter.speed(), 1000)

    def rest(self, script):
        """Feeds (seconds, phone, others) steps to a PhoneRest, returns when it rested."""
        rest, now, seen = PhoneRest(), 0, []
        for seconds, phone, others in script:
            for _ in range(seconds):
                now += 1
                seen.append(rest.update(now, phone, others))
        return seen

    def test_equal_connections_never_rest(self):
        self.assertFalse(any(self.rest([(120, 15, 15)])))

    def test_phone_alone_never_rests(self):
        self.assertFalse(any(self.rest([(60, 5, 0)])))

    def test_phone_rests_when_it_adds_almost_nothing(self):
        seen = self.rest([(20, 5, 100)])
        self.assertFalse(seen[3], "it needs a few seconds to get going first")
        self.assertTrue(seen[-1])

    def test_phone_wakes_when_wifi_slows_down(self):
        self.assertFalse(self.rest([(20, 5, 100), (1, 0, 40)])[-1])
        self.assertFalse(self.rest([(20, 0, 100), (1, 0, 0)])[-1])

    def test_phone_gets_another_chance(self):
        self.assertIn(False, self.rest([(20, 5, 100), (30, 0, 100)])[20:])


def headers(**values):
    message = Message()
    for name, value in values.items():
        message[name.replace("_", "-")] = value
    return message


class NamesTest(unittest.TestCase):
    def test_cleans_links(self):
        for given, expected in {
            "  https://a.com/x.zip \n": "https://a.com/x.zip",
            "a.com/x.zip": "https://a.com/x.zip",
            "http://a.com/my file.zip#top": "http://a.com/my%20file.zip",
            "https://a.com/a%2Fb.zip?k=1&sig=a%2Bb/c==": "https://a.com/a%2Fb.zip?k=1&sig=a%2Bb/c==",
            "https://a.com": "https://a.com/",
            "https://a.com:8443/हिन्दी.pdf": "https://a.com:8443/%E0%A4%B9%E0%A4%BF%E0%A4%A8%E0%A5%8D%E0%A4%A6%E0%A5%80.pdf",
        }.items():
            self.assertEqual(web.clean_url(given), expected)

    def test_refuses_what_is_not_a_link(self):
        for text in ("", "   ", "magnet:?xt=urn:btih:1", "ftp://a.com/x", "C:\\Users\\me\\file.zip", "https://", "hello there", "https://a.com:port/"):
            with self.assertRaises(web.Problem, msg=text):
                web.clean_url(text)

    def test_finds_the_file_name(self):
        name = web.file_name
        self.assertEqual(name(headers(), "https://cdn.com/8f3a", "https://a.com/get/setup.exe"), "setup.exe")
        self.assertEqual(name(headers(Content_Disposition='attachment; filename="notes 1.pdf"'), "https://a.com/x"), "notes 1.pdf")
        self.assertEqual(name(headers(Content_Disposition="attachment; filename*=UTF-8''%E0%A4%A8%E0%A5%8B%E0%A4%9F.pdf"), "https://a.com/x"), "नोट.pdf")
        self.assertEqual(name(headers(), "https://a.com/My%20File.zip?x=1"), "My File.zip")
        self.assertEqual(name(headers(Content_Type="application/pdf"), "https://a.com/download"), "download.pdf")
        self.assertEqual(name(headers(), "https://a.com/"), "download")

    def test_file_names_are_safe_on_windows(self):
        def given(text):
            return web.file_name(headers(Content_Disposition=f'attachment; filename="{text}"'), "https://a.com/")
        self.assertEqual(given("..\\..\\Windows\\evil.exe"), "evil.exe")
        self.assertEqual(given("../../evil.exe"), "evil.exe")
        self.assertEqual(given("a:b?c*.zip"), "a_b_c_.zip")
        self.assertEqual(given("con.txt"), "_con.txt")
        self.assertEqual(given("trailing. . "), "trailing")
        self.assertLessEqual(len(given("x" * 400 + ".zip")), 170)
        self.assertTrue(given("x" * 400 + ".zip").endswith(".zip"))

    def found(self, **changes):
        values = dict(url="u", name="n", size=10, splits=True, etag='"1"', modified="Mon", sample="s", is_page=False)
        return web.Found(**(values | changes))

    def test_knows_the_same_file_from_another_one(self):
        same = web.same_file
        self.assertTrue(same(self.found(), self.found(url="other")))
        self.assertTrue(same(self.found(), self.found(etag='W/"1"')))
        self.assertTrue(same(self.found(etag=""), self.found(etag="", modified="")))
        self.assertTrue(same(self.found(), self.found(etag='"2"')), "servers of one site often differ in tag only")
        self.assertFalse(same(self.found(), self.found(size=11)))
        self.assertFalse(same(self.found(), self.found(sample="t")))
        self.assertFalse(same(self.found(), self.found(etag='"2"', modified="Tue")))
        self.assertFalse(same(self.found(modified=""), self.found(etag='"2"')))


class WebTest(unittest.TestCase):
    def setUp(self):
        self.data = random.Random(1).randbytes(300_000)
        self.site = FakeSite(self.data)
        self.addCleanup(self.site.close)

    def test_each_session_leaves_through_its_own_connection(self):
        for ip in (WIFI_IP, PHONE_IP):
            session = web.Session(ip)
            response, _ = session.get(self.site.url, 100, 199)
            self.assertEqual(response.read(), self.data[100:200])
            session.close()
        self.assertEqual([r[0] for r in self.site.requests], [WIFI_IP, PHONE_IP])

    def test_one_connection_serves_many_pieces(self):
        session = web.Session(WIFI_IP)
        for first in range(0, 50_000, 10_000):
            response, _ = session.get(self.site.url, first, first + 9_999)
            got = b""
            while chunk := response.read1(4096):
                got += chunk
            self.assertEqual(got, self.data[first:first + 10_000])
        session.close()
        self.assertEqual(self.site.accepted[WIFI_IP], 1)

    def test_a_half_read_answer_is_not_mixed_into_the_next(self):
        session = web.Session(WIFI_IP)
        response, _ = session.get(self.site.url, 0, 99_999)
        response.read1(1000)
        response, _ = session.get(self.site.url, 5000, 5999)
        self.assertEqual(response.read(), self.data[5000:6000])
        session.close()

    def test_looks_at_a_file(self):
        found = web.probe(WIFI_IP, self.site.url)
        self.assertEqual((found.size, found.splits, found.name, found.is_page), (300_000, True, "file.bin", False))
        self.site.splits = False
        found = web.probe(WIFI_IP, self.site.url)
        self.assertEqual((found.size, found.splits), (300_000, False))
        self.site.sends_size = False
        self.assertIsNone(web.probe(WIFI_IP, self.site.url).size)

    def test_same_file_is_recognised_with_and_without_splitting(self):
        with_pieces = web.probe(WIFI_IP, self.site.url)
        self.site.splits = False
        self.assertEqual(with_pieces.sample, web.probe(PHONE_IP, self.site.url).sample)

    def test_looks_at_an_empty_file(self):
        self.site.data = b""
        found = web.probe(WIFI_IP, self.site.url)
        self.assertEqual(found.size, 0)

    def test_follows_links_and_keeps_cookies(self):
        self.site.needs_cookie = True
        found = web.probe(WIFI_IP, self.site.root + "/moved")
        self.assertEqual((found.size, found.url), (300_000, self.site.url))

    def test_explains_what_went_wrong(self):
        for path, word in {"/missing": "doesn't exist", "/private": "log in", "/loop": "circles"}.items():
            with self.assertRaises(web.Problem) as caught:
                web.probe(WIFI_IP, self.site.root + path)
            self.assertIn(word, str(caught.exception))

    def test_notices_a_web_page(self):
        self.assertTrue(web.probe(WIFI_IP, self.site.root + "/page").is_page)

    def test_notices_a_busy_site(self):
        self.site.max_connections = 0
        with self.assertRaises(web.Busy) as caught:
            web.probe(WIFI_IP, self.site.url)
        self.assertEqual(caught.exception.wait, 1)

    def test_a_look_that_is_cut_short_does_not_count(self):
        self.site.rate = {WIFI_IP: 100_000}                # the first 64 KB take 0.6 s
        threading.Timer(0.3, self.site.unplugged.add, [WIFI_IP]).start()
        with self.assertRaises(OSError):
            web.probe(WIFI_IP, self.site.url)

    def test_does_not_pose_as_a_browser(self):
        self.site.page_for_browsers = True                 # like SourceForge and VLC
        self.assertFalse(web.probe(WIFI_IP, self.site.url).is_page)

    def test_follows_a_forward_with_accents_in_it(self):
        self.site.path = "/f%C3%AFle%20one.bin"
        for place in ("/fïle one.bin", "/f%C3%AFle%20one.bin"):
            self.site.forwards = {"/start": place.encode().decode("latin-1")}      # raw bytes, as some sites send them
            self.assertEqual(web.probe(WIFI_IP, self.site.root + "/start").name, "fïle one.bin")

    def test_abort_stops_a_running_answer(self):
        self.site.rate = {WIFI_IP: 50_000}                 # would take 6 seconds
        session = web.Session(WIFI_IP)
        self.addCleanup(session.close)
        response, _ = session.get(self.site.url)
        threading.Timer(0.3, session.abort).start()
        began, got = time.monotonic(), 0
        try:
            while chunk := response.read1(1000):
                got += len(chunk)
        except (OSError, ValueError):
            pass
        self.assertLess(time.monotonic() - began, 2)
        self.assertLess(got, 100_000)
        with self.assertRaises(ConnectionError):
            session.get(self.site.url)


if __name__ == "__main__":
    unittest.main()
