"""What TwoLane remembers between visits."""
import ctypes
import json
import os
import uuid
from dataclasses import dataclass

from . import NAME

FILE = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), NAME, "settings.json")


@dataclass
class Settings:
    file: str
    folder: str                 # where downloads go
    limit_on: bool = False
    limit_gb: float = 2.0       # mobile data per download
    page: str = "file"          # or "computer"
    total_on: bool = False
    total_gb: float = 10.0      # mobile data for games and apps, each time that is turned on
    everything: bool = False    # not only game stores
    help_epic: bool = False     # put pieces of a game into its folder

    def save(self):
        remembered = {name: value for name, value in vars(self).items() if name != "file"}
        try:
            os.makedirs(os.path.dirname(self.file), exist_ok=True)
            with open(self.file + ".new", "w", encoding="utf-8") as out:
                json.dump(remembered, out, indent=2)
            os.replace(self.file + ".new", self.file)
        except OSError:
            pass                # forgetting a setting is no reason to stop


def load(file=FILE):
    try:
        with open(file, encoding="utf-8") as saved:
            saved = json.load(saved)
    except (OSError, ValueError):
        saved = None
    if not isinstance(saved, dict):
        saved = {}
    folder = saved.get("folder")

    def gb(name, usual):
        value = saved.get(name)
        return value if isinstance(value, (int, float)) and 0 < value < 1e6 else usual

    return Settings(
        file=file,
        folder=folder if isinstance(folder, str) and os.path.isdir(folder) else downloads_folder(),
        limit_on=saved.get("limit_on") is True,
        limit_gb=gb("limit_gb", 2.0),
        page="computer" if saved.get("page") == "computer" else "file",
        total_on=saved.get("total_on") is True,
        total_gb=gb("total_gb", 10.0),
        everything=saved.get("everything") is True,
        help_epic=saved.get("help_epic") is True,
    )


def downloads_folder():
    """The Downloads folder, also when the user has moved it."""
    which = (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID("374DE290-123F-4565-9164-39C4925E467B").bytes_le)
    path = ctypes.c_wchar_p()
    try:
        if ctypes.windll.shell32.SHGetKnownFolderPath(which, 0, None, ctypes.byref(path)) == 0 and os.path.isdir(path.value):
            return path.value
    finally:
        ctypes.windll.ole32.CoTaskMemFree(path)
    return os.path.expanduser("~")
