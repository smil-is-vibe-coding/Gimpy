"""
Gimpy: an iPhone photo importer for Windows

Copies photos and videos from a USB-connected iPhone to a folder on your PC.
- Finds the iPhone through the Windows Shell (the same view File Explorer uses)
- Shows photos and thumbnails live while scanning; pick individual photos or whole months
- Marks photos already in the destination and skips them (same name and size, any subfolder)
- Opens any photo with a click, from the PC copy or straight from the iPhone
- Copy engine reads each file from the iPhone itself, verifies it, and recovers the
  Windows MTP driver when the iPhone refuses a file (see the comments at "Copy engine")
- Writes a per-file log (import_log_*.txt) in the destination
- Groups photos by day within each month; imports into one folder per day by default
- Optional: month folders named YYYY-MM, and a JPG copy of HEIC photos

The window is an HTML/CSS page (ui/) shown with pywebview on WebView2; the sidebar
shows the Windows 11 Mica backdrop.

Requirements: Windows 10/11, Python 3.10+, `pip install -r requirements.txt`
Run: python gimpy.py
"""

import base64
import ctypes
import io
import json
import os
import queue
import re
import struct
import sys
import tempfile
import threading
import time
import uuid
from collections import OrderedDict, deque
from ctypes import wintypes
from pathlib import Path

try:
    import pythoncom
    import win32com.client
    from win32com.shell import shell as shellapi
    WIN32_OK = True
except ImportError:
    WIN32_OK = False

try:
    from PIL import Image, ImageChops
    PIL_OK = True
except ImportError:
    PIL_OK = False

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIC_OK = PIL_OK
except ImportError:
    HEIC_OK = False


SSF_DRIVES = 17  # Shell namespace id for "This PC"
CHUNK_SIZE = 256 * 1024  # per read from the iPhone; reliable and ~35 MB/s over USB
FILE_RETRIES = 1         # extra attempts per file after a bad read + resync
RESYNC_IDLE = 11         # seconds of no traffic for the MTP driver to time out and realign
PART_SUFFIX = ".part"    # files being written; renamed when complete
LOG_PREFIX = "import_log_"
DEVICE_KEYWORDS = ("iphone", "ipad", "apple")

THUMB_SIZE = 256         # thumbnail size in pixels (tiles are drawn smaller, sharp on HiDPI)
SCAN_BATCH = 40          # files sent to the UI per scan update


# --------------------------------------------------------------------------- #
# Shell thumbnails (IShellItemImageFactory via ctypes; pywin32 doesn't wrap it)
# Works for iPhone (MTP) items too, the same way File Explorer gets them.
# --------------------------------------------------------------------------- #

class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]


class _BITMAP(ctypes.Structure):
    _fields_ = [("bmType", wintypes.LONG), ("bmWidth", wintypes.LONG), ("bmHeight", wintypes.LONG),
                ("bmWidthBytes", wintypes.LONG), ("bmPlanes", wintypes.WORD),
                ("bmBitsPixel", wintypes.WORD), ("bmBits", ctypes.c_void_p)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


try:
    _shell32 = ctypes.WinDLL("shell32")
    _gdi32 = ctypes.WinDLL("gdi32")
    _user32 = ctypes.WinDLL("user32")
    _shell32.SHCreateItemFromParsingName.argtypes = [
        wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
    _shell32.SHCreateItemFromParsingName.restype = ctypes.HRESULT
    _shell32.SHCreateItemFromIDList.argtypes = [
        ctypes.c_char_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
    _shell32.SHCreateItemFromIDList.restype = ctypes.HRESULT
    _gdi32.GetObjectW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p]
    _gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                                 ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _user32.GetDC.argtypes = [wintypes.HWND]
    _user32.GetDC.restype = wintypes.HDC
    _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _GetImage = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, wintypes.SIZE,
                                   ctypes.c_int, ctypes.POINTER(wintypes.HBITMAP))
    _Release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
    _IID_IShellItemImageFactory = _GUID.from_buffer_copy(
        uuid.UUID("bcc18b79-ba16-442f-80c4-8a59c30c463b").bytes_le)
    THUMBS_OK = PIL_OK
except (AttributeError, OSError):
    THUMBS_OK = False


def _hbitmap_to_pil(hbm, bg_rgb):
    bm = _BITMAP()
    _gdi32.GetObjectW(hbm, ctypes.sizeof(bm), ctypes.byref(bm))
    w, h = bm.bmWidth, abs(bm.bmHeight)
    bi = _BITMAPINFOHEADER(biSize=ctypes.sizeof(_BITMAPINFOHEADER), biWidth=w, biHeight=-h,
                           biPlanes=1, biBitCount=32, biCompression=0)
    buf = ctypes.create_string_buffer(w * h * 4)
    hdc = _user32.GetDC(None)
    try:
        if not _gdi32.GetDIBits(hdc, hbm, 0, h, buf, ctypes.byref(bi), 0):
            return None
    finally:
        _user32.ReleaseDC(None, hdc)
    img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1)
    alpha = img.getchannel("A")
    rgb = img.convert("RGB")
    lo, hi = alpha.getextrema()
    if hi == 0 or lo == 255:
        return rgb  # no transparency info
    # Premultiplied alpha (icons): out = color + bg * (1 - alpha)
    bg = Image.new("RGB", (w, h), bg_rgb)
    inv = ImageChops.invert(alpha).convert("RGB")
    return ImageChops.add(rgb, ImageChops.multiply(bg, inv))


