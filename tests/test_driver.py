"""Driver installation: nothing but the exact official file may ever be started."""
import hashlib
import http.server
import os
import shutil
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ps5joystick.core import driver as D  # noqa: E402

BODY = os.urandom(300_000)


class Files(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == "/ok" else 404)
        self.end_headers()
        if self.path == "/ok":
            self.wfile.write(BODY)

    def log_message(self, *a):
        pass


class DriverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Files)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.seen, self.ran = [], []

    def install(self, sha=None, size=None, path="/ok", code=D.RESTART, there=True, beside=None, cancel=None):
        real_dl, real_ok = D.download, D.genuine
        size = len(BODY) if size is None else size
        sha = sha or hashlib.sha256(BODY).hexdigest()

        def run(p, args):
            with open(p, "rb") as f:
                self.ran.append((f.read(), args))
            with self.assertRaises(OSError):
                open(p, "r+b")                     # locked while the installer runs
            with self.assertRaises(OSError):
                os.replace(p, p + "x")
            return code
        with mock.patch.object(D, "download", lambda p, pr, c, *_: real_dl(p, pr, c, self.url + path, size)), \
                mock.patch.object(D, "genuine", lambda f, *_: real_ok(f, size, sha)), \
                mock.patch.object(D, "run_and_wait", run), mock.patch.object(D, "installed", lambda: there), \
                mock.patch.object(D, "beside_program", lambda *_: beside), \
                mock.patch.object(D, "unsupported", lambda: ""), \
                mock.patch.object(D.tempfile, "mkdtemp", lambda prefix: os.makedirs(self.dir + "/t") or self.dir + "/t"):
            D.install(lambda t, p: self.seen.append((t, p)), cancel or threading.Event())

    def test_good_file_is_installed_and_removed(self):
        self.install()
        self.assertEqual(self.ran, [(BODY, D.ARGS)])
        self.assertEqual([p for t, p in self.seen if t == "Скачиваю драйвер"][-1], 100)
        self.assertEqual(os.listdir(self.dir), [])

    def test_wrong_files_never_run(self):
        for kw in ({"sha": "0" * 64}, {"size": len(BODY) + 1}, {"size": len(BODY) - 1}, {"path": "/404"}):
            with self.assertRaises(D.DriverError, msg=str(kw)):
                self.install(**kw)
        self.assertEqual(self.ran, [])
        self.assertEqual(os.listdir(self.dir), [])

    def test_cancel(self):
        c = threading.Event()
        c.set()
        with self.assertRaises(D.Cancelled):
            self.install(cancel=c)
        self.assertEqual(self.ran, [])

    def test_installer_failure_is_reported(self):
        for kw in ({"code": 5}, {"there": False}):
            with self.assertRaises(D.DriverError):
                self.install(**kw)

    def test_file_beside_the_program(self):
        good, bad = os.path.join(self.dir, "good.exe"), os.path.join(self.dir, "bad.exe")
        with open(good, "wb") as f:
            f.write(BODY)
        with open(bad, "wb") as f:
            f.write(b"x" * len(BODY))
        self.install(beside=good, path="/404")     # no download at all
        self.install(beside=bad)                   # ignored, the official one is taken
        self.assertEqual([b for b, _ in self.ran], [BODY, BODY])
        self.assertTrue(os.path.exists(good))

    def test_really_runs_a_locked_program(self):
        exe = os.path.join(self.dir, "cmd.exe")
        shutil.copy(os.path.join(os.environ["SystemRoot"], "System32", "cmd.exe"), exe)
        with D.open_locked(exe):
            self.assertEqual(D.run_and_wait(exe, "/c exit 7", verb="open"), 7)

    def test_pinned_file(self):
        self.assertTrue(D.URL.startswith("https://github.com/vadimgrn/usbip-win2/releases/download/"))
        self.assertEqual((len(D.SHA256), D.VERSION in D.URL), (64, True))


class CardTests(unittest.TestCase):
    def test_card(self):
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from ps5joystick.app.demo import FakeBridge
        from ps5joystick.app.pages.home import HomePage
        from ps5joystick.app.settings_store import SettingsStore
        from ps5joystick.app.viewmodel import ViewModel
        vm = ViewModel(FakeBridge(), SettingsStore(persist=False))
        with mock.patch.object(D, "installed", lambda: True):
            self.assertIsNone(HomePage(vm).driver_card)
        with mock.patch.object(D, "installed", lambda: False), mock.patch.object(D, "unsupported", lambda: ""):
            page = HomePage(vm)
        card = page.driver_card
        with mock.patch.object(vm, "install_driver") as go:
            card.go.click()
        go.assert_called_once()
        vm.driverProgress.emit("Скачиваю драйвер", 40)
        self.assertEqual((card.bar.value(), card.go.isEnabled(), card.stop.isHidden()), (40, False, False))
        with mock.patch.object(vm, "cancel_driver") as no:
            card.stop.click()
            card.stop.click()
        no.assert_called_once()
        vm.driverProgress.emit("Устанавливаю", -1)
        self.assertTrue(card.stop.isHidden())
        vm.driverDone.emit(False, "нет")
        self.assertTrue(card.go.isEnabled())
        self.assertFalse(page._driver)
        vm.driverDone.emit(True, "да")
        self.assertTrue(card.go.isHidden() and page._driver)
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
