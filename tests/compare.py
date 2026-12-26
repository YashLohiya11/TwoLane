"""Measures what TwoLane gains on the real internet: one file over each connection alone, then over all of them.

    python tests/compare.py

It fetches a 35 MB file each time, checks it and deletes it again. That takes about a minute at 15 Mbps, and at most
about 75 MB of mobile data with one phone.
"""
import ctypes
import hashlib
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from twolane import NAME, links, words
from twolane.engine import Download

FILE = "https://nodejs.org/dist/v22.12.0/node-v22.12.0-win-x64.zip"
CHECKSUM = "2b8f2256382f97ad51e29ff71f702961af466c4616393f767455501e6aece9b8"      # as published on nodejs.org
PATIENCE = 300              # seconds per run


def fetch(url, checksum, over):
    """Fetches the file over these connections. Returns the seconds it took and what the download says about itself."""
    folder = tempfile.mkdtemp(prefix="twolane-compare-")
    job = Download(url, folder, scan=lambda: over)
    try:
        began = time.monotonic()
        job.start().wait(PATIENCE)
        took = time.monotonic() - began
        if job.state != "done":
            sys.exit(f"That didn't work. {job.message or f'It was not finished after {PATIENCE // 60} minutes.'}")
        if hashlib.sha256(Path(job.path).read_bytes()).hexdigest() != checksum:
            sys.exit("The file arrived damaged.")
        return took, job.view()
    finally:
        job.cancel()
        job.wait(15)
        shutil.rmtree(folder, ignore_errors=True)


def compare(url=FILE, checksum=CHECKSUM, on=None):
    on = links.scan() if on is None else on
    if len(on) < 2:
        sys.exit("This needs two connections. Turn on WiFi, plug in your phone and turn on USB tethering.")
    times, mobile_data = [], 0
    for over in [[link] for link in on] + [on]:
        took, view = fetch(url, checksum, over)
        name = f"{over[0].label} alone" if len(over) == 1 else "Together"
        print(f"{name:20} {took:6.1f} s   {words.mbps(view.size / took)}", flush=True)
        times.append(took)
        mobile_data += view.phone_data
    *alone, together = times
    print(f"Together is {min(alone) / together:.2f} times as fast as the faster one alone.")
    print(f"Every file arrived undamaged. Mobile data used: about {words.size(mobile_data)}.")


def window_is_open():
    """Looks for the same sign as the app itself, when it is started twice."""
    open_event = ctypes.windll.kernel32.OpenEventW
    open_event.restype = ctypes.c_void_p
    just_looking = 0x00100000
    return open_event(just_looking, False, f"{NAME} is open") is not None


if __name__ == "__main__":
    if window_is_open():
        sys.exit(f"{NAME} is open. Close it first, so that nothing else is downloading.")
    compare()