def shell_thumbnail(ident, size=THUMB_SIZE, bg_rgb=(38, 38, 44)):
    """PIL image for a shell item, or None. `ident` is either a file path (str) or a
    raw ID list (bytes, see item_id). iPhone (MTP) items need the ID list: their
    text parsing names are rejected by SHCreateItemFromParsingName.
    Call from a thread that ran CoInitialize."""
    factory = ctypes.c_void_p()
    iid = ctypes.byref(_IID_IShellItemImageFactory)
    try:
        if isinstance(ident, bytes):
            _shell32.SHCreateItemFromIDList(ident, iid, ctypes.byref(factory))
        else:
            _shell32.SHCreateItemFromParsingName(ident, None, iid, ctypes.byref(factory))
    except OSError:
        return None
    if not factory.value:
        return None
    vtbl = ctypes.cast(factory, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    hbm = wintypes.HBITMAP()
    try:
        _GetImage(vtbl[3])(factory, wintypes.SIZE(size, size), 0, ctypes.byref(hbm))  # 0 = resize to fit
    except OSError:
        return None
    finally:
        _Release(vtbl[2])(factory)
    try:
        img = _hbitmap_to_pil(hbm, bg_rgb)
    finally:
        _gdi32.DeleteObject(hbm)
    if img is not None:
        img.thumbnail((size, size))
    return img


# --------------------------------------------------------------------------- #
# Shell / device helpers (must be called from a thread that ran CoInitialize)
# --------------------------------------------------------------------------- #

def get_shell():
    return win32com.client.Dispatch("Shell.Application")


def item_filename(item):
    """Real file name with extension (item.Name can hide extensions)."""
    try:
        name = item.ExtendedProperty("System.FileName")
        if name:
            return str(name)
    except Exception:
        pass
    return str(item.Name)


def item_size(item):
    size = 0
    try:
        size = int(item.Size or 0)
    except Exception:
        pass
    if not size:
        try:
            size = int(item.ExtendedProperty("System.Size") or 0)
        except Exception:
            size = 0
    return size


def find_device(shell):
    this_pc = shell.NameSpace(SSF_DRIVES)
    for item in this_pc.Items():
        if any(k in str(item.Name).lower() for k in DEVICE_KEYWORDS):
            return item
    return None


def find_photo_root(shell):
    """Returns (device_name, shell folder containing the month folders) or (name, None)."""
    device = find_device(shell)
    if device is None:
        return None, None
    dev_folder = device.GetFolder
    storage = None
    for item in dev_folder.Items():
        if item.IsFolder:
            storage = item.GetFolder  # usually "Internal Storage"
            break
    if storage is None:
        return str(device.Name), None
    # Some setups show Internal Storage\DCIM\..., others show the month folders directly
    for item in storage.Items():
        if item.IsFolder and str(item.Name).upper() == "DCIM":
            return str(device.Name), item.GetFolder
    return str(device.Name), storage


def item_id(item):
    """Absolute ID list of a Shell FolderItem as raw bytes (for thumbnails), or b"".
    Unlike item.Path, this works for files on the iPhone."""
    try:
        pidl = shellapi.SHGetIDListFromObject(item._oleobj_)
        return b"".join(struct.pack("<H", len(part) + 2) + part for part in pidl) + b"\0\0"
    except Exception:
        return b""


# --------------------------------------------------------------------------- #
# File helpers
# --------------------------------------------------------------------------- #

def pretty_folder_name(name):
    """202207_a -> 2022-07"""
    m = re.match(r"^(\d{4})(\d{2})", name)
    return f"{m.group(1)}-{m.group(2)}" if m else name


_DUP_SUFFIX = re.compile(r"^(.*)_\d+$")


def index_destination(dest_root):
    """{lowercase file name: {size: path}} for every file under dest_root.
    Renamed duplicates (IMG_1_2.JPG) are also indexed under their original name, so a
    photo counts as imported no matter which subfolder or naming option was used."""
    index = {}
    if not dest_root.is_dir():
        return index
    for dirpath, _dirs, files in os.walk(dest_root):
        for name in files:
            if name.endswith(PART_SUFFIX) or name.startswith(LOG_PREFIX):
                continue
            try:
                size = os.path.getsize(os.path.join(dirpath, name))
            except OSError:
                continue
            path = os.path.join(dirpath, name)
            index.setdefault(name.lower(), {}).setdefault(size, path)
            stem, ext = os.path.splitext(name)
            m = _DUP_SUFFIX.match(stem)
            if m:
                index.setdefault((m.group(1) + ext).lower(), {}).setdefault(size, path)
    return index


def is_imported(index, filename, size):
    """Path of the imported copy of this file, or None."""
    sizes = index.get(filename.lower())
    if not sizes:
        return None
    if size:
        return sizes.get(size)
    return next(iter(sizes.values()))  # size unknown: trust the name


def unique_path(path):
    if not path.exists():
        return path
    n = 1
    while True:
        candidate = path.with_name(f"{path.stem}_{n}{path.suffix}")
        if not candidate.exists():
            return candidate
        n += 1


def convert_heic(path):
    jpg = path.with_suffix(".jpg")
    if jpg.exists():
        return False
    with Image.open(path) as img:
        exif = img.info.get("exif")
        rgb = img.convert("RGB")
        if exif:
            rgb.save(jpg, "JPEG", quality=95, exif=exif)
        else:
            rgb.save(jpg, "JPEG", quality=95)
    return True


def item_mtime(item):
    """Modified time of a device file as a Unix timestamp, or None.
    (FolderItem.ModifyDate is blank, 1899-12-30, for iPhone files.)"""
    for prop in ("System.DateModified", "System.DateCreated"):
        try:
            value = item.ExtendedProperty(prop)
            if value is not None and value.year > 1980:
                return value.timestamp()
        except Exception:
            pass
    return None


def local_day(ts):
    """Unix timestamp -> 'YYYY-MM-DD' in the PC's time zone, or '' when unknown.
    (For iPhone files System.DateModified is the time the photo was taken, in UTC.)"""
    if not ts:
        return ""
    try:
        return time.strftime("%Y-%m-%d", time.localtime(ts))
    except (OverflowError, OSError, ValueError):
        return ""


# --------------------------------------------------------------------------- #
# Copy engine: reads the file straight from the iPhone in chunks and writes it
# ourselves, instead of Shell CopyHere (fire-and-forget, hides errors, so a
# failed transfer looked like a 2-minute "timeout").
#
# Why the verification and resync below exist: when the iPhone refuses a file it
# answers with an MTP "Incomplete Transfer" response (0x2007). The Windows MTP
# driver then hands those 12 response bytes back as the file's data and gets one
# step out of sync: every following read returns the PREVIOUS file's contents, in
# every process, until it is drained. So every file is checked against the size
# from the scan and its file-type header, and after any bad read we read two small
# probe files alternately until both come back right before continuing.
# --------------------------------------------------------------------------- #

class CopyStopped(Exception):
    pass


class BadRead(Exception):
    def __init__(self, msg, refused=False):
        super().__init__(msg)
        self.refused = refused  # the iPhone answered with an MTP response instead of data


class DeviceStuck(Exception):
    pass


MTP_RESPONSE_HEADER = b"\x0c\x00\x00\x00\x03\x00"  # 12-byte MTP response container

# Expected leading bytes per extension: (offset, bytes options)
_MAGIC = {
    ".jpg": (0, (b"\xff\xd8\xff",)), ".jpeg": (0, (b"\xff\xd8\xff",)),
    ".png": (0, (b"\x89PNG",)), ".gif": (0, (b"GIF8",)),
    ".heic": (4, (b"ftyp",)), ".heif": (4, (b"ftyp",)), ".mov": (4, (b"ftyp", b"wide", b"mdat", b"moov", b"free")),
    ".mp4": (4, (b"ftyp",)), ".m4v": (4, (b"ftyp",)), ".webp": (0, (b"RIFF",)),
}


def pidl_from_raw(raw):
    """Raw ID list bytes (see item_id) -> pywin32 PIDL (list of item ids)."""
    parts, i = [], 0
    while i + 2 <= len(raw):
        cb = struct.unpack_from("<H", raw, i)[0]
        if cb == 0:
            break
        parts.append(raw[i + 2:i + cb])
        i += cb
    return parts


def open_device_stream(item):
    """Read stream for a device file, given a Shell FolderItem or a raw ID list (bytes)."""
    pidl = pidl_from_raw(item) if isinstance(item, bytes) else shellapi.SHGetIDListFromObject(item._oleobj_)
    si = shellapi.SHCreateItemFromIDList(pidl, shellapi.IID_IShellItem)
    return si.BindToHandler(None, shellapi.BHID_Stream, pythoncom.IID_IStream)


def com_error_text(e):
    code = (e.args[0] if e.args else 0) & 0xFFFFFFFF
    if code == 0x80042007:
        return "the iPhone refused the transfer (MTP Incomplete Transfer)"
    if code == 0x8007001E:
        return "the system cannot read from the device"
    return f"{e.args[1] if len(e.args) > 1 else e} (0x{code:08X})"


def stream_copy(item, out, stop_event, on_bytes):
    """Reads one device file into the open file `out`. Returns (bytes written, first bytes).
    Raises BadRead when the device sent an MTP response instead of data.

    The stream is always read to its end (when possible) and released before returning
    or raising: an unfinished transfer that stays open blocks every later read."""
    stream = None
    refused = None
    try:
        stream = open_device_stream(item)
        written = 0
        head = b""
        while True:
            if stop_event.is_set():
                raise CopyStopped()
            data = stream.Read(CHUNK_SIZE)
            if not data:
                break
            if written == 0:
                head = data[:16]
                if len(data) == 12 and data.startswith(MTP_RESPONSE_HEADER):
                    refused = int.from_bytes(data[6:8], "little")
                    while stream.Read(CHUNK_SIZE):  # let the transfer finish
                        pass
                    break
            out.write(data)
            written += len(data)
            on_bytes(len(data))
    except pythoncom.com_error as e:
        stream = None
        raise BadRead(com_error_text(e)) from None
    finally:
        stream = None  # release the COM stream now, not when the exception is freed
    if refused is not None:
        raise BadRead(f"the iPhone refused the transfer (MTP response 0x{refused:04X})", refused=True)
    return written, head


def check_copy(filename, written, expected, head):
    """Raises BadRead unless the data looks like this file (size from the scan + type header)."""
    if expected and written != expected:
        raise BadRead(f"got {written} bytes, expected {expected} (driver out of sync)")
    magic = _MAGIC.get(os.path.splitext(filename)[1].lower())
    if magic and written:
        offset, options = magic
        if not any(head[offset:offset + len(o)] == o for o in options):
            raise BadRead("file contents don't match its type (driver out of sync)")


def read_size(item):
    """Reads a whole device file and returns how many bytes came back (-1 on error)."""
    try:
        stream = open_device_stream(item)
        total = 0
        while True:
            data = stream.Read(CHUNK_SIZE)
            if not data:
                return total
            total += len(data)
    except pythoncom.com_error:
        return -1


def in_sync(probes):
    """Reads two files with different sizes. Both come back right only when the driver is
    in step (re-reading one file is no proof: a lagging read returns its own earlier copy)."""
    (a, size_a), (b, size_b) = probes[:2]
    # Always read A, B, A, B: right after a fault the first two reads error out, and those
    # have to be used up before the idle timeout can realign the driver. Judge the last pair.
    got = [read_size(a), read_size(b), read_size(a), read_size(b)]
    return got[2] == size_a and got[3] == size_b


def resync(probes, stop_event, rounds=4):
    """Brings the MTP driver back in step.

    Measured with an iPhone: after a refused file, or a read abandoned halfway, the next
    two reads error and then every read returns the PREVIOUS request's data. The driver
    recovers by itself once the link has been idle for about 10 seconds (its transfer
    timeout), so: check, and if needed wait idle and check again."""
    if len(probes) < 2:
        return _idle(RESYNC_IDLE, stop_event)
    if in_sync(probes):
        return True
    for _ in range(rounds):
        if not _idle(RESYNC_IDLE, stop_event):
            return False
        if in_sync(probes):
            return True
    return False


def _idle(seconds, stop_event):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if stop_event.is_set():
            return False
        time.sleep(0.2)
    return True


def pick_probes(jobs):
    """Two small files with different sizes, used to check that the driver is in sync."""
    probes, seen = [], set()
    for _, f, _name, size in sorted(jobs, key=lambda j: j[3]):
        if size >= 512 and size not in seen:
            probes.append((f, size))
            seen.add(size)
        if len(probes) == 2:
            break
    return probes


class ImportLog:
    """Appends one line per file to a log file in the destination folder."""

    def __init__(self, dest_root):
        self.path = dest_root / f"{LOG_PREFIX}{time.strftime('%Y-%m-%d_%H-%M-%S')}.txt"
        self.fh = open(self.path, "a", encoding="utf-8")

    def write(self, status, rel, size=0, seconds=0.0, note=""):
        speed = f"{size / seconds / 1e6:6.1f} MB/s" if seconds > 0 and size else " " * 11
        line = f"{time.strftime('%H:%M:%S')}  {status:<8} {rel:<40} {size / 1e6:9.2f} MB  {speed}  {note}"
        self.fh.write(line.rstrip() + "\n")
        self.fh.flush()

    def close(self):
        self.fh.close()


# --------------------------------------------------------------------------- #
# Worker threads
# --------------------------------------------------------------------------- #

def scan_worker(out_q, stop_event):
    """Streams results to the UI as they are read:
    scan_device -> (scan_folder_start, scan_files*, scan_folder_end)* -> scan_done | scan_fail
    Each file is sent as (file name, thumbnail key, size, day 'YYYY-MM-DD' or '', time or 0)."""
    pythoncom.CoInitialize()
    try:
        shell = get_shell()
        name, root = find_photo_root(shell)
        if name is None:
            out_q.put(("scan_fail", "No iPhone found. Plug it in with a data cable and unlock it."))
            return
        if root is None:
            out_q.put(("scan_fail", f"Found {name} but can't see its storage. "
                                    "Unlock the iPhone and tap 'Trust' on it, then try again."))
            return
        folder_items = sorted((i for i in root.Items() if i.IsFolder), key=lambda i: str(i.Name))
        if not folder_items:
            out_q.put(("scan_fail", f"Found {name} but no photo folders. Keep it unlocked and try again."))
            return
        out_q.put(("scan_device", name, len(folder_items)))

        for idx, folder in enumerate(folder_items, 1):
            if stop_event.is_set():
                out_q.put(("scan_done", True))
                return
            folder_name = str(folder.Name)
            out_q.put(("scan_folder_start", idx, folder_name))
            batch = []
            for f in folder.GetFolder.Items():
                if stop_event.is_set():
                    break
                if f.IsFolder:
                    continue
                ts = item_mtime(f)
                batch.append((item_filename(f), item_id(f), item_size(f), local_day(ts), int(ts or 0)))
                if len(batch) >= SCAN_BATCH:
                    out_q.put(("scan_files", folder_name, batch))
                    batch = []
            if batch:
                out_q.put(("scan_files", folder_name, batch))
            if stop_event.is_set():
                break  # partly read folder: no scan_folder_end, the UI drops it
            out_q.put(("scan_folder_end", folder_name))
        out_q.put(("scan_done", stop_event.is_set()))
    except Exception as e:
        out_q.put(("scan_fail", f"Error while scanning: {e}"))
    finally:
        pythoncom.CoUninitialize()


def device_reachable():
    try:
        _, root = find_photo_root(get_shell())
        return root is not None
    except Exception:
        return False


def copy_worker(out_q, stop_event, selection, dest_root, rename_folders, convert, skip_existing,
                day_folders=True):
    """selection: {device folder name: set of file names to import}.
    Files go to <month>/<YYYY-MM-DD>/ when day_folders is on, else to <month>/."""
    pythoncom.CoInitialize()
    copied = skipped = failed = converted = 0
    log = None
    try:
        shell = get_shell()
        _, root = find_photo_root(shell)
        if root is None:
            out_q.put(("log", "Lost connection to the iPhone. Unlock it and try again."))
            return

        out_q.put(("phase", "Checking what's already in the destination..."))
        index = index_destination(dest_root) if skip_existing else {}

        # Job list first, so progress has totals (files and bytes still to copy)
        jobs, folder_files = [], []
        for folder in root.Items():
            wanted = selection.get(str(folder.Name)) if folder.IsFolder else None
            if wanted:
                for f in folder.GetFolder.Items():
                    if not f.IsFolder:
                        job = (str(folder.Name), f, item_filename(f), item_size(f))
                        folder_files.append(job)
                        if job[2] in wanted:
                            jobs.append(job)
        todo_bytes = sum(size for _, _, name, size in jobs if not is_imported(index, name, size))
        out_q.put(("total", len(jobs), todo_bytes))

        dest_root.mkdir(parents=True, exist_ok=True)
        log = ImportLog(dest_root)
        log.write("START", f"{len(jobs)} files from {len(selection)} folder(s)", todo_bytes)
        out_q.put(("log", f"Log file: {log.path}"))

        done_bytes = 0
        last_report = 0.0
        consecutive_fail = 0
        probes = pick_probes(folder_files)
        failed_names = []
        out_q.put(("phase", "Checking the iPhone connection..."))
        if not resync(probes, stop_event):
            if not stop_event.is_set():
                out_q.put(("log", "The iPhone connection isn't responding correctly. Unplug the iPhone, "
                                  "plug it back in, unlock it, click Rescan and try again.", "error"))
            return

        def on_bytes(n):
            nonlocal done_bytes, last_report
            done_bytes += n
            now = time.monotonic()
            if now - last_report > 0.15:
                last_report = now
                out_q.put(("bytes", done_bytes))

        for idx, (folder_name, f, filename, size) in enumerate(jobs, 1):
            if stop_event.is_set():
                out_q.put(("log", "Stopped."))
                log.write("STOPPED", "by user")
                break

            sub = pretty_folder_name(folder_name) if rename_folders else folder_name
            mtime = item_mtime(f)
            day = local_day(mtime) if day_folders else ""
            if day:
                sub = f"{sub}/{day}"
            rel = f"{sub}/{filename}"

            if skip_existing and is_imported(index, filename, size):
                skipped += 1
                log.write("SKIPPED", rel, size, note="already in destination")
                out_q.put(("progress", idx, copied, skipped, failed, filename))
                continue

            out_q.put(("current", filename, size))
            dest_dir = dest_root / sub
            dest_dir.mkdir(parents=True, exist_ok=True)
            part = dest_dir / (filename + PART_SUFFIX)
            start = time.monotonic()
            before = done_bytes
            try:
                retries = 0
                while True:
                    try:
                        with open(part, "wb") as out:
                            written, head = stream_copy(f, out, stop_event, on_bytes)
                        check_copy(filename, written, size, head)
                        break
                    except BadRead as e:
                        done_bytes = before
                        log.write("BADREAD", rel, note=str(e))
                        out_q.put(("phase", f"{filename}: {e}. Re-syncing with the iPhone (~10 s)..."))
                        if not resync(probes, stop_event):
                            if stop_event.is_set():
                                raise CopyStopped()
                            raise DeviceStuck() from None
                        if e.refused or retries >= FILE_RETRIES:
                            raise  # the iPhone refuses the same file every time: don't retry
                        retries += 1
                final = unique_path(dest_dir / filename)
                os.replace(part, final)
                if mtime:
                    os.utime(final, (mtime, mtime))
                index.setdefault(filename.lower(), {})[written] = str(final)
                out_q.put(("file_done", folder_name, filename, str(final)))
                copied += 1
                consecutive_fail = 0
                note = f"ok after resync + {retries} retry" if retries else ""
                if final.name != filename:
                    note = (note + f"  saved as {final.name}").strip()
                log.write("COPIED", rel, written, time.monotonic() - start, note)
                if convert and final.suffix.lower() in (".heic", ".heif"):
                    try:
                        if convert_heic(final):
                            converted += 1
                    except Exception as e:
                        out_q.put(("log", f"Could not convert {final.name}: {e}"))
                        log.write("CONVERT!", rel, note=str(e))
            except CopyStopped:
                part.unlink(missing_ok=True)
                out_q.put(("log", "Stopped."))
                log.write("STOPPED", f"by user during {rel}")
                break
            except DeviceStuck:
                part.unlink(missing_ok=True)
                failed += 1
                msg = ("The iPhone connection got stuck and couldn't be re-synced. Unplug the iPhone, "
                       "plug it back in, unlock it, click Rescan and then Import again: "
                       "files already copied will be skipped.")
                out_q.put(("log", msg, "error"))
                log.write("ABORTED", rel, note="driver out of sync, resync failed")
                break
            except Exception as e:
                part.unlink(missing_ok=True)
                done_bytes = before + size  # keep the byte progress honest
                failed += 1
                consecutive_fail += 1
                reason = getattr(e, "strerror", None) or str(e)
                failed_names.append(rel)
                out_q.put(("log", f"Failed {folder_name}/{filename}: {reason}", "error"))
                log.write("FAILED", rel, size, note=reason)
                if consecutive_fail >= 3 and not device_reachable():
                    msg = ("The iPhone stopped responding (it may have locked or disconnected). "
                           "Unlock it, keep it awake, and click Import again: "
                           "files already copied will be skipped.")
                    out_q.put(("log", msg))
                    log.write("ABORTED", "device not reachable")
                    break

            out_q.put(("progress", idx, copied, skipped, failed, filename))

        msg = f"Done. Copied {copied}, skipped {skipped} already imported, failed {failed}."
        if convert:
            msg += f" Converted {converted} HEIC to JPG."
        out_q.put(("log", msg))
        log.write("END", msg)
        if failed_names:
            out_q.put(("log", "Files the iPhone refused are usually ones it can't hand over as-is. "
                              "Try: open them in the Photos app on the iPhone (downloads iCloud originals), "
                              "or set Settings > Photos > Transfer to Mac or PC > Keep Originals, "
                              "then run the import again."))
    except Exception as e:
        out_q.put(("log", f"Error: {e}. Make sure the iPhone stays unlocked and connected.", "error"))
        if log:
            log.write("ERROR", str(e))
    finally:
        if log:
            log.close()
        pythoncom.CoUninitialize()
        out_q.put(("copy_done",))


# --------------------------------------------------------------------------- #
# Device reader: the only thread (besides an import) that reads from the iPhone.
# Thumbnails and "open a photo that's still on the phone" go through it one at a
# time, and it pauses while an import runs, so requests never overlap.
# --------------------------------------------------------------------------- #

OPEN_DIR = Path(tempfile.gettempdir()) / "gimpy_open"


def thumb_data_url(ident):
    img = shell_thumbnail(ident)
    if img is None:
        return None
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=82)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


