"""Finds the internet connections that are on right now: WiFi, a phone over USB, or a cable."""
import ctypes
import ipaddress
import re
import socket
from ctypes import wintypes
from dataclasses import dataclass, field

_ETHERNET, _WIFI, _SIM_CARD = 6, 71, (243, 244)      # adapter type numbers used by Windows
_PHONE = re.compile(r"remote ndis|rndis|usbncm|\bncm\b|apple mobile device|bluetooth", re.I)
_VPN = re.compile(r"\btap-|tunnel|vpn|wireguard|wintun|nordlynx|tailscale|zerotier|\bwarp\b", re.I)
_BUILT_IN_TUNNEL = re.compile(r"teredo|isatap|6to4|ip-https", re.I)
_PRETEND = re.compile(r"hyper-v|vmware|virtual|loopback|npcap", re.I)
_ORDER = ("wifi", "phone", "cable")


@dataclass(frozen=True)
class Adapter:
    """What Windows says about one network adapter."""
    id: str
    description: str
    type: int
    up: bool
    ips: tuple
    has_gateway: bool
    ipv6: tuple = ()


@dataclass(frozen=True)
class Link:
    """An internet connection that files can come through."""
    id: str
    label: str
    kind: str        # "wifi", "phone" or "cable"
    ip: str
    ipv6: tuple = field(default=(), compare=False)      # its addresses of the newer kind. Windows changes them now and then


def _is_vpn(adapter):
    return bool(_VPN.search(adapter.description)) and not _BUILT_IN_TUNNEL.search(adapter.description)


def _kind_and_label(adapter):
    if _is_vpn(adapter) or _PRETEND.search(adapter.description):
        return None
    if adapter.type in _SIM_CARD:
        return "phone", "SIM card"
    if _PHONE.search(adapter.description):
        return "phone", "Phone (Bluetooth)" if "bluetooth" in adapter.description.lower() else "Phone (USB)"
    if adapter.type == _WIFI:
        return "wifi", "WiFi"
    if adapter.type == _ETHERNET:
        return "cable", "Cable"
    return None


def links_from(adapters):
    """Picks the adapters that are on and lead to the internet."""
    found, used = [], {}
    for adapter in adapters:
        ips = [ip for ip in adapter.ips if not ip.startswith(("169.254.", "0."))]
        kind = _kind_and_label(adapter)
        if not (kind and adapter.up and adapter.has_gateway and ips):
            continue
        kind, label = kind
        used[label] = used.get(label, 0) + 1
        if used[label] > 1:
            label = f"{label} {used[label]}"
        found.append(Link(adapter.id, label, kind, ips[0], tuple(ip for ip in adapter.ipv6 if not ip.startswith("fe80:"))))
    return sorted(found, key=lambda link: _ORDER.index(link.kind))


def vpn_in(adapters):
    return any(adapter.up and _is_vpn(adapter) for adapter in adapters)


def scan():
    return links_from(read_adapters())


def vpn_on():
    return vpn_in(read_adapters())


# --- Asking Windows. The layouts below follow IP_ADAPTER_ADDRESSES in iptypes.h, as far as we need it. ---

class _SocketAddress(ctypes.Structure):
    _fields_ = [("address", ctypes.c_void_p), ("length", ctypes.c_int)]


class _AddressEntry(ctypes.Structure):
    """The part that own addresses and gateways have in common."""


_AddressEntry._fields_ = [
    ("length", wintypes.ULONG),
    ("flags", wintypes.DWORD),
    ("next", ctypes.POINTER(_AddressEntry)),
    ("socket_address", _SocketAddress),
]


class _AdapterEntry(ctypes.Structure):
    pass


_AdapterEntry._fields_ = [
    ("length", wintypes.ULONG),
    ("index", wintypes.DWORD),
    ("next", ctypes.POINTER(_AdapterEntry)),
    ("name", ctypes.c_char_p),
    ("first_unicast", ctypes.POINTER(_AddressEntry)),
    ("first_anycast", ctypes.c_void_p),
    ("first_multicast", ctypes.c_void_p),
    ("first_dns_server", ctypes.c_void_p),
    ("dns_suffix", ctypes.c_wchar_p),
    ("description", ctypes.c_wchar_p),
    ("friendly_name", ctypes.c_wchar_p),
    ("physical_address", ctypes.c_ubyte * 8),
    ("physical_address_length", wintypes.ULONG),
    ("flags", wintypes.ULONG),
    ("mtu", wintypes.ULONG),
    ("type", wintypes.ULONG),
    ("status", ctypes.c_int),
    ("ipv6_index", wintypes.DWORD),
    ("zone_indices", wintypes.ULONG * 16),
    ("first_prefix", ctypes.c_void_p),
    ("transmit_speed", ctypes.c_uint64),
    ("receive_speed", ctypes.c_uint64),
    ("first_wins_server", ctypes.c_void_p),
    ("first_gateway", ctypes.POINTER(_AddressEntry)),
]

_WANTED = 0x80 | 0x02 | 0x04 | 0x08      # with gateways; without anycast, multicast and DNS servers
_BUFFER_TOO_SMALL, _NOTHING_THERE, _UP = 111, 232, 1


def _walk(entry):
    while entry:
        yield entry.contents
        entry = entry.contents.next


def _ips(entry, family):
    """The addresses of one kind in a list. Each begins with its kind and a port, both two bytes long."""
    found = [ctypes.string_at(item.socket_address.address, item.socket_address.length) for item in _walk(entry) if item.socket_address.address]
    at, length = (4, 4) if family == socket.AF_INET else (8, 16)
    return tuple(str(ipaddress.ip_address(raw[at:at + length])) for raw in found if int.from_bytes(raw[:2], "little") == family)


def read_adapters():
    """Every network adapter in this computer, on or off."""
    ask = ctypes.windll.iphlpapi.GetAdaptersAddresses
    ask.argtypes = [wintypes.ULONG, wintypes.ULONG, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(wintypes.ULONG)]
    ask.restype = wintypes.ULONG
    size = wintypes.ULONG(32 * 1024)
    for _ in range(5):
        room = ctypes.create_string_buffer(size.value)
        result = ask(socket.AF_UNSPEC, _WANTED, None, room, ctypes.byref(size))
        if result != _BUFFER_TOO_SMALL:
            break
    if result == _NOTHING_THERE:
        return []
    if result:
        raise ctypes.WinError(result)
    return [
        Adapter(
            id=entry.name.decode("ascii", "replace"),
            description=entry.description or "",
            type=entry.type,
            up=entry.status == _UP,
            ips=_ips(entry.first_unicast, socket.AF_INET),
            has_gateway=bool(_ips(entry.first_gateway, socket.AF_INET)),
            ipv6=_ips(entry.first_unicast, socket.AF_INET6),
        )
        for entry in _walk(ctypes.cast(room, ctypes.POINTER(_AdapterEntry)))
    ]
