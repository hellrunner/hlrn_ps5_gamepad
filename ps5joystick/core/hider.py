"""Hides the Bluetooth DualSense from games with the HidHide driver, so they see only the virtual wired one.

HidHide keeps its lists after a restart, and they may hold the user's own entries. So only what we add is ever removed:
it is written down in a small file first, and anything left over from a crash is undone at the next start.
"""
import ctypes
import json
import os
import threading
import time
import winreg
from ctypes import wintypes as wt
from pathlib import Path
from typing import List, Optional

from . import winhid as w
from .log import get_logger

log = get_logger("hider")

CONTROL = r"\\.\HidHide"
SERVICE = r"SYSTEM\CurrentControlSet\Services\HidHide"


def _ioctl(function: int) -> int:
    return (32769 << 16) | (1 << 14) | (function << 2)     # CTL_CODE(32769, function, METHOD_BUFFERED, FILE_READ_DATA)


GET_APPS, SET_APPS, GET_DEVICES, SET_DEVICES, GET_ACTIVE, SET_ACTIVE, GET_INVERSE = (_ioctl(2048 + i) for i in range(7))

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateFileW.restype = ctypes.c_void_p
_k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.c_void_p]
_k32.CloseHandle.argtypes = [ctypes.c_void_p]
_k32.DeviceIoControl.argtypes = [ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, wt.DWORD,
                                 ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
_k32.GetCurrentProcess.restype = ctypes.c_void_p
_k32.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]


class HiderError(Exception):
    """Message for the user, in Russian."""


# ---------------------------------------------------------------- driver
class HidHide:
    """One short session with the driver. It lets in one program at a time, so never keep it open."""

    def __enter__(self):
        for _ in range(20):
            self.h = _k32.CreateFileW(CONTROL, 0x80000000, 7, None, 3, 0x80, None)
            if not w.is_invalid(self.h):
                return self
            err = ctypes.get_last_error()
            if err != 5:              # 5 = its own settings window is open or another program is talking to it
                raise ctypes.WinError(err)
            time.sleep(0.05)
        raise HiderError("HidHide занят другой программой. Закрой окно HidHide и попробуй ещё раз.")

    def __exit__(self, *a):
        _k32.CloseHandle(self.h)

    def _call(self, code: int, data: bytes = b"", room: int = 0) -> tuple:
        out, n = ctypes.create_string_buffer(room or 1), wt.DWORD()
        if not _k32.DeviceIoControl(self.h, code, data or None, len(data), out if room else None, room,
                                    ctypes.byref(n), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return out.raw[:min(n.value, room)], n.value

    def get_flag(self, code: int) -> bool:
        return self._call(code, room=1)[0] != b"\0"

    def set_flag(self, code: int, on: bool):
        self._call(code, b"\1" if on else b"\0")

    def get_list(self, code: int) -> List[str]:
        need = self._call(code)[1]
        raw = self._call(code, room=need)[0] if need else b""
        return [s for s in raw.decode("utf-16-le").split("\0") if s]

    def set_list(self, code: int, items: List[str]):
        self._call(code, ("\0".join(items) + "\0\0").encode("utf-16-le") if items else b"")


def installed() -> bool:
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, SERVICE))
        return True
    except OSError:
        return False


# ---------------------------------------------------------------- names
def instance_id(path: str) -> str:
    r"""\\?\hid#vid_054c&pid_0ce6#7&1&0&0000#{guid} -> HID\VID_054C&PID_0CE6\7&1&0&0000"""
    return "\\".join(path[4:].split("#")[:3]).upper()


def this_program() -> str:
    r"""Path of our own exe the way the driver sees it (\Device\HarddiskVolume3\...)."""
    buf = ctypes.create_unicode_buffer(32768)
    n = wt.DWORD(len(buf))
    if not _k32.QueryFullProcessImageNameW(_k32.GetCurrentProcess(), 1, buf, ctypes.byref(n)):
        raise ctypes.WinError(ctypes.get_last_error())
    return buf.value


def can_open(path: str) -> bool:
    h = w.open_path(path, 0, w.FILE_SHARE_RW)
    w.close_handle(h)
    return h is not None


class _PropKey(ctypes.Structure):
    _fields_ = [("fmtid", w.GUID), ("pid", wt.ULONG)]


def filtered(device: str) -> bool:
    """Is HidHide in this device's driver stack? A device plugged in before the installation has to reconnect first."""
    return "hidhide" in driver_stack(device).lower()