class DeviceWorker(threading.Thread):
    def __init__(self, emit):
        super().__init__(daemon=True)
        self.emit = emit
        self.cv = threading.Condition()
        self.thumbs = OrderedDict()   # id -> raw ID list; newest request served first
        self.opens = deque()          # (id, raw, name, size)
        self.done = set()             # ids whose thumbnail was sent
        self.paused = False
        self.probes = []              # two small files, for resync after a refused open
        self.never = threading.Event()

    def want_thumbs(self, items):
        with self.cv:
            for fid, raw in items:
                if fid in self.done or not raw:
                    continue
                self.thumbs.pop(fid, None)
                self.thumbs[fid] = raw
            while len(self.thumbs) > 600:  # scrolled far away: drop the oldest requests
                self.thumbs.popitem(last=False)
            self.cv.notify()

    def want_open(self, fid, raw, name, size):
        with self.cv:
            self.opens.append((fid, raw, name, size))
            self.cv.notify()

    def reset(self):
        with self.cv:
            self.thumbs.clear()
            self.done.clear()

    def set_paused(self, paused):
        with self.cv:
            self.paused = paused
            self.cv.notify()

    def run(self):
        pythoncom.CoInitialize()
        while True:
            with self.cv:
                while self.paused or not (self.opens or self.thumbs):
                    self.cv.wait()
                if self.opens:
                    job = ("open",) + self.opens.popleft()
                else:
                    fid, raw = self.thumbs.popitem(last=True)
                    job = ("thumb", fid, raw)
            try:
                if job[0] == "thumb":
                    _, fid, raw = job
                    data = thumb_data_url(raw)
                    self.done.add(fid)
                    if data:
                        self.emit({"type": "thumb", "id": fid, "data": data})
                else:
                    self._open(*job[1:])
            except Exception as e:  # never let the reader die
                self.emit({"type": "log", "text": f"Preview error: {e}", "level": "error"})

    def _open(self, fid, raw, name, size):
        OPEN_DIR.mkdir(parents=True, exist_ok=True)
        path = OPEN_DIR / name
        if not (path.exists() and (not size or path.stat().st_size == size)):
            part = OPEN_DIR / (name + PART_SUFFIX)
            try:
                with open(part, "wb") as out:
                    written, head = stream_copy(raw, out, self.never, lambda n: None)
                check_copy(name, written, size, head)
                os.replace(part, path)
            except BadRead as e:
                part.unlink(missing_ok=True)
                self.emit({"type": "toast", "text": f"Couldn't open {name}: {e}", "level": "error"})
                resync(self.probes, self.never, rounds=2)  # leave the driver in step
                return
        os.startfile(path)
        self.emit({"type": "opened", "id": fid})


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #

