"""CLI entry: python run_bridge.py [-v] [--no-attach]   (Ctrl+C stops cleanly)."""
import argparse
import sys
import threading

from ps5joystick.core.bridge import Bridge
from ps5joystick.core.log import LOG_FILE, setup_logging


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="DualSense Bluetooth -> virtual wired DualSense (USB/IP)")
    ap.add_argument("-v", "--verbose", action="store_true", help="debug log")
    ap.add_argument("--no-attach", action="store_true", help="do not call usbip.exe attach automatically")
    args = ap.parse_args(argv)

    log = setup_logging(args.verbose)
    log.info("Лог: %s", LOG_FILE)
    bridge = Bridge(auto_attach=not args.no_attach)
    try:
        bridge.start()
    except OSError as e:
        log.error("Не удалось запустить USB/IP сервер (порт 3240 занят? мост уже запущен?): %s", e)
        return 1
    try:
        threading.Event().wait()  # sleep until Ctrl+C
    except KeyboardInterrupt:
        pass
    finally:
        bridge.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
