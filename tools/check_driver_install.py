"""Real check on a throw-away computer (GitHub runner): install the driver the way the program does, then plug the virtual
DualSense in and look for it in Windows. Do not run it at home: it reinstalls the driver.

    python tools/check_driver_install.py --yes
"""
import os
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ps5joystick.core import driver, usbip_server  # noqa: E402
from ps5joystick.core.log import setup_logging  # noqa: E402

FIND = ("Get-PnpDevice -PresentOnly | Where-Object InstanceId -like '*VID_054C&PID_0CE6*' | "
        "ForEach-Object { $_.InstanceId + ' ' + $_.Status }")


def main() -> int:
    if "--yes" not in sys.argv:
        print(__doc__)
        return 2
    setup_logging()
    if driver.installed():
        print("driver is already here, nothing to check")
        return 2
    last = [None]

    def progress(text, pct):
        if text != last[0]:
            last[0] = text
            print(f"[{time.strftime('%X')}] {text}", flush=True)
    t = time.monotonic()
    driver.install(progress, threading.Event())
    print(f"INSTALLED in {time.monotonic() - t:.0f} s, without a restart", flush=True)
    srv = usbip_server.VirtualDualSense(lambda d: None, lambda r: None, lambda d: False)
    srv.start()
    usbip_server.attach()
    found = ""
    for _ in range(20):
        found = subprocess.run(["powershell", "-NoProfile", "-Command", FIND], capture_output=True, text=True).stdout.strip()
        if found:
            break
        time.sleep(1)
    print("ATTACHED:", srv.attached, "\nWINDOWS SEES:\n" + (found or "nothing"), flush=True)
    usbip_server.detach_own()
    srv.stop()
    return 0 if found else 1


if __name__ == "__main__":
    sys.exit(main())