__version__ = "1.1.0"
APP_ID = "Gimpy.App"
# Bundled files (ui/, assets/) sit next to this script, or in PyInstaller's unpack folder
RESOURCES = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
ICON_PATH = RESOURCES / "assets" / "icon.ico"
SETTINGS_PATH = Path(os.environ.get("APPDATA", Path.home())) / "Gimpy" / "settings.json"
DEFAULT_SETTINGS = {
    "dest": str(Path.home() / "Pictures" / "iPhone"),
    "skip_existing": True,
    "rename_folders": True,
    "day_folders": True,
    "convert_heic": False,
    "tile": 120,
}


# Where settings lived before the app was renamed Gimpy; read once if nothing newer exists
OLD_SETTINGS_PATH = SETTINGS_PATH.parent.parent / "iPhoneImporter" / "settings.json"


def load_settings():
    settings = dict(DEFAULT_SETTINGS)
    path = SETTINGS_PATH if SETTINGS_PATH.exists() or not OLD_SETTINGS_PATH.exists() else OLD_SETTINGS_PATH
    try:
        settings.update(json.loads(path.read_text(encoding="utf-8")))
        if path is OLD_SETTINGS_PATH:
            save_settings(settings)  # carry them over to the new folder
    except (OSError, ValueError):
        pass
    return settings


