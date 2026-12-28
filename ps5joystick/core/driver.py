"""Installs the usbip-win2 and HidHide drivers: official file -> size and SHA-256 check -> its own installer, after the UAC prompt.

Only the exact file named below is ever started. It stays open without write sharing from the check until the installer
ends, so it cannot be swapped in between.
"""
import base64
import contextlib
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
import zlib
from ctypes import wintypes
from typing import BinaryIO, Callable, Optional

from . import hider, usbip_server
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

# Second, optional driver: hides the Bluetooth pad from games (hider.py). Its installer restarts Windows by itself unless
# told not to, hence both /norestart and REBOOT. Its last step, registering an updater of its own, often hangs for good, so
# the official package is unpacked, checked and installed by Windows Installer without that step: HIDE_MST is a transform
# that only deletes RegisterUpdater and DeregisterUpdater from InstallExecuteSequence.
HIDE_VERSION = "1.5.230"
HIDE_FILE = f"HidHide_{HIDE_VERSION}_x64.exe"
HIDE_PAGE = f"https://github.com/nefarius/HidHide/releases/tag/v{HIDE_VERSION}.0"
HIDE_LICENSE = f"https://github.com/nefarius/HidHide/blob/v{HIDE_VERSION}.0/LICENSE"
HIDE_URL = f"https://github.com/nefarius/HidHide/releases/download/v{HIDE_VERSION}.0/{HIDE_FILE}"
HIDE_SIZE = 8078016
HIDE_SHA256 = "f4bbbcb82e6258641b887c74bc81c4c5f66e4aa811808dfc304347687b7605f6"
HIDE_MSI = os.path.join("4F26DAF", "HidHide.msi")
HIDE_TREE = "66ced26b5a298f96215b8cf03275ccfa63baf51267a4b898c9dc4419f7d96f46"      # see tree_hash
HIDE_ARGS = "/qn /norestart REBOOT=ReallySuppress"
HIDE_MST = zlib.decompress(base64.b64decode(
    "eNrtnE9rE0EYxt9NU61aNFUQLCIjSBVs4u5220QibZNslvagYmtvXtZm26zERDcbWpFiUTx5EsSrCh4ED/77AuIXsHhTVCr05s2D4MHE2d1JG4"
    "vUpPQSfX6bN7Mz8848u7N7mXeGXXrbs/zoRe8XWscwhala66ZtIi81mE+EKCTy1VqtVi+ugbaCAAAAAAAAAAD8F/zkc8BqgwEAAAAAAAAAAODf"
    "Y4JK/HCJUZaKPHXoWkvxg/3Uubrm7+0HuBnp9stfB9VGo+/S5zvv8vc/SR38fLQjKBsdm9C/Z1cyz5LJdJ8RTx9Ma0Ze70s3q99LIcnTDou9B8"
    "208a6zi+r6IyNz2YJ+afilfmKs9fhJhOt3iH0Qzep7vt3r9ZMr2SOb1G98ns22YyLtpEmq0GV+mP6zH+dvwQx/Ixy/xCWbnxc36OcYH81W9b3x"
    "ckNbF8PazP1vJdCHPvShD33oQx/60Ic+9KHfDvqNa/9hfz5I/p7/7WKOvIPbTm67xJwVewQAAAAAAAAAAID2Q7cca9Yuu5YzdSVn8mTi9+zf4g"
    "crYaIekmjP2pcBWkQSK/Kbo1rz4hOhP/a6fPvBtx9n85Gnd7vo+NFX72VepnPX3aJ+XigvijXph9y8GMhzEQf5KGIhnrMX+7jA0708zfN0n9de"
    "CuIki1IQK7knBfGSJ1KgoYX8zyTQqVCg443VIX/PBNF4seyahYLp2qUi003XvGiWLQrqvb7G7Bz/WX7+MLcz1ozp2JUymyzNuHOmY/GTQsVrXW"
    "ZWbCpGou2Btb4tp5+dnhzvb+ze9znH7XzeLjO77shywoVNl4quycuZm7dYoTRrTzOzmPPrmWNdrdiOlWNuqd6Uiev09Ue9vxtfO1OPP0jr70Ns"
    "9/D1vTGaH9KSijwwsFHZLW7XZSUrp9KqEtWVTCaqqWktelI3jGhCM4ysZqhDespYUGKDMXVATrbonUioaiYTl6NZNTUY1TLpeDRhKBrPxhVZUQ"
    "bllKIvBO/GG4lW7wEAAAAAAAAA2pFf2PCSpw=="))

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