def driver_stack(device: str) -> str:
    cm = ctypes.WinDLL("cfgmgr32")
    node = wt.DWORD()
    if cm.CM_Locate_DevNodeW(ctypes.byref(node), ctypes.c_wchar_p(device), 0):
        return ""
    key = _PropKey(w.GUID(0x540B947E, 0x8B40, 0x45BC, (ctypes.c_ubyte * 8)(0xA8, 0xA2, 0x6A, 0x0B, 0x89, 0x4C, 0xBD, 0xA2)),
                   14)     # DEVPKEY_Device_Stack
    kind, size = wt.ULONG(), wt.ULONG(8192)
    buf = ctypes.create_string_buffer(size.value)
    if cm.CM_Get_DevNode_PropertyW(node, ctypes.byref(key), ctypes.byref(kind), buf, ctypes.byref(size), 0):
        return ""
    return buf.raw[:size.value].decode("utf-16-le", "ignore").replace("\0", " ").strip()


# ---------------------------------------------------------------- what we do with it
def _has(items: List[str], one: str) -> bool:
    return one.lower() in (x.lower() for x in items)


def _without(items: List[str], gone: List[str]) -> List[str]:
    return [x for x in items if not _has(gone, x)]


class Hider:
    def __init__(self, record: Optional[Path] = None, driver=HidHide):
        self.record = record or Path(os.environ.get("APPDATA") or Path.home()) / "DS5Bridge" / "hidden.json"
        self._driver = driver
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            d = json.loads(self.record.read_text(encoding="utf-8"))
            return {"devices": [str(x) for x in d["devices"]], "apps": [str(x) for x in d["apps"]],
                    "active": bool(d["active"])}
        except (OSError, ValueError, KeyError, TypeError):
            return {"devices": [], "apps": [], "active": False}

    def _save(self, mine: dict):
        self.record.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.record.with_suffix(".tmp")
        tmp.write_text(json.dumps(mine, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.record)

    def hide(self, path: str) -> str:
        """Hide this device from everybody but us. Returns "" or what is still missing. HiderError: nothing is hidden."""
        device, app = instance_id(path), this_program()
        with self._lock:
            try:
                with self._driver() as d:
                    mine = self._load()
                    apps, devices = d.get_list(GET_APPS), d.get_list(GET_DEVICES)
                    if d.get_flag(GET_INVERSE):      # there the list means "these may NOT look"
                        if _has(apps, app):
                            raise HiderError("В HidHide включён обратный список, и программа в нём. Убери её оттуда.")
                    elif not _has(apps, app):
                        mine["apps"].append(app)
                        self._save(mine)
                        d.set_list(SET_APPS, apps + [app])
                    if not _has(devices, device):
                        mine["devices"].append(device)
                        self._save(mine)
                        d.set_list(SET_DEVICES, devices + [device])
                    if not d.get_flag(GET_ACTIVE):
                        mine["active"] = True
                        self._save(mine)
                        d.set_flag(SET_ACTIVE, True)
                blind = not can_open(path)
            except OSError as e:
                log.warning("HidHide не отвечает: %s", e)
                self._restore()
                raise HiderError("HidHide установлен, но ещё не работает. Перезагрузи компьютер.") from e
            if blind:       # the driver met our process before it was there itself: it would hide the pad from us too
                self._restore()
                raise HiderError("HidHide начнёт работать после перезапуска программы.")
        if not filtered(device):
            log.info("Bluetooth-геймпад спрячется после переподключения")
            return "Спрячется, когда геймпад переподключится: выключи его и включи снова."
        log.info("Bluetooth-геймпад спрятан от игр")
        return ""

    def restore(self) -> bool:
        """Undo everything of ours. False = did not work, it stays written down for the next time."""
        with self._lock:
            return self._restore()

    def _restore(self) -> bool:
        if not self.record.exists():
            return True
        mine = self._load()
        try:
            with self._driver() as d:
                devices = d.get_list(GET_DEVICES)
                left = _without(devices, mine["devices"])
                if left != devices:
                    d.set_list(SET_DEVICES, left)
                apps = d.get_list(GET_APPS)
                if _without(apps, mine["apps"]) != apps:
                    d.set_list(SET_APPS, _without(apps, mine["apps"]))
                if mine["active"] and not left:      # somebody else's devices stay hidden
                    d.set_flag(SET_ACTIVE, False)
        except (OSError, HiderError) as e:
            if installed():
                log.warning("Не удалось вернуть Bluetooth-геймпад: %s", e)
                return False
        self.record.unlink(missing_ok=True)
        log.info("Bluetooth-геймпад снова виден всем")
        return True