def save_settings(settings):
    try:
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_PATH.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    except OSError:
        pass


# --------------------------------------------------------------------------- #
# Window effects (Windows 11): system light/dark title bar + Mica backdrop. Mica is the
# calm, wallpaper-tinted window material; the page leaves the sidebar transparent so it
# shows through there, and paints the content area solid.
# --------------------------------------------------------------------------- #

class _MARGINS(ctypes.Structure):
    _fields_ = [("l", ctypes.c_int), ("r", ctypes.c_int), ("t", ctypes.c_int), ("b", ctypes.c_int)]


DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_SYSTEMBACKDROP_TYPE = 38
DWMSBT_MAINWINDOW = 2  # Mica


def system_dark():
    """True when Windows apps are set to dark mode."""
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                             r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
        return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def apply_window_effects(window, dark):
    """Returns True when the Mica backdrop is active (Windows 11 22H2+)."""
    try:
        import clr  # noqa: F401  (pythonnet, used by pywebview on Windows)
        from System import Action
        from System.Drawing import Color

        form = window.native
        hwnd = form.Handle.ToInt32()
        # Black client area = where DWM draws the backdrop; WebView2 is transparent on top
        form.Invoke(Action(lambda: setattr(form, "BackColor", Color.Black)))
        dwm = ctypes.windll.dwmapi
        value = ctypes.c_int(1 if dark else 0)
        dwm.DwmSetWindowAttribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(value), 4)
        margins = _MARGINS(-1, -1, -1, -1)
        dwm.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins))
        value = ctypes.c_int(DWMSBT_MAINWINDOW)
        hr = dwm.DwmSetWindowAttribute(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, ctypes.byref(value), 4)
        return hr == 0 and sys.getwindowsversion().build >= 22621
    except Exception:
        return False


