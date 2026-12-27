import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from ps5joystick.app import profiles as P  # noqa: E402
from ps5joystick.app.demo import FakeBridge  # noqa: E402
from ps5joystick.app.settings_store import SettingsStore  # noqa: E402
from ps5joystick.app.viewmodel import ViewModel  # noqa: E402

app = QApplication.instance() or QApplication([])


def prof(**kw):
    return dict(P.NEW, name="G", **kw)


class Rules(unittest.TestCase):
    def test_clean_repairs_broken_settings(self):
        c = P.clean({"Game.EXE": {"trigger_scale": 900, "trigger_mode": "zzz", "lightbar_color": [1, 2]}, "x": 5, 7: {}})
        self.assertEqual(list(c), ["game.exe"])
        g = c["game.exe"]
        self.assertEqual((g["name"], g["trigger_scale"], g["trigger_mode"], g["lightbar_color"], g["enabled"]),
                         ("Game", 150, "same", [214, 40, 40], True))
        self.assertEqual(P.clean(None), {})
        self.assertEqual(P.clean({"a.exe": {"trigger_scale": True}})["a.exe"]["trigger_scale"], 100)

    def test_clean_own_effects(self):
        g = P.clean({"a.exe": {"trigger_mode": "own", "trigger_l2": "zzz", "trigger_r2": "bow"}})["a.exe"]
        self.assertEqual((g["trigger_mode"], g["trigger_l2"], g["trigger_r2"]), ("own", "game", "bow"))

    def test_pick(self):
        ps = {"a.exe": prof(), "b.exe": prof(), "off.exe": prof(enabled=False)}
        self.assertIsNone(P.pick(ps, {"x.exe", "off.exe"}, "off.exe", None))
        self.assertEqual(P.pick(ps, {"a.exe", "b.exe"}, "b.exe", "a.exe"), "b.exe")
        self.assertEqual(P.pick(ps, {"a.exe", "b.exe"}, "chrome.exe", "b.exe"), "b.exe")   # alt-tab keeps it
        self.assertEqual(P.pick(ps, {"a.exe"}, None, "b.exe"), "a.exe")
        self.assertIsNone(P.pick(ps, set(), None, "a.exe"))

    def test_overrides(self):
        self.assertEqual(P.overrides(None), {})
        self.assertEqual(P.overrides(prof()), {})
        self.assertEqual(P.overrides(prof(trigger_mode="off")), {"trigger_mode": "off", "trigger_scale": 100})

    def test_scan_sees_this_process(self):
        t = time.perf_counter()
        running, _ = P.scan()
        self.assertLess(time.perf_counter() - t, 0.2)
        self.assertIn(os.path.basename(sys.executable).lower(), running)


class InApp(unittest.TestCase):
    def setUp(self):
        self.store = SettingsStore(persist=False)
        self.store.data["profiles"] = {}
        self.vm = ViewModel(FakeBridge(), self.store)
        self.running = (set(), None)
        self._scan, P.scan = P.scan, lambda: self.running

    def tearDown(self):
        P.scan = self._scan

    def test_game_start_and_exit(self):
        vm, names = self.vm, []
        vm.profileChanged.connect(names.append)
        self.store.set("lightbar_mode", "color")
        self.store.set("lightbar_color", [1, 2, 3])
        vm.add_profile("Game.exe", "Game")
        vm.set_profile("game.exe", "lightbar_mode", "color")
        vm.set_profile("game.exe", "lightbar_color", [9, 8, 7])
        vm.set_profile("game.exe", "trigger_mode", "off")
        self.assertEqual(vm.bridge.override[:2], ((1, 2, 3), False))
        self.running = ({"game.exe"}, "game.exe")
        vm.check_profile()
        self.assertEqual(vm.bridge.override[:2], ((9, 8, 7), True))
        self.running = (set(), None)
        vm.check_profile()
        self.assertEqual(vm.bridge.override[:2], ((1, 2, 3), False))
        self.assertEqual(names, ["Game", ""])
        self.assertEqual(self.store.get("lightbar_color"), [1, 2, 3])

    def test_own_effects_follow_the_game(self):
        vm = self.vm
        vm.add_profile("game.exe", "Game")
        vm.set_profile("game.exe", "trigger_mode", "own")
        vm.set_profile("game.exe", "trigger_l2", "bow")
        vm.set_profile("game.exe", "trigger_scale", 80)
        self.assertEqual(vm.bridge.own[:2], ("game", "game"))
        self.running = ({"game.exe"}, "game.exe")
        vm.check_profile()
        self.assertEqual(vm.bridge.own, ("bow", "pistol", 0.8))
        self.assertFalse(vm.bridge.override[1])
        self.running = (set(), None)
        vm.check_profile()
        self.assertEqual(vm.bridge.own[:2], ("game", "game"))
        self.assertTrue(vm.try_profile("game.exe"))
        self.assertEqual(vm.test_status().label, "Свои эффекты")
        vm.stop_tests()

    def test_remove_and_disable_while_active(self):
        vm = self.vm
        self.running = ({"game.exe"}, "game.exe")
        vm.add_profile("game.exe", "Game")
        vm.set_profile("game.exe", "trigger_mode", "off")
        self.assertTrue(vm.bridge.override[1])
        vm.set_profile("game.exe", "enabled", False)
        self.assertFalse(vm.bridge.override[1])
        vm.set_profile("game.exe", "enabled", True)
        self.assertTrue(vm.bridge.override[1])
        vm.remove_profile("game.exe")
        self.assertFalse(vm.bridge.override[1])
        self.assertEqual((vm.profile_name(), self.store.get("profiles")), ("", {}))

    def test_page_adds_and_removes_cards(self):
        from ps5joystick.app.window import MainWindow
        w = MainWindow(self.vm)
        page = w.pages[5]
        self.running = ({"game.exe"}, "game.exe")
        self.vm.add_profile("game.exe", "Game")
        self.assertEqual(list(page.cards), ["game.exe"])
        self.assertFalse(w.strip.isHidden())
        self.vm.remove_profile("game.exe")
        self.assertEqual(page.cards, {})
        self.assertTrue(w.strip.isHidden())

    def test_trigger_page_checks(self):
        from ps5joystick.app.pages.triggers import CHECKS, TriggersPage
        page = TriggersPage(self.vm)
        for kind in CHECKS:
            page.buttons[kind].click()
            st = self.vm.test_status()
            self.assertEqual(st.kind, kind)
            self.assertEqual(st.duration, 8.0 if kind in ("pistol", "machinegun") else 5.0)
            self.assertEqual([k for k, b in page.buttons.items() if b.property("playing")], [kind])
        page.stop_btn.click()
        self.assertIsNone(self.vm.test_status())
        self.assertFalse(page.stop_btn.isEnabled())


if __name__ == "__main__":
    unittest.main()
