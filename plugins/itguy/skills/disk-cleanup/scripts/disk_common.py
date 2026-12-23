"""Helpers shared by scan.py and cleanup.py. Standard library only, Python 3.9+."""

import ctypes
import os
import shutil
import stat
import struct
import sys

DATA_VOLUME = "/System/Volumes/Data"
SF_DATALESS = 0x40000000  # macOS: contents live only in the cloud (iCloud, Dropbox, ...)


def human(n):
    """Decimal units, matching Finder and Disk Utility."""
    sign, n = ("-" if n < 0 else ""), abs(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1000 or unit == "TB":
            return f"{sign}{n:.0f} {unit}" if unit in ("B", "KB") else f"{sign}{n:.1f} {unit}"
        n /= 1000


def parse_size(text):
    text = text.strip().upper().rstrip("B")
    mult = {"K": 10**3, "M": 10**6, "G": 10**9, "T": 10**12}.get(text[-1:], 1)
    return int(float(text[:-1] if mult > 1 else text) * mult)


def show(path):
    """Path made safe to print: control characters in filenames are escaped."""
    path = os.fsencode(path).decode("utf-8", "backslashreplace")
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in path)


def allocated(st):
    """Bytes occupied on disk. Unlike st_size, right for sparse and cloud-only files."""
    return st.st_blocks * 512


class _AttrList(ctypes.Structure):
    _fields_ = [("count", ctypes.c_ushort), ("reserved", ctypes.c_ushort), ("common", ctypes.c_uint32),
                ("vol", ctypes.c_uint32), ("dir", ctypes.c_uint32), ("file", ctypes.c_uint32),
                ("fork", ctypes.c_uint32)]


# ATTR_CMNEXT_PRIVATESIZE | ATTR_CMNEXT_CLONEID | ATTR_CMNEXT_CLONE_REFCNT, from <sys/attr.h>
_CLONE_ATTRS = _AttrList(5, 0, 0, 0, 0, 0, 0x8 | 0x100 | 0x1000)
_getattrlist = getattr(ctypes.CDLL(None), "getattrlist", None) if sys.platform == "darwin" else None


def clone_info(path, st):
    """(clone id, number of clones, bytes not shared) for an APFS clone, else None.

    Clones are separate files using the same blocks, so st_blocks counts them in full each time.
    uv, pnpm, Xcode and Finder's Duplicate all make them.
    """
    if not _getattrlist or not st.st_blocks or not stat.S_ISREG(st.st_mode):
        return None
    buf = ctypes.create_string_buffer(64)
    # FSOPT_NOFOLLOW | FSOPT_ATTR_CMN_EXTENDED
    if _getattrlist(os.fsencode(path), ctypes.byref(_CLONE_ATTRS), buf, 64, ctypes.c_ulong(0x1 | 0x20)):
        return None  # not APFS, or gone
    length, private, clone_id, refs = struct.unpack_from("=IqQI", buf.raw)
    if length != 24 or refs < 2:
        return None
    return clone_id, refs, min(private, allocated(st))


def is_dataless(st):
    return bool(getattr(st, "st_flags", 0) & SF_DATALESS)


def is_real_dir(st):
    return stat.S_ISDIR(st.st_mode)


def strip_data_volume(path):
    """/System/Volumes/Data/Users/x and /Users/x are the same file; prefer the latter."""
    if path.startswith(DATA_VOLUME + "/"):
        short = path[len(DATA_VOLUME):]
        try:
            if os.path.samestat(os.lstat(short), os.lstat(path)):
                return short
        except OSError:
            pass
    return path


def usage(path):
    """(total, used, free) for the volume holding path."""
    return tuple(shutil.disk_usage(path))


def bar(fraction, width=20):
    filled = round(max(0.0, min(1.0, fraction)) * width)
    return "█" * filled + "░" * (width - filled)


def setup_output():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")