def set_window_icon(window):
    """Use the app icon for the title bar and taskbar (pywebview's own icon option is
    ignored on Windows)."""
    try:
        import clr  # noqa: F401
        from System import Action
        from System.Drawing import Icon

        if ICON_PATH.exists():
            form = window.native
            form.Invoke(Action(lambda: setattr(form, "Icon", Icon(str(ICON_PATH)))))
    except Exception:
        pass


def set_title_bar_dark(window, dark):
    try:
        hwnd = window.native.Handle.ToInt32()
        value = ctypes.c_int(1 if dark else 0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(value), 4)
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Bridge: methods the web UI calls (window.pywebview.api.*) and the event pump
# that pushes worker results to it. Names starting with "_" are not exposed.
# --------------------------------------------------------------------------- #

class Bridge:
    def __init__(self):
        self._window = None
        self._settings = load_settings()
        self._q = queue.Queue()          # worker -> pump (tuples, from the original workers)
        self._events = queue.Queue()     # pump/threads -> UI (dicts)
        self._scan_stop = threading.Event()
        self._copy_stop = threading.Event()
        self._scanning = False
        self._copying = False
        self._files = {}                 # id -> {"folder", "name", "size", "raw"}
        self._by_key = {}                # (folder, name) -> id
        self._next_id = 1
        self._index = None
        self._index_token = 0
        self._device = DeviceWorker(self._emit)
        self._device.start()
        self._ui_ready = threading.Event()
        self._backdrop = False
        threading.Thread(target=self._pump_workers, daemon=True).start()
        threading.Thread(target=self._pump_ui, daemon=True).start()

    # ---- plumbing ----
    def _emit(self, event):
        self._events.put(event)

    def _pump_ui(self):
        """Sends events to the page in batches (one evaluate_js call per ~60 ms)."""
        self._ui_ready.wait()
        while True:
            batch = [self._events.get()]
            deadline = time.monotonic() + 0.06
            while time.monotonic() < deadline and len(batch) < 200:
                try:
                    batch.append(self._events.get(timeout=max(0.0, deadline - time.monotonic())))
                except queue.Empty:
                    break
            try:
                self._window.evaluate_js(f"window.app && app.receive({json.dumps(batch)})")
            except Exception:
                pass

    def _pump_workers(self):
        """Translates the scan/copy workers' tuples into UI events."""
        while True:
            msg = self._q.get()
            kind = msg[0]
            try:
                handler = getattr(self, "_on_" + kind)
            except AttributeError:
                continue
            handler(*msg[1:])

    # ---- worker messages ----
    def _on_scan_device(self, name, folders):
        self._emit({"type": "device", "name": name, "folders": folders})

    def _on_scan_folder_start(self, idx, folder):
        self._emit({"type": "folder_start", "folder": folder, "label": pretty_folder_name(folder), "idx": idx})

    def _on_scan_files(self, folder, batch):
        files = []
        for name, raw, size, day, ts in batch:
            fid = self._next_id
            self._next_id += 1
            self._files[fid] = {"folder": folder, "name": name, "size": size, "raw": raw}
            self._by_key[(folder, name)] = fid
            files.append({"id": fid, "name": name, "size": size, "day": day, "t": ts,
                          "imported": bool(self._index and is_imported(self._index, name, size))})
        self._emit({"type": "files", "folder": folder, "files": files})

    def _on_scan_folder_end(self, folder):
        self._emit({"type": "folder_end", "folder": folder})

    def _on_scan_done(self, stopped):
        self._scanning = False
        small = sorted((f["size"], f["raw"]) for f in self._files.values() if f["size"] >= 512 and f["raw"])
        probes, seen = [], set()
        for size, raw in small:
            if size not in seen:
                probes.append((raw, size))
                seen.add(size)
            if len(probes) == 2:
                break
        self._device.probes = probes
        self._emit({"type": "scan_done", "stopped": stopped, "total": len(self._files)})

    def _on_scan_fail(self, text):
        self._scanning = False
        self._emit({"type": "scan_fail", "text": text})

    def _on_phase(self, text):
        self._emit({"type": "phase", "text": text})

    def _on_total(self, files, total_bytes):
        self._emit({"type": "import_total", "files": files, "bytes": total_bytes})

    def _on_current(self, name, size):
        self._emit({"type": "import_current", "name": name, "size": size})

    def _on_bytes(self, done):
        self._emit({"type": "import_bytes", "done": done})

    def _on_progress(self, idx, copied, skipped, failed, _name):
        self._emit({"type": "import_progress", "idx": idx, "copied": copied, "skipped": skipped, "failed": failed})

    def _on_file_done(self, folder, name, path):
        fid = self._by_key.get((folder, name))
        if self._index is not None:
            size = self._files[fid]["size"] if fid else 0
            self._index.setdefault(name.lower(), {})[size] = path
        if fid:
            self._emit({"type": "imported", "ids": [fid], "value": True})

    def _on_log(self, text, level="info"):
        self._emit({"type": "log", "text": text, "level": level})

    def _on_copy_done(self):
        self._copying = False
        self._device.set_paused(False)
        self._emit({"type": "import_done"})
        self._reindex()

    def _on_dest_index(self, token, index):
        if token != self._index_token:
            return
        self._index = index
        imported = [fid for fid, f in self._files.items() if is_imported(index, f["name"], f["size"])]
        self._emit({"type": "index", "imported": imported})

    def _reindex(self):
        self._index_token += 1
        token, dest = self._index_token, Path(self._settings["dest"]).expanduser()

        def work():
            try:
                index = index_destination(dest)
            except Exception:
                index = {}
            self._q.put(("dest_index", token, index))

        threading.Thread(target=work, daemon=True).start()

    # ---- API for the page ----
    def ready(self):
        """Called by the page once loaded. Returns the initial state and starts a scan."""
        self._ui_ready.set()
        self._reindex()
        info = {"settings": self._settings, "backdrop": self._backdrop,
                "win32": WIN32_OK, "thumbs": THUMBS_OK, "heic": HEIC_OK}
        if WIN32_OK:
            threading.Timer(0.2, self.scan).start()
        return info

    def scan(self):
        if not WIN32_OK or self._scanning or self._copying:
            return False
        self._scanning = True
        self._scan_stop.clear()
        self._files.clear()
        self._by_key.clear()
        self._device.reset()
        self._emit({"type": "scan_start"})
        threading.Thread(target=scan_worker, args=(self._q, self._scan_stop), daemon=True).start()
        return True

    def stop(self):
        if self._scanning:
            self._scan_stop.set()
        if self._copying:
            self._copy_stop.set()

    def request_thumbs(self, ids):
        if THUMBS_OK:
            self._device.want_thumbs([(i, self._files[i]["raw"]) for i in ids if i in self._files])

    def open_photo(self, fid):
        f = self._files.get(fid)
        if not f:
            return {"ok": False}
        path = self._index and is_imported(self._index, f["name"], f["size"])
        if path and os.path.exists(path):
            os.startfile(path)
            return {"ok": True, "where": "pc"}
        if self._copying:
            return {"ok": False, "reason": "busy"}
        self._device.want_open(fid, f["raw"], f["name"], f["size"])
        return {"ok": True, "where": "phone"}

    def browse(self):
        import webview
        result = self._window.create_file_dialog(webview.FileDialog.FOLDER, directory=self._settings["dest"])
        if result:
            return self.set_dest(result[0])
        return None

    def set_dest(self, path):
        self._settings["dest"] = str(Path(path).expanduser())
        save_settings(self._settings)
        self._reindex()
        return self._settings["dest"]

    def open_dest(self):
        p = Path(self._settings["dest"]).expanduser()
        p.mkdir(parents=True, exist_ok=True)
        os.startfile(p)

    def set_option(self, key, value):
        if key in DEFAULT_SETTINGS and key != "dest":
            self._settings[key] = value
            save_settings(self._settings)

    def set_dark(self, dark):
        """The page follows the Windows light/dark setting; keep the title bar in step."""
        set_title_bar_dark(self._window, bool(dark))

    def start_import(self, ids):
        if self._scanning or self._copying or not ids:
            return False
        dest = Path(self._settings["dest"]).expanduser()
        try:
            dest.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self._emit({"type": "toast", "text": f"Can't use that folder: {e}", "level": "error"})
            return False
        selection = {}
        for fid in ids:
            f = self._files.get(fid)
            if f:
                selection.setdefault(f["folder"], set()).add(f["name"])
        self._copying = True
        self._copy_stop.clear()
        self._device.set_paused(True)
        self._emit({"type": "import_start", "count": len(ids), "dest": str(dest)})
        s = self._settings
        threading.Thread(target=copy_worker, daemon=True,
                         args=(self._q, self._copy_stop, selection, dest, s["rename_folders"],
                               s["convert_heic"] and HEIC_OK, s["skip_existing"], s["day_folders"])).start()
        return True


