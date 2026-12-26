"""A website on this computer that misbehaves on request.

Every address starting with 127 belongs to this computer, so 127.0.0.1 can play the WiFi and
127.0.0.2 the phone. The site sees which one a request came from and can treat them differently.
"""
import re
import socket
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

WIFI_IP, PHONE_IP, IPV6 = "127.0.0.1", "127.0.0.2", "::1"


class FakeSite:
    def __init__(self, data, path="/file.bin"):
        self.data = data
        self.path = path
        self.files = {}               # path -> contents, for more than one file
        self.other_files = {}         # (ip, path) -> different contents
        self.refuses = None           # visitors who call themselves this
        self.refused = set()          # (ip, path)
        self.rate = {}                # ip -> bytes per second, shared by its connections
        self.splits = True            # can it send part of a file?
        self.sends_size = True
        self.max_connections = None   # per ip; more get "429 too many requests"
        self.silent_after = {}        # ip -> bytes sent before it goes quiet without hanging up
        self.unplugged = set()        # ips whose connections are cut
        self.mute = set()             # ips that never get an answer
        self.login_page = set()       # ips that only ever see a login page
        self.page_for_browsers = False
        self.other_data = {}          # ip -> different contents
        self.version = '"v1"'
        self.version_for = {}
        self.modified = "Fri, 25 Dec 2026 10:00:00 GMT"
        self.signed = False           # send every visitor to a private address that can expire
        self.ticket = 1
        self.headers = {}
        self.needs_cookie = False
        self.forwards = {}            # path -> where to send visitors instead
        self.sent = Counter()
        self.requests = []            # (ip, path, range, status)
        self.accepted = Counter()     # connections opened per ip
        self.active = Counter()
        self.lock = threading.Lock()
        self._next = {}
        self.closing = False
        self._servers = []
        self._serve(_Server, "127.0.0.1", 0)

    def _serve(self, kind, ip, port):
        server = kind((ip, port), _Handler)
        server.site = self
        self._servers.append(server)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def also_ipv6(self):
        """From now on it can also be reached the newer way, under the same port."""
        self._serve(_NewerServer, IPV6, self._servers[0].server_port)

    @property
    def root(self):
        return f"http://127.0.0.1:{self._servers[0].server_port}"

    @property
    def url(self):
        return self.root + self.path

    def close(self):
        self.closing = True
        for server in self._servers:
            server.shutdown()
            server.server_close()

    def pace(self, ip, n):
        rate = self.rate.get(ip)
        if not rate:
            return
        with self.lock:
            now = time.perf_counter()
            due = max(self._next.get(ip, now), now - 0.05) + n / rate
            self._next[ip] = due
        time.sleep(max(0, due - time.perf_counter()))


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128

    def handle_error(self, request, client_address):
        pass


class _NewerServer(_Server):
    address_family = socket.AF_INET6


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self):
        super().setup()
        self.server.site.accepted[self.client_address[0]] += 1

    def log_message(self, *args):
        pass

    def _answer(self, status, body=b"", kind="text/plain", **headers):
        self._note(status)
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def _note(self, status):
        site = self.server.site
        with site.lock:
            site.requests.append((self.client_address[0], self.path, self.headers.get("Range"), status))

    def do_GET(self):
        site, ip = self.server.site, self.client_address[0]
        if ip in site.unplugged:
            self.close_connection = True
            return
        while ip in site.mute and not site.closing:
            time.sleep(0.02)
        if ip in site.login_page:
            return self._answer(200, b"<html>Log in to the hostel WiFi</html>", "text/html; charset=utf-8")
        if site.page_for_browsers and "Mozilla" in self.headers.get("User-Agent", ""):
            return self._answer(200, b"<html>Your download starts in 5 seconds</html>", "text/html")
        path = self.path.split("?")[0]
        if site.refuses and site.refuses in self.headers.get("User-Agent", "") or (ip, path) in site.refused:
            return self._answer(403)
        if path in site.forwards:
            return self._answer(302, Location=site.forwards[path])
        if path == "/check":
            return self._answer(200, b"all is well")
        if path == "/missing":
            return self._answer(404)
        if path == "/private":
            return self._answer(401)
        if path == "/page":
            return self._answer(200, b"<html>Click here to download</html>", "text/html")
        if path == "/loop":
            return self._answer(302, Location="/loop")
        if path == "/moved":
            return self._answer(302, Location="." + site.path, Set_Cookie="pass=ok; Path=/")
        if site.needs_cookie and "pass=ok" not in (self.headers.get("Cookie") or ""):
            return self._answer(403)
        if site.signed:
            if path == site.path:
                return self._answer(302, Location=f"/signed/{ip}/{site.ticket}{site.path}")
            _, _, who, ticket, _ = path.split("/", 4)
            if who != ip or int(ticket) != site.ticket:
                return self._answer(403)
        elif path != site.path and path not in site.files:
            return self._answer(404)
        with site.lock:
            site.active[ip] += 1
            full = site.max_connections is not None and site.active[ip] > site.max_connections
        try:
            if full:
                return self._answer(429, Retry_After="1")
            self._send_file(site, ip, site.other_files.get((ip, path)) or site.files.get(path) or site.other_data.get(ip, site.data))
        finally:
            with site.lock:
                site.active[ip] -= 1

    def _send_file(self, site, ip, data):
        first, last, status = 0, len(data) - 1, 200
        wanted = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range") or "")
        if wanted and site.splits:
            first = int(wanted[1])
            last = min(last, int(wanted[2] or last))
            if first >= len(data):
                return self._answer(416, Content_Range=f"bytes */{len(data)}")
            status = 206
        self._note(status)
        self.send_response(status)
        if status == 206:
            self.send_header("Content-Range", f"bytes {first}-{last}/{len(data)}")
        if site.sends_size:
            self.send_header("Content-Length", str(last - first + 1))
        else:
            self.send_header("Connection", "close")
            self.close_connection = True
        version = site.version_for.get(ip, site.version)
        if version:
            self.send_header("ETag", version)
        if site.modified:
            self.send_header("Last-Modified", site.modified)
        for name, value in ({"Content-Type": "application/octet-stream"} | site.headers).items():
            self.send_header(name, value)
        self.end_headers()
        step = min(16384, max(1024, int((site.rate.get(ip) or 1e9) * 0.02)))
        at = first
        while at <= last:
            if ip in site.unplugged:
                self.close_connection = True
                self.connection.close()
                return
            quiet = site.silent_after.get(ip)
            if quiet is not None and site.sent[ip] >= quiet:
                if site.closing:
                    return
                time.sleep(0.05)
                continue
            part = data[at:min(at + step, last + 1)]
            site.pace(ip, len(part))
            self.wfile.write(part)
            with site.lock:
                site.sent[ip] += len(part)
            at += len(part)