def beside_program(file: str = FILE) -> Optional[str]:
    """The installer put next to our exe (a folder handed to a friend): then no download is needed."""
    path = os.path.join(os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False)
                                                        else sys.argv[0])), file)
    return path if os.path.isfile(path) else None


# ---------------------------------------------------------------- run
class _ExecInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG), ("hwnd", wintypes.HWND),
                ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
                ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
                ("dwHotKey", wintypes.DWORD), ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]


def run_and_wait(path: str, args: str, verb: str = "runas", timeout: Optional[int] = None) -> int:
    """Start a program (by default after the UAC prompt) and return its exit code. timeout in seconds, None = forever."""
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
        if k32.WaitForSingleObject(info.hProcess, 0xFFFFFFFF if timeout is None else timeout * 1000):
            raise DriverError("Установка не отвечает. Перезагрузи компьютер и попробуй ещё раз.")
        code = wintypes.DWORD()
        k32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
        return code.value
    finally:
        k32.CloseHandle(info.hProcess)


def install(progress: Progress, cancel: threading.Event) -> None:
    """usbip-win2, blocking. DriverError / Cancelled carry the text for the user."""
    _install(progress, cancel, FILE, URL, SIZE, SHA256, installed, lambda path, folder: run_and_wait(path, ARGS))


def install_hider(progress: Progress, cancel: threading.Event) -> None:
    """HidHide, the same way."""
    _install(progress, cancel, HIDE_FILE, HIDE_URL, HIDE_SIZE, HIDE_SHA256, hider.installed, _run_hider)


@contextlib.contextmanager
def _locked_tree(root: str):
    """Every file below root, opened so that nobody can change it: {relative name: file}."""
    files = {}
    try:
        for d, _, names in os.walk(root):
            for n in names:
                p = os.path.join(d, n)
                files[os.path.relpath(p, root).replace("\\", "/").lower()] = open_locked(p)
        yield files
    finally:
        for f in files.values():
            f.close()


def tree_hash(files: dict) -> str:
    h = hashlib.sha256()
    for name in sorted(files):
        files[name].seek(0)
        h.update(name.encode() + b"\0" + hashlib.file_digest(files[name], "sha256").digest())
    return h.hexdigest()


def _run_hider(path: str, folder: str) -> int:
    root, mst = os.path.join(folder, "package"), os.path.join(folder, "no_updater.mst")
    os.mkdir(root)
    run_and_wait(path, f'/extract:"{root}"', "open", 60)      # as the user, installs nothing
    with open(mst, "wb") as f:
        f.write(HIDE_MST)
    with _locked_tree(root) as files, open_locked(mst) as t:
        if tree_hash(files) != HIDE_TREE or t.read() != HIDE_MST:
            raise DriverError("Файлы HidHide повреждены или подменены. Ничего не установлено.")
        msiexec = os.path.join(os.environ["SystemRoot"], "System32", "msiexec.exe")
        return run_and_wait(msiexec, f'/i "{os.path.join(root, HIDE_MSI)}" TRANSFORMS="{mst}" {HIDE_ARGS}', "runas", 180)


def _install(progress: Progress, cancel: threading.Event, file: str, url: str, size: int, sha256: str,
             done: Callable[[], bool], run: Callable[[str, str], int]) -> None:
    why = unsupported()
    if why:
        raise DriverError(why)
    folder = tempfile.mkdtemp(prefix="hlrn_driver_")
    try:
        path = beside_program(file)
        if path:
            with open_locked(path) as f:
                if not genuine(f, size, sha256):
                    path = None      # another version or a damaged file: take the official one
        if not path:
            path = os.path.join(folder, file)
            download(path, progress, cancel, url, size)
        with open_locked(path) as f:
            progress("Проверяю файл", -1)
            if not genuine(f, size, sha256):
                raise DriverError("Файл драйвера повреждён или подменён. Ничего не установлено.")
            if cancel.is_set():
                raise Cancelled("Отменено.")
            progress("Устанавливаю. Разреши изменения в окне Windows", -1)
            code = run(path, folder)
        log.info("Установщик %s: код %d", file, code)
        if code not in (0, RESTART) or not done():
            raise DriverError(f"Установка не закончилась (код {code}). Попробуй поставить вручную со страницы драйвера.")
    except OSError as e:
        log.error("Установка драйвера: %s", e)
        raise DriverError("Не удалось прочитать файл драйвера. Возможно, его заблокировал антивирус.") from e
    finally:
        shutil.rmtree(folder, ignore_errors=True)