def initial_window_rect(width=1280, height=820, margin=24):
    """Window size and position that fit inside the work area (the screen minus the
    taskbar), in the logical pixels pywebview uses. None for position: let Windows choose."""
    try:
        rect = wintypes.RECT()
        ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(rect), 0)  # SPI_GETWORKAREA
        scale = 96 / (ctypes.windll.user32.GetDpiForSystem() or 96)
        left, top = rect.left * scale, rect.top * scale
        avail_w = (rect.right - rect.left) * scale - 2 * margin
        avail_h = (rect.bottom - rect.top) * scale - 2 * margin
        w, h = int(max(900, min(width, avail_w))), int(max(600, min(height, avail_h)))
        x = int(left + max(0, ((rect.right - rect.left) * scale - w) / 2))
        y = int(top + max(0, ((rect.bottom - rect.top) * scale - h) / 2))
        return w, h, x, y
    except Exception:
        return width, height, None, None


def main():
    import shutil
    import webview

    # Own taskbar identity, so Windows shows our icon rather than python.exe's
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:
        pass

    bridge = Bridge()
    ui = RESOURCES / "ui" / "index.html"
    dark = system_dark()
    w, h, x, y = initial_window_rect()
    window = webview.create_window(
        "Gimpy", url=str(ui), js_api=bridge,
        width=w, height=h, x=x, y=y, min_size=(900, 600),
        transparent=True, background_color="#000000",
    )
    bridge._window = window

    def on_start():
        time.sleep(0.3)  # let the native form exist
        set_window_icon(window)
        bridge._backdrop = apply_window_effects(window, dark)
        bridge._emit({"type": "backdrop", "value": bridge._backdrop})

    # Private mode: a fresh browser profile on a random local port each run. The page keeps
    # nothing in browser storage, and a persistent profile on pywebview's fixed port served
    # a cached copy of an older version's page after an update.
    shutil.rmtree(SETTINGS_PATH.parent / "webview", ignore_errors=True)  # that old cache
    webview.start(on_start, private_mode=True)


if __name__ == "__main__":
    main()
