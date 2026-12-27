"""Own trigger effects of a profile: what reaches the controller while the game and tests write too."""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ps5joystick.core import reports as R  # noqa: E402
from ps5joystick.core import test_programs as P  # noqa: E402
from ps5joystick.core.bridge import Bridge  # noqa: E402

OFF = bytes(R.OFF)
GAME = bytes(R.RIGID).ljust(11, b"\0")
GAME_REPORT = bytes([0x02, 0x0C | 0x03, 0x04, 50, 60]) + bytes(6) + GAME * 2 + bytes(12) + bytes([1, 2, 3])


class FakeBT:
    def __init__(self):
        self.sent = []

    def send_output(self, rep):
        self.sent.append(bytes(rep))
        return True

    def last(self, side):
        flag, at = (0x04, 11) if side == "r2" else (0x08, 22)
        return next((r[at:at + 11] for r in reversed(self.sent) if r[1] & flag), None)


def until(cond, limit=1.5):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


class Programs(unittest.TestCase):
    def test_every_kind_on_every_side(self):
        for kind in P.OWN_KINDS + ("off",):
            p = P.own_program(kind, "game", lambda: (255, 255)).fn(0.0)
            self.assertEqual((p.touched(), len(p.l2)), (frozenset({"l2"}), 11))
            self.assertEqual(P.own_program("game", kind, lambda: (255, 255)).fn(0.0).r2, p.l2)
        with self.assertRaises(KeyError):
            P.own_program("rainbow", "game", None)

    def test_strength(self):
        for kind in ("bow", "machine", "gas", "tight", "click", "jam", "trigvib"):
            full, half, none = (P.own_program("game", kind, None, s).fn(0.0).r2 for s in (1.0, 0.5, 0.0))
            self.assertEqual(full, P.TRIGGER_EFFECTS[kind])
            self.assertNotEqual(half, full, kind)
            self.assertEqual((half[0], none), (full[0], OFF), kind)

    def test_triggers_are_independent(self):
        pos = [255, 0]
        fn = P.own_program("pistol", "pistol", lambda: tuple(pos)).fn
        self.assertEqual((fn(0.0).l2, fn(0.0).r2), (P.PISTOL_KICK, OFF))
        pos[1] = 255
        self.assertEqual((fn(0.5).l2, fn(0.5).r2), (OFF, P.PISTOL_KICK))


class InBridge(unittest.TestCase):
    def setUp(self):
        self.b = Bridge(auto_attach=False)
        self.b._bt = self.bt = FakeBT()
        self.b._running = True

    def tearDown(self):
        self.b.own_engine.stop(restore=False)
        self.b.engine.stop(restore=False)

    def test_game_cannot_overwrite_and_gets_it_back(self):
        self.b.set_own_effects("game", "gas")
        self.assertTrue(until(lambda: self.bt.last("r2") == P.TRIGGER_EFFECTS["gas"]))
        self.b._on_game_output(GAME_REPORT)
        out = self.bt.sent[-1] if self.bt.sent[-1][1] & 0x03 else self.bt.sent[-2]
        self.assertEqual(out[3:5], bytes([50, 60]))           # the game's vibration and light still pass
        self.assertEqual(out[45:48], bytes([1, 2, 3]))
        self.assertEqual((self.bt.last("l2"), self.bt.last("r2")), (GAME, P.TRIGGER_EFFECTS["gas"]))
        self.b.set_own_effects()
        self.assertEqual(self.bt.last("r2"), GAME)
        n = len(self.bt.sent)
        time.sleep(0.35)
        self.assertEqual(len(self.bt.sent), n)                # nothing keeps running

    def test_no_game_effect_means_free_afterwards(self):
        self.b.set_own_effects("tight", "tight")
        self.assertTrue(until(lambda: self.bt.last("l2") == P.TRIGGER_EFFECTS["tight"]))
        self.b.set_own_effects()
        self.assertEqual((self.bt.last("l2"), self.bt.last("r2")), (OFF, OFF))

    def test_test_goes_first_then_effect_returns(self):
        self.b.set_own_effects("game", "gas")
        self.b._on_game_output(GAME_REPORT)
        self.b.run_test("jam", "both", 30)
        self.assertTrue(until(lambda: self.bt.last("r2") == P.TRIGGER_EFFECTS["jam"]))
        time.sleep(0.3)
        self.assertNotIn(P.TRIGGER_EFFECTS["gas"], [r[11:22] for r in self.bt.sent[-3:] if r[1] & 0x04])
        self.b.stop_tests()
        self.assertTrue(until(lambda: self.bt.last("r2") == P.TRIGGER_EFFECTS["gas"]))
        self.assertEqual(self.bt.last("l2"), GAME)

    def test_colour_override_does_not_bring_the_game_effect(self):
        self.b.set_own_effects("game", "gas")
        self.b._on_game_output(GAME_REPORT)
        self.bt.sent.clear()
        self.b.set_override(lightbar_rgb=(9, 9, 9), trigger_scale=0.5)
        self.assertNotIn(GAME[0], [r[11] for r in self.bt.sent if r[1] & 0x04])

    def test_survives_reconnect_and_pause(self):
        self.b.set_own_effects("game", "gas")
        self.b._bt = None
        time.sleep(0.3)
        self.b._bt = bt = FakeBT()
        self.assertTrue(until(lambda: bt.last("r2") == P.TRIGGER_EFFECTS["gas"]))
        self.b.own_engine.stop(restore=False)
        self.b._running = False
        self.b.set_own_effects("game", "bow")                 # changed while paused: starts with the bridge
        self.assertFalse(self.b.own_engine.is_active())
        self.b._start_own()
        self.assertTrue(until(lambda: bt.last("r2") == P.TRIGGER_EFFECTS["bow"]))

    def test_no_deadlock_when_everything_changes_at_once(self):
        import threading
        stop = time.monotonic() + 1.0

        def loop(fn):
            while time.monotonic() < stop:
                fn()
        kinds = iter(["gas", "pistol", "bow", "game"] * 100000)
        jobs = [lambda: self.b.set_own_effects("tight", next(kinds)), lambda: self.b.run_test("jam", "both", 0.01),
                self.b.stop_tests, lambda: self.b._on_game_output(GAME_REPORT)]
        ts = [threading.Thread(target=loop, args=(j,), daemon=True) for j in jobs]
        [t.start() for t in ts]
        [t.join(5) for t in ts]
        self.assertFalse(any(t.is_alive() for t in ts))


if __name__ == "__main__":
    unittest.main()
