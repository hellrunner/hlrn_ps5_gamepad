"""Installs the usbip-win2 driver: official file -> size and SHA-256 check -> its own installer, after the UAC prompt.

Only the exact file named below is ever started. It stays open without write sharing from the check until the installer
ends, so it cannot be swapped in between.
"""
import ctypes
import hashlib
import msvcrt
import os
import platform
import shutil
import sys
import tempfile
import threading
import urllib.request
from ctypes import wintypes
from typing import BinaryIO, Callable, Optional

from . import usbip_server
from .log import get_logger

log = get_logger("driver")

VERSION = "0.9.8.1"
FILE = f"USBip-{VERSION}-x64.exe"
PAGE = f"https://github.com/vadimgrn/usbip-win2/releases/tag/v.{VERSION}"
LICENSE = f"https://github.com/vadimgrn/usbip-win2/blob/v.{VERSION}/LICENSE.txt"
URL = f"https://github.com/vadimgrn/usbip-win2/releases/download/v.{VERSION}/{FILE}"
SIZE = 26083632
SHA256 = "38cad6d4432b52d5bb9409d9ad03b72fdffc4ada4cd3a48fbeca1a2752a8518a"
MIN_BUILD = 18362            # Windows 10 1903, as the installer asks
RESTART = 3010               # our choice of exit code for "installed, wants a restart"

# Driver and command line only: no extra GUI, SDK, debug files or desktop icon. /SILENT still shows a progress window.
ARGS = ('/SILENT /SP- /SUPPRESSMSGBOXES /NORESTART /RESTARTEXITCODE=%d /COMPONENTS="main,client" /TASKS="vcredist"'
        % RESTART)

Progress = Callable[[str, int], None]      # (text, percent or -1 while unknown)


class DriverError(Exception):
    """Message for the user, in Russian."""


class Cancelled(DriverError):
    pass


def installed() -> bool:
    return usbip_server.installed()


def unsupported() -> str:
    """Why the driver cannot be installed here ("" = it can)."""
    arch = (os.environ.get("PROCESSOR_ARCHITEW6432") or platform.machine()).upper()
    if arch != "AMD64":
        return "Автоматически ставится только на обычные 64-битные компьютеры (x64). Открой страницу драйвера."
    if sys.getwindowsversion().build < MIN_BUILD:
        return "Драйверу нужна Windows 10 версии 1903 или новее."
    return ""


# ---------------------------------------------------------------- file
def download(path: str, progress: Progress, cancel: threading.Event, url: str = URL, size: int = SIZE) -> None:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "hlrn_ps5_gamepad"}),
                                    timeout=20) as r, open(path, "wb") as f:
            done = 0
            while chunk := r.read(1 << 16):
                if cancel.is_set():
                    raise Cancelled("Отменено.")
                done += len(chunk)
                if done > size:
                    raise DriverError("Скачался не тот файл. Ничего не установлено.")
                f.write(chunk)
                progress("Скачиваю драйвер", done * 100 // size)
    except OSError as e:
        log.warning("Скачивание драйвера: %s", e)
        raise DriverError("Не удалось скачать драйвер. Проверь интернет и попробуй ещё раз.") from e


def reachable() -> bool:
    try:
        with urllib.request.urlopen(urllib.request.Request(URL, method="HEAD"), timeout=20) as r:
            return int(r.headers["Content-Length"]) == SIZE
    except (OSError, TypeError, ValueError):
        return False


def open_locked(path: str) -> BinaryIO:
    """Open for reading so that nobody can change, replace or delete the file while it is open."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                wintypes.DWORD, wintypes.HANDLE]
    h = k32.CreateFileW(path, 0x80000000, 0x1, None, 3, 0x80, None)   # GENERIC_READ, share read, OPEN_EXISTING
    if h == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return os.fdopen(msvcrt.open_osfhandle(h, os.O_RDONLY), "rb")


def genuine(f: BinaryIO, size: int = SIZE, sha256: str = SHA256) -> bool:
    f.seek(0, 2)
    if f.tell() != size:
        return False
    f.seek(0)
    return hashlib.file_digest(f, "sha256").hexdigest() == sha256


def beside_program() -> Optional[str]:
    """The installer put next to our exe (a folder handed to a friend): then no download is needed."""
    path = os.path.join(os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False)
                                                        else sys.argv[0])), FILE)
    return path if os.path.isfile(path) else None


# ---------------------------------------------------------------- run
class _ExecInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG), ("hwnd", wintypes.HWND),
                ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
                ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
                ("dwHotKey", wintypes.DWORD), ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]


def run_and_wait(path: str, args: str, verb: str = "runas") -> int:
    """Start a program (by default after the UAC prompt) and return its exit code."""
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell.ShellExecuteExW.argtypes = [ctypes.POINTER(_ExecInfo)]
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    info = _ExecInfo(cbSize=ctypes.sizeof(_ExecInfo), fMask=0x40 | 0x100, lpVerb=verb, lpFile=path, lpParameters=args,
                     lpDirectory=os.path.dirname(path), nShow=1)     # NOCLOSEPROCESS | NOASYNC
    if not shell.ShellExecuteExW(ctypes.byref(info)):
        err = ctypes.get_last_error()
        if err == 1223:
            raise Cancelled("Windows не получила разрешения, драйвер не установлен.")
        raise DriverError(f"Не удалось запустить установку (ошибка {err}).")
    try:
        k32.WaitForSingleObject(info.hProcess, 0xFFFFFFFF)
        code = wintypes.DWORD()
        k32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
        return code.value
    finally:
        k32.CloseHandle(info.hProcess)


def install(progress: Progress, cancel: threading.Event) -> None:
    """Whole thing, blocking. DriverError / Cancelled carry the text for the user."""
    why = unsupported()
    if why:
        raise DriverError(why)
    folder = tempfile.mkdtemp(prefix="hlrn_driver_")
    try:
        path = beside_program()
        if path:
            with open_locked(path) as f:
                if not genuine(f):
                    path = None      # another version or a damaged file: take the official one
        if not path:
            path = os.path.join(folder, FILE)
            download(path, progress, cancel)
        with open_locked(path) as f:
            progress("Проверяю файл", -1)
            if not genuine(f):
                raise DriverError("Файл драйвера повреждён или подменён. Ничего не установлено.")
            if cancel.is_set():
                raise Cancelled("Отменено.")
            progress("Устанавливаю. Разреши изменения в окне Windows", -1)
            code = run_and_wait(path, ARGS)
        log.info("Установщик драйвера: код %d", code)
        if code not in (0, RESTART) or not installed():
            raise DriverError(f"Установка не закончилась (код {code}). Попробуй поставить вручную со страницы драйвера.")
    except OSError as e:
        log.error("Установка драйвера: %s", e)
        raise DriverError("Не удалось прочитать файл драйвера. Возможно, его заблокировал антивирус.") from e
    finally:
        shutil.rmtree(folder, ignore_errors=True)
