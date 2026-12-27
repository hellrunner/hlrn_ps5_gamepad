"""Per-game profiles: which one applies now, and what it changes. A profile only covers the lightbar and triggers."""
import ctypes
import os
from ctypes import wintypes
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ps5joystick.core.test_programs import FREE_TRAVEL, GAME, OWN_KINDS

SAME = "same"     # keep the common setting

NEW: Dict[str, Any] = {"name": "", "enabled": True, "trigger_mode": SAME, "trigger_scale": 100,
                       "trigger_l2": GAME, "trigger_r2": "pistol",   # used when trigger_mode is "own"
                       "lightbar_mode": SAME, "lightbar_color": [214, 40, 40]}

# Windows' own programs and shells are never games.
NOT_GAMES = {"explorer.exe", "applicationframehost.exe", "textinputhost.exe", "systemsettings.exe", "taskmgr.exe",
             "searchhost.exe", "startmenuexperiencehost.exe", "shellexperiencehost.exe", "lockapp.exe", "smooth.exe",
             "python.exe", "pythonw.exe", "hlrn_ps5_gamepad.exe", "hlrn_autostart.exe"}


def clean(raw: Any) -> Dict[str, Dict[str, Any]]:
    """Profiles from the settings file with anything broken dropped or replaced by the default."""
    out: Dict[str, Dict[str, Any]] = {}
    if not isinstance(raw, dict):
        return out
    for exe, p in raw.items():
        if not isinstance(exe, str) or not isinstance(p, dict):
            continue
        q = {k: p[k] if type(p.get(k)) is type(v) else v for k, v in NEW.items()}
        q["name"] = q["name"] or os.path.splitext(exe)[0]
        if q["trigger_mode"] not in (SAME, "game", "off", "own"):
            q["trigger_mode"] = SAME
        for k in ("trigger_l2", "trigger_r2"):
            if q[k] not in (GAME, FREE_TRAVEL) + OWN_KINDS:
                q[k] = NEW[k]
        if q["lightbar_mode"] not in (SAME, "game", "color", "battery"):
            q["lightbar_mode"] = SAME
        q["trigger_scale"] = max(0, min(150, q["trigger_scale"]))
        c = q["lightbar_color"]
        ok = len(c) == 3 and all(type(v) is int and 0 <= v <= 255 for v in c)
        q["lightbar_color"] = list(c if ok else NEW["lightbar_color"])
        out[exe.lower()] = q
    return out


def overrides(p: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The common settings a profile replaces."""
    out: Dict[str, Any] = {}
    if not p:
        return out
    if p["trigger_mode"] != SAME:
        out["trigger_mode"] = p["trigger_mode"]
        out["trigger_scale"] = p["trigger_scale"]
        if p["trigger_mode"] == "own":
            out["own_effects"] = (p["trigger_l2"], p["trigger_r2"])
    if p["lightbar_mode"] != SAME:
        out["lightbar_mode"] = p["lightbar_mode"]
        out["lightbar_color"] = p["lightbar_color"]
    return out


def pick(profiles: Dict[str, Dict[str, Any]], running: Iterable[str], front: Optional[str],
         current: Optional[str]) -> Optional[str]:
    """The profile to use: the game in front, else the one already on while it still runs, else any running one."""
    on = {exe for exe, p in profiles.items() if p["enabled"]}
    live = on & set(running)
    if front in live:
        return front
    if current in live:
        return current
    return min(live) if live else None


# ---------------------------------------------------------------- Windows
class _Entry(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("pid", wintypes.DWORD),
                ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                ("parent", wintypes.DWORD), ("prio", wintypes.LONG), ("flags", wintypes.DWORD),
                ("exe", wintypes.WCHAR * 260)]


_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_u32 = ctypes.WinDLL("user32", use_last_error=True)
_k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
_k32.Process32FirstW.argtypes = _k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Entry)]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_u32.GetForegroundWindow.restype = wintypes.HWND
_u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_u32.IsWindowVisible.argtypes = [wintypes.HWND]
_u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_u32.EnumWindows.argtypes = [_EnumProc, wintypes.LPARAM]


def processes() -> Dict[int, str]:
    """pid -> exe name in lower case. Reads the system list only, does not open the processes."""
    out: Dict[int, str] = {}
    snap = _k32.CreateToolhelp32Snapshot(0x2, 0)
    if snap in (None, wintypes.HANDLE(-1).value):
        return out
    try:
        e = _Entry()
        e.dwSize = ctypes.sizeof(e)
        ok = _k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            out[e.pid] = e.exe.lower()
            ok = _k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        _k32.CloseHandle(snap)
    return out


def _pid(hwnd) -> int:
    pid = wintypes.DWORD()
    _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def scan() -> Tuple[set, Optional[str]]:
    """(names of running programs, name of the program in front)."""
    procs = processes()
    return set(procs.values()), procs.get(_pid(_u32.GetForegroundWindow()))


def open_programs() -> List[Tuple[str, str]]:
    """(exe, window title) of programs with a visible window, for the "add a game" list."""
    procs, found = processes(), {}

    def each(hwnd, _):
        if _u32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(200)
            _u32.GetWindowTextW(hwnd, buf, 200)
            exe = procs.get(_pid(hwnd))
            if buf.value.strip() and exe and exe not in NOT_GAMES:
                found.setdefault(exe, buf.value.strip())
        return True
    _u32.EnumWindows(_EnumProc(each), 0)
    return sorted(found.items(), key=lambda x: x[1].lower())
