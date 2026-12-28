"""hlrn_ps5_gamepad app entry: QApplication, single-instance guard, tray + window, owns the Bridge."""
import argparse
import os
import sys
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

SCREENSHOT_PAGES = ["home", "lightbar", "triggers", "tests", "sticks", "profiles", "settings"]  # = window page order


def _single_instance(name: str):
    """Returns (server, None) if we are the first instance, else (None, True) after pinging the first one."""
    sock = QLocalSocket()
    sock.connectToServer(name)
    if sock.waitForConnected(300):
        sock.write(b"show")
        sock.waitForBytesWritten(300)
        sock.disconnectFromServer()
        return None, True
    QLocalServer.removeServer(name)  # stale socket from a crash
    server = QLocalServer()
    server.listen(name)
    return server, False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="hlrn_ps5_gamepad")
    ap.add_argument("--demo", action="store_true", help="fake animated device, real bridge is NOT started")
    ap.add_argument("--hidden", action="store_true", help="start minimised to tray")
    ap.add_argument("--screenshot", metavar="DIR", help=argparse.SUPPRESS)
    ap.add_argument("--check-download", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.check_download:      # build check: can this exe reach the driver's page over HTTPS? Nothing is saved
        from ps5joystick.core import driver
        return 0 if driver.reachable() else 1
    demo = args.demo or bool(args.screenshot)

    if sys.stdout is None:  # pythonw
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")

    app = QApplication(sys.argv[:1])
    app.setApplicationName("hlrn_ps5_gamepad")
    app.setQuitOnLastWindowClosed(False)

    server, already = _single_instance("DS5Bridge-demo" if demo else "DS5Bridge-single")
    if already:
        return 0

    from . import theme
    from .settings_store import SettingsStore
    from .tray import Tray
    from .viewmodel import ViewModel
    from .window import MainWindow

    theme.install(app)

    if demo:
        from .demo import FakeBridge
        bridge = FakeBridge()
        store = SettingsStore(persist=False)
        store.data["profiles"] = {
            "eldenring.exe": {"name": "Elden Ring", "trigger_mode": "own", "trigger_scale": 80,
                              "trigger_l2": "bow", "trigger_r2": "pistol",
                              "lightbar_mode": "color", "lightbar_color": [214, 160, 40]},
            "cyberpunk2077.exe": {"name": "Cyberpunk 2077", "trigger_mode": "same", "lightbar_mode": "battery"},
        }
    else:
        from ps5joystick.core.bridge import Bridge
        from ps5joystick.core.log import LOG_FILE, setup_logging
        setup_logging().info("Приложение запущено, лог: %s", LOG_FILE)
        store = SettingsStore()
        bridge = Bridge(game_haptics=bool(store.get("game_haptics")))
        bridge.hider.restore()       # left hidden by a crash

    vm = ViewModel(bridge, store, demo=demo)
    window = MainWindow(vm)

    def quit_app():
        window.quitting = True
        vm.shutdown()
        tray.hide()
        app.quit()

    tray = Tray(vm, window, quit_app)
    if server is not None:
        server.newConnection.connect(lambda: (server.nextPendingConnection(), window.bring_up()))

    app.commitDataRequest.connect(lambda _: bridge.release_hidden())   # Windows shuts down: leave nothing hidden
    err = vm.start()
    if err:
        tray.tray.showMessage("hlrn_ps5_gamepad", f"Мост не запустился: {err}\nВозможно, он уже работает.",
                              QSystemTrayIcon.Critical, 10000)

    if args.screenshot:
        window.show()
        if hasattr(window.vm.bridge, "run_test"):
            window.vm.bridge.run_test("heartbeat", "both", 5.0)  # so the Tests page shows a running test
        QTimer.singleShot(2500, lambda: _screenshots(app, window, Path(args.screenshot), quit_app))
    elif not args.hidden or not QSystemTrayIcon.isSystemTrayAvailable():
        window.show()

    return app.exec()


def _screenshots(app, window, out: Path, quit_cb):
    out.mkdir(parents=True, exist_ok=True)
    if not os.environ.get("HLRN_SHOT_NORMAL"):
        window.resize(980, 1350)  # tall, so scrolling pages are captured whole
    for idx, name in enumerate(SCREENSHOT_PAGES):
        window.show_page(idx)
        app.processEvents()
        window.vm.updated.emit(window.vm.snap)
        app.processEvents()
        window.grab().save(str(out / f"{name}.png"))
    quit_cb()


if __name__ == "__main__":
    sys.exit(main())
