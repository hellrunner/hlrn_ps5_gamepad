"""Hiding the Bluetooth pad: only our own entries are ever removed, and nothing stays hidden by accident."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ps5joystick.core import driver, hider as H  # noqa: E402

PAD = r"\\?\hid#{00001124-0000-1000-8000-00805f9b34fb}_vid&0002054c_pid&0ce6#8&1a2b&0&0000#{4d1e55b2-f16f-11cf-88cb-001111000030}"
PAD_ID = r"HID\{00001124-0000-1000-8000-00805F9B34FB}_VID&0002054C_PID&0CE6\8&1A2B&0&0000"
ME = r"\Device\HarddiskVolume3\me.exe"


class FakeDriver:
    def __init__(self, apps=(), devices=(), active=False, inverse=False, fail=()):
        self.data = {H.GET_APPS: list(apps), H.GET_DEVICES: list(devices), H.GET_ACTIVE: active, H.GET_INVERSE: inverse}
        self.fail = fail

    def __call__(self):
        return self

    def __enter__(self):
        if "open" in self.fail:
            raise OSError("no driver")
        return self

    def __exit__(self, *a):
        pass

    def get_list(self, code):
        return list(self.data[code])

    get_flag = lambda self, code: self.data[code]  # noqa: E731

    def set_list(self, code, items):
        if code in self.fail:
            raise OSError("refused")
        self.data[{H.SET_APPS: H.GET_APPS, H.SET_DEVICES: H.GET_DEVICES}[code]] = list(items)

    def set_flag(self, code, on):
        self.data[H.GET_ACTIVE] = on

    @property
    def now(self):
        return tuple(self.data.values())


class HiderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.rec = Path(self.tmp.name) / "a" / "hidden.json"
        self.visible, self.in_stack = True, True
        for name, f in (("this_program", lambda: ME), ("can_open", lambda p: self.visible),
                        ("filtered", lambda d: self.in_stack), ("installed", lambda: True)):
            p = mock.patch.object(H, name, f)
            p.start()
            self.addCleanup(p.stop)

    def test_names(self):
        self.assertEqual(H.instance_id(PAD), PAD_ID)

    def test_driver_stack_is_read(self):
        from ps5joystick.core import winhid
        paths = winhid.list_hid_paths()
        if not paths:
            self.skipTest("no HID device here")
        self.assertTrue(any("\\driver\\" in H.driver_stack(H.instance_id(p)).lower() for p in paths))

    def test_hide_and_back(self):
        d = FakeDriver()
        h = H.Hider(self.rec, d)
        self.assertEqual(h.hide(PAD), "")
        self.assertEqual(h.hide(PAD), "")       # twice is fine
        self.assertEqual(d.now, ([ME], [PAD_ID], True, False))
        self.assertTrue(h.restore())
        self.assertEqual((d.now, self.rec.exists()), (([], [], False, False), False))

    def test_other_entries_stay(self):
        d = FakeDriver(["other"], ["X"], True)
        h = H.Hider(self.rec, d)
        h.hide(PAD)
        h.restore()
        self.assertEqual(d.now, (["other"], ["X"], True, False))
        d = FakeDriver([ME.upper()], [PAD_ID.lower()], True)      # set up by the user: not ours to remove
        h = H.Hider(self.rec, d)
        h.hide(PAD)
        h.restore()
        self.assertEqual(d.now, ([ME.upper()], [PAD_ID.lower()], True, False))

    def test_devices_added_later_keep_the_driver_on(self):
        d = FakeDriver()
        h = H.Hider(self.rec, d)
        h.hide(PAD)
        d.data[H.GET_DEVICES].append("X")
        h.restore()
        self.assertEqual(d.now, ([], ["X"], True, False))

    def test_never_blind(self):
        d, self.visible = FakeDriver(), False
        with self.assertRaises(H.HiderError):
            H.Hider(self.rec, d).hide(PAD)
        self.assertEqual((d.now, self.rec.exists()), (([], [], False, False), False))

    def test_half_done_is_undone(self):
        d = FakeDriver(fail=(H.SET_DEVICES,))
        with self.assertRaises(H.HiderError):
            H.Hider(self.rec, d).hide(PAD)
        self.assertEqual(d.now, ([], [], False, False))

    def test_crash_is_cleaned_by_the_next_start(self):
        d = FakeDriver()
        H.Hider(self.rec, d).hide(PAD)
        d.fail = ("open",)
        self.assertFalse(H.Hider(self.rec, d).restore())      # still written down
        d.fail = ()
        self.assertTrue(H.Hider(self.rec, d).restore())
        self.assertEqual(d.now, ([], [], False, False))

    def test_inverse_list(self):
        d = FakeDriver(inverse=True)
        H.Hider(self.rec, d).hide(PAD)
        self.assertEqual(d.now[0], [])          # there the list means "may not look"
        with self.assertRaises(H.HiderError):
            H.Hider(self.rec, FakeDriver([ME], inverse=True)).hide(PAD)

    def test_reconnect_note_and_no_driver(self):
        self.in_stack = False
        self.assertIn("переподключится", H.Hider(self.rec, FakeDriver()).hide(PAD))
        with self.assertRaises(H.HiderError):
            H.Hider(self.rec, FakeDriver(fail=("open",))).hide(PAD)


class BridgeTests(unittest.TestCase):
    def test_status(self):
        from ps5joystick.core.bridge import Bridge
        h = mock.Mock()
        h.hide.return_value = ""
        b = Bridge(hider=h)
        b.release_hidden()
        h.restore.assert_not_called()           # never used: leave the driver alone
        b.set_hide_bt(True)
        self.assertEqual(b.hide_status[0], "wait")
        h.hide.assert_not_called()
        b._bt = mock.Mock(path=PAD)
        b._hide_now()
        self.assertEqual(b.hide_status[0], "on")
        b._bt = None
        b._hide_now()
        self.assertEqual(b.hide_status[0], "on")
        b.set_hide_bt(False)
        h.restore.assert_called_once()
        self.assertEqual(b.hide_status, ("off", ""))
        h.hide.side_effect = H.HiderError("нет")
        b._bt = mock.Mock(path=PAD)
        b.set_hide_bt(True)
        self.assertEqual(b.hide_status, ("error", "нет"))


class InstallTests(unittest.TestCase):
    def test_no_restart_and_pinned(self):
        self.assertIn("/norestart", driver.HIDE_ARGS)
        self.assertIn("REBOOT=ReallySuppress", driver.HIDE_ARGS)       # its own default restarts Windows
        self.assertTrue(driver.HIDE_URL.startswith("https://github.com/nefarius/HidHide/releases/download/"))
        with mock.patch.object(driver, "_install") as i:
            driver.install_hider(None, None)
        self.assertEqual(i.call_args.args[2:6], (driver.HIDE_FILE, driver.HIDE_URL, driver.HIDE_SIZE, driver.HIDE_SHA256))

    def run_hider(self, change=lambda root: None):
        """The unpacking step is played by us: a small package whose hash is the expected one."""
        ran = []
        with tempfile.TemporaryDirectory() as folder:
            def fill(root):
                os.makedirs(os.path.join(root, "4F26DAF", "x64"))
                for name in (driver.HIDE_MSI, os.path.join("4F26DAF", "x64", "a.sys")):
                    Path(root, name).write_bytes(name.encode())

            def run(path, args, verb="runas", timeout=None):
                ran.append((os.path.basename(path), args, verb))
                root = os.path.join(folder, "package")
                if verb == "open":
                    fill(root)
                    change(root)
                else:
                    for f in (driver.HIDE_MSI, os.path.join("4F26DAF", "x64", "a.sys")):
                        with self.assertRaises(OSError):
                            open(os.path.join(root, f), "r+b")          # locked while Windows installs it
                    with self.assertRaises(OSError):
                        open(os.path.join(folder, "no_updater.mst"), "r+b")
                return 0
            with tempfile.TemporaryDirectory() as good:
                fill(good)
                with driver._locked_tree(good) as files:
                    want = driver.tree_hash(files)
            with mock.patch.object(driver, "run_and_wait", run), mock.patch.object(driver, "HIDE_TREE", want):
                try:
                    code = driver._run_hider("setup.exe", folder)
                except driver.DriverError:
                    code = None
        return code, ran

    def test_package_is_checked_and_locked(self):
        code, ran = self.run_hider()
        self.assertEqual((code, [r[0] for r in ran], ran[1][2]), (0, ["setup.exe", "msiexec.exe"], "runas"))
        self.assertIn("TRANSFORMS=", ran[1][1])
        self.assertTrue(ran[1][1].endswith(driver.HIDE_ARGS))
        for change in (lambda r: Path(r, "4F26DAF", "x64", "a.sys").write_bytes(b"evil"),
                       lambda r: Path(r, "4F26DAF", "x64", "extra.dll").write_bytes(b""),
                       lambda r: os.remove(os.path.join(r, driver.HIDE_MSI))):
            code, ran = self.run_hider(change)
            self.assertEqual((code, len(ran)), (None, 1))               # nothing was started with admin rights

    def test_stuck_installer_does_not_hang_us(self):
        cmd = os.path.join(os.environ["SystemRoot"], "System32", "cmd.exe")
        with self.assertRaises(driver.DriverError):
            driver.run_and_wait(cmd, "/c ping -n 4 127.0.0.1 >nul", "open", 1)


class PageTests(unittest.TestCase):
    def test_card_becomes_the_switch(self):
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from ps5joystick.app import autostart
        from ps5joystick.app.demo import FakeBridge
        from ps5joystick.app.pages.settings import SettingsPage
        from ps5joystick.app.settings_store import SettingsStore
        from ps5joystick.app.viewmodel import ViewModel
        vm = ViewModel(FakeBridge(), SettingsStore(persist=False))
        with mock.patch.object(H, "installed", lambda: False), mock.patch.object(autostart, "is_enabled", lambda: False):
            page = SettingsPage(vm)
        self.assertTrue(page.hide_card.isHidden())
        with mock.patch.object(vm, "install_hider") as go:
            page.hide_install.go.click()
        go.assert_called_once()
        with mock.patch.object(vm, "set_hide_bt") as on:
            page.hide_card.box.toggled.disconnect()
            page.hide_card.box.toggled.connect(on)
            vm.hiderDone.emit(False, "нет")
            self.assertFalse(page.hide_install.isHidden())
            vm.hiderDone.emit(True, "")
        on.assert_called_once_with(True)
        self.assertTrue(page.hide_install.isHidden() and not page.hide_card.isHidden())
        vm.bridge.set_hide_bt(True)
        page.hide_card._show()
        self.assertIn("проводной", page.hide_card.status.text())
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
