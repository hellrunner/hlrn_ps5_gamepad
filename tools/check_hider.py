"""Real check on a throw-away computer (GitHub runner), after check_driver_install.py. Do not run it at home.

    python tools/check_hider.py --install    installs HidHide the way the program does; Windows must not restart
    python tools/check_hider.py --check      virtual pad in: hidden from another program, not from us, then back
"""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ps5joystick.core import driver, hider, usbip_server, winhid  # noqa: E402
from ps5joystick.core.log import setup_logging  # noqa: E402

LOOK = """import ctypes, sys
k = ctypes.WinDLL('kernel32', use_last_error=True); k.CreateFileW.restype = ctypes.c_void_p
h = k.CreateFileW(ctypes.c_wchar_p(sys.argv[1]), 0, 3, None, 3, 0, None)
print('denied %d' % ctypes.get_last_error() if h in (None, ctypes.c_void_p(-1).value) else 'open')"""


def lists():
    with hider.HidHide() as d:
        return d.get_list(hider.GET_APPS), d.get_list(hider.GET_DEVICES), d.get_flag(hider.GET_ACTIVE)


def check() -> int:
    other = os.path.join(os.path.dirname(sys.executable), "other_program.exe")
    shutil.copy(sys.executable, other)

    def look():
        return subprocess.run([other, "-c", LOOK, path], capture_output=True, text=True).stdout.strip()
    srv = usbip_server.VirtualDualSense(lambda d: None, lambda r: None, lambda d: False)
    srv.start()
    usbip_server.attach()
    path = None
    for _ in range(30):
        path = next((p for p in winhid.list_hid_paths() if "vid_054c&pid_0ce6" in p.lower()), None)
        if path:
            break
        time.sleep(1)
    print("PAD:", path and hider.instance_id(path), "| us:", hider.this_program(), flush=True)
    ok = False
    if path:
        before = lists()
        h = hider.Hider(Path(tempfile.mkdtemp()) / "hidden.json")
        a = look()
        note = h.hide(path)
        b, us = look(), hider.can_open(path)
        print("LISTS:", before, "->", lists(), "| note:", repr(note))
        h.restore()
        c, after = look(), lists()
        print(f"OTHER PROGRAM: before={a} hidden={b} after={c} | we see it: {us} | lists back: {after == before}", flush=True)
        ok = (a, b, us, c, after) == ("open", "denied 5", True, "open", before) and not note
    usbip_server.detach_own()
    srv.stop()
    return 0 if ok else 1


def main() -> int:
    setup_logging()
    if "--check" in sys.argv:
        return check()
    if "--install" not in sys.argv:
        print(__doc__)
        return 2
    t = time.monotonic()
    driver.install_hider(lambda text, pct: None, threading.Event())
    print(f"INSTALLED in {time.monotonic() - t:.0f} s: {hider.installed()}", flush=True)
    time.sleep(20)      # a restart nobody asked for would show up here
    return 0


if __name__ == "__main__":
    sys.exit(main())
