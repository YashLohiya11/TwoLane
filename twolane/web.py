"""Talks to websites. Every Session leaves through one chosen internet connection."""
import hashlib
import http.client
import http.cookiejar
import mimetypes
import re
import socket
import ssl
import string
import urllib.request
from dataclasses import dataclass
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

from . import NAME, VERSION

SAMPLE = 64 * 1024
TIMEOUT = 10
_AGENT = f"{NAME}/{VERSION}"      # posing as a browser gets web pages instead of files from some sites
_TLS = ssl.create_default_context()
_MOVED = (301, 302, 303, 307, 308)


class Problem(Exception):
    """Something the user needs to know, already in words meant for them."""


class Busy(Exception):
    """The site refuses more connections for now."""

    def __init__(self, wait):
        super().__init__(f"busy for {wait} s")
        self.wait = wait


class Stale(Exception):
    """The address this connection was given has stopped working."""


def clean_url(text):
    """Turns what the user pasted into a proper link, or explains why it can't be one."""
    not_a_link = Problem("That doesn't look like a download link. It should start with http:// or https://")
    text = (text.strip().splitlines() or [""])[0].strip(" \t<>\"'")
    if not text:
        raise Problem("Paste a download link first.")
    if text.lower().startswith("magnet:"):
        raise Problem(f"That is a torrent link. {NAME} can only download normal http and https links.")
    if "://" not in text:
        if not re.match(r"[\w.-]+\.[a-z]{2,}(:\d+)?(/|\?|$)", text, re.I):
            raise not_a_link
        text = "https://" + text
    try:
        parts = urlsplit(text)
        host, port = parts.hostname, parts.port
        host = host.encode("idna").decode() if host and not host.isascii() else host
    except (ValueError, UnicodeError):
        raise not_a_link from None
    if parts.scheme not in ("http", "https") or not host:
        raise not_a_link
    place = f"[{host}]" if ":" in host else host
    if port:
        place += f":{port}"
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=~[]")
    return urlunsplit((parts.scheme, place, path, quote(parts.query, safe="/%:@!$&'()*+,;=~[]?"), ""))


def file_name(headers, *urls):
    """A sensible name that Windows accepts, from what the site says or else from the link."""
    name = headers.get_filename() or ""
    try:
        name = name.encode("latin-1").decode("utf-8")      # http.client reads headers as latin-1
    except UnicodeError:
        pass
    if not name:
        from_links = [unquote(urlsplit(url).path).rstrip("/").rsplit("/", 1)[-1] for url in urls]
        with_ending = [n for n in from_links if re.search(r"\.\w{1,8}$", n)]
        name = (with_ending or [n for n in from_links if n] or [""])[0]
    name = re.split(r"[\\/]", name)[-1]
    name = re.sub(r'[<>:"|?*\x00-\x1f\x7f]', "_", name).strip(" .") or "download"
    stem, dot, ending = name.rpartition(".")
    if not dot or len(ending) > 16:
        stem, ending = name, ""
        kind = headers.get_content_type() if "Content-Type" in headers else ""
        if kind and kind != "application/octet-stream":
            ending = (mimetypes.guess_extension(kind) or "").lstrip(".")
    if re.fullmatch(r"(con|prn|aux|nul|com\d|lpt\d)", stem.split(".")[0], re.I):
        stem = "_" + stem
    return stem[:140].rstrip(" .") + (f".{ending}" if ending else "")


@dataclass(frozen=True)
class Found:
    """What a site says about the file, as seen through one connection."""
    url: str              # where the file really is, after any forwarding
    name: str
    size: int | None
    splits: bool          # can the site send part of it?
    etag: str
    modified: str
    sample: str           # fingerprint of the first bytes
    is_page: bool         # a web page instead of a file


def same_version(found, etag, modified):
    """Is an answer with these headers still about the file we found?"""
    def plain(tag):
        return tag.removeprefix("W/").strip('"')
    if found.etag and etag and plain(found.etag) == plain(etag):
        return True
    if found.modified and modified:
        return found.modified == modified
    return not (found.etag and etag)


def same_file(a, b):
    return a.size == b.size and a.sample == b.sample and same_version(a, b.etag, b.modified)


