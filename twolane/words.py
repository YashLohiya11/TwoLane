"""Numbers, written the way people read them. 1 GB is 1000 MB here, like on a phone."""
import math


def mbps(*speeds):
    """Internet speed from bytes per second, in the unit internet plans use.

    Several speeds are rounded first and then added up, so that a sum on the screen is always right.
    """
    number = sum(round(speed * 8 / 1e6, 1) for speed in speeds)
    return f"{number:.0f} Mbps" if number >= 99.95 else f"{number:.1f} Mbps"


def megabytes(speed):
    return f"{speed / 1e6:.1f} MB/s"


def size(n):
    if n >= 999.5e6:
        return f"{n / 1e9:.1f} GB"
    if n >= 999.5e3:
        return f"{n / 1e6:.0f} MB"
    return f"{math.ceil(n / 1e3)} KB"


def about(seconds):
    """A rough time, for what is left to do."""
    if seconds < 10:
        return "a few seconds"
    if seconds < 55:
        return f"{round(seconds / 10) * 10} seconds"
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"{minutes} minute{'s' * (minutes > 1)}"
    hours, minutes = divmod(minutes, 60)
    if minutes and hours < 10:
        return f"{hours} h {minutes} min"
    return f"{hours} hour{'s' * (hours > 1)}"