class Session:
    """One reusable connection to a site, through the internet connection with this local address."""

    def __init__(self, ip, jar=None):
        self.ip = ip
        self.jar = http.cookiejar.CookieJar() if jar is None else jar
        self._conn = self._sock = self._place = self._answer = None
        self._aborted = False

    def get(self, url, first=None, last=None):
        """Asks for a file, or bytes first..last of it. Returns the answer and where it came from."""
        if self._aborted:
            raise ConnectionAbortedError("stopped")
        for _ in range(10):
            answer = self._send(url, first, last)
            forward = answer.getheader("Location")
            if answer.status not in _MOVED or not forward:
                return answer, url
            if answer.length is not None and answer.length <= SAMPLE:
                answer.read()
            forward = quote(forward, safe=string.punctuation, encoding="latin-1")      # as http.client read it
            url = clean_url(urljoin(url, forward))
        raise Problem(f"This link keeps sending {NAME} in circles and never reaches a file.")

    def _send(self, url, first, last):
        parts = urlsplit(url)
        place = (parts.scheme, parts.hostname, parts.port)
        request = urllib.request.Request(url)       # only used to work out the cookies
        self.jar.add_cookie_header(request)
        headers = {"User-Agent": _AGENT, "Accept": "*/*", "Accept-Encoding": "identity"}
        if request.has_header("Cookie"):
            headers["Cookie"] = request.get_header("Cookie")
        if first is not None:
            headers["Range"] = f"bytes={first}-{'' if last is None else last}"
        target = urlunsplit(("", "", parts.path or "/", parts.query, ""))
        reuse = (
            self._conn is not None and self._conn.sock is not None and place == self._place
            and (self._answer is None or self._answer.isclosed())
        )
        while True:
            if not reuse:
                self._connect(parts, place)
            try:
                self._conn.request("GET", target, headers=headers)
                self._answer = self._conn.getresponse()
                break
            except (http.client.RemoteDisconnected, ConnectionError):
                if not reuse or self._aborted:
                    raise
                reuse = False                       # the site had hung up while we were idle
        self.jar.extract_cookies(self._answer, request)
        return self._answer

    def _connect(self, parts, place):
        self.close()
        options = {"timeout": TIMEOUT, "source_address": (self.ip, 0)}
        if parts.scheme == "https":
            conn = http.client.HTTPSConnection(parts.hostname, parts.port, context=_TLS, **options)
        else:
            conn = http.client.HTTPConnection(parts.hostname, parts.port, **options)
        self._conn = conn
        conn.connect()
        self._sock, self._place = conn.sock, place
        if self._aborted:
            self.close()
            raise ConnectionAbortedError("stopped")

    def close(self):
        if self._answer is not None:
            self._answer.close()
        if self._conn is not None:
            self._conn.close()
        self._conn = self._sock = self._answer = None

    def abort(self):
        """Ends the session from another thread. A worker waiting on a silent site notices at its timeout."""
        self._aborted = True
        sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except (OSError, ValueError):
                pass


def _content_range(answer):
    """(first byte, total size or None) of a partial answer."""
    match = re.match(r"bytes (\d+)-\d+/(\d+|\*)", answer.getheader("Content-Range") or "")
    if not match:
        raise http.client.HTTPException("partial answer without a range")
    return int(match[1]), None if match[2] == "*" else int(match[2])


def _busy(answer):
    wait = answer.getheader("Retry-After") or ""
    return Busy(min(int(wait), 30) if wait.isdigit() else 2)


def _refusal(status):
    if status in (401, 407):
        return Problem(f"The site wants you to log in for this file, which {NAME} can't do yet.")
    if status == 403:
        return Problem("The site refused this link. It may have expired, or need a login. Copy a fresh link and try again.")
    if status in (404, 410):
        return Problem("The site says this file doesn't exist. Check the link.")
    if status >= 500:
        return Problem(f"The site is having trouble (error {status}). Try again later.")
    return Problem(f"The site didn't accept this link (error {status}).")


def probe(ip, url, jar=None):
    """Looks at the start of a file through one connection."""
    session = Session(ip, jar)
    try:
        answer, where = session.get(url, 0, SAMPLE - 1)
        if answer.status == 416:                    # an empty file has no first byte to ask for
            answer, where = session.get(url)
        if answer.status in (429, 503):
            raise _busy(answer)
        if answer.status not in (200, 206):
            raise _refusal(answer.status)
        size, splits = answer.length, False
        if answer.status == 206:
            first, size = _content_range(answer)
            if first != 0:
                raise http.client.HTTPException("the site sent the wrong part of the file")
            splits = size is not None
        start = b""
        while len(start) < SAMPLE and (chunk := answer.read1(SAMPLE - len(start))):
            start += chunk
        if size is not None and len(start) < min(SAMPLE, size):
            raise ConnectionError("the site hung up early")     # half a sample would look like another file
        kind = answer.headers.get_content_type() if "Content-Type" in answer.headers else ""
        attached = "attachment" in (answer.getheader("Content-Disposition") or "").lower()
        return Found(
            url=where,
            name=file_name(answer.headers, where, url),
            size=size,
            splits=splits,
            etag=answer.getheader("ETag") or "",
            modified=answer.getheader("Last-Modified") or "",
            sample=hashlib.sha256(start).hexdigest(),
            is_page=kind in ("text/html", "application/xhtml+xml") and not attached,
        )
    finally:
        session.close()


def check_piece(answer, found, first):
    """Makes sure an answer really is the part of the file we asked for."""
    if answer.status in (429, 503):
        raise _busy(answer)
    if answer.status == 206:
        if _content_range(answer) == (first, found.size) and same_version(
            found, answer.getheader("ETag") or "", answer.getheader("Last-Modified") or ""
        ):
            return
        raise Stale
    if answer.status < 500:
        raise Stale
    raise http.client.HTTPException(f"error {answer.status}")
