import math
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ps5joystick.core import btpower  # noqa: E402
from ps5joystick.core import reports as R  # noqa: E402
from ps5joystick.core import sticks as S  # noqa: E402
from ps5joystick.core import test_programs as P  # noqa: E402
from ps5joystick.core import triggers as T  # noqa: E402
from ps5joystick.core.testengine import TestEngine, TestProgram  # noqa: E402


class TriggerEncodingTests(unittest.TestCase):
    def test_off_and_rigid(self):
        self.assertEqual(T.off(), bytes([0x05]) + bytes(10))
        self.assertEqual(T.rigid(0x20, 0xFF), bytes([0x01, 0x20, 0xFF]) + bytes(8))
        self.assertEqual(T.section(0x40, 0x90, 200), bytes([0x02, 0x40, 0x90, 200]) + bytes(7))

    def test_weapon(self):
        # zones 2 and 5 -> 0x0024, strength 8 -> 7
        self.assertEqual(T.weapon(2, 5, 8), bytes([0x25, 0x24, 0x00, 0x07]) + bytes(7))
        self.assertEqual(T.weapon(1, 5, 8), T.off())        # start out of 2..7
        self.assertEqual(T.weapon(2, 9, 8), T.off())

    def test_feedback_position(self):
        # from zone 3 to the end, strength 5 (stored 4): 7 zones x 3 bits
        e = T.feedback(3, 5)
        packed = sum(4 << (3 * i) for i in range(3, 10))
        self.assertEqual(e, bytes([0x21, 0xF8, 0x03]) + packed.to_bytes(4, "little") + bytes(4))
        self.assertEqual(T.feedback(0, 0), T.off())

    def test_feedback_zones_ramp(self):
        e = T.feedback_zones([1, 2, 3, 4, 5, 6, 7, 8, 8, 8])
        self.assertEqual(int.from_bytes(e[1:3], "little"), 0x3FF)
        packed = int.from_bytes(e[3:7], "little")
        self.assertEqual([(packed >> (3 * i)) & 7 for i in range(10)], [0, 1, 2, 3, 4, 5, 6, 7, 7, 7])

    def test_vibration(self):
        # zones 2..9, amplitude 6 (stored 5), frequency 40 at index 9
        e = T.vibration(2, 6, 40)
        packed = sum(5 << (3 * i) for i in range(2, 10))
        self.assertEqual(e, bytes([0x26, 0xFC, 0x03]) + packed.to_bytes(4, "little") + bytes([0, 0, 40, 0]))
        self.assertEqual(e[9], 40)
        self.assertEqual(T.vibration(2, 6, 0), T.off())

    def test_bow(self):
        # zones 1 and 6 -> 0x42; strength 6 -> 5, snap 8 -> 7: 5 | 7<<3 = 0x3D
        self.assertEqual(T.bow(1, 6, 6, 8), bytes([0x22, 0x42, 0x00, 0x3D]) + bytes(7))

    def test_trigger_tests_pairwise_distinct(self):
        kinds = [k for k, _ in P.TRIGGER_TESTS]
        self.assertEqual(len(kinds), 10)
        effs = [P.TRIGGER_EFFECTS[k] for k in kinds]
        self.assertEqual(len(set(effs)), len(effs))
        self.assertEqual(set(P.TRIGGER_HINTS), set(kinds))
        self.assertEqual(P.TRIGGER_EFFECTS["tight"][0], 0x21)
        self.assertEqual(P.TRIGGER_EFFECTS["jam"][1:3], bytes([0xF0, 0x03]))   # zones 4..9 only
        self.assertEqual(P.TRIGGER_EFFECTS["bow"], bytes([0x22, 0x02, 0x01, 0x0F]) + bytes(7))  # zones 1,8; 7 | 1<<3

    def test_trigvib_soft(self):
        e = P.TRIGGER_EFFECTS["trigvib"]
        self.assertEqual(e[0], 0x26)
        self.assertEqual(e[1:3], bytes([0xFF, 0x00]))      # zones 0..7 only
        self.assertEqual(e[3] & 7, 2)                      # amplitude 3 (stored 2)
        self.assertEqual(e[9], 28)

    def test_galloping(self):
        # zones 0 and 8 -> 0x0101; second foot 4 | first foot 2 << 3 = 0x14; frequency 20
        self.assertEqual(T.galloping(0, 8, 2, 4, 20), bytes([0x23, 0x01, 0x01, 0x14, 20]) + bytes(6))
        self.assertEqual(T.galloping(0, 8, 4, 2, 20), T.off())

    def test_machine(self):
        # zones 1 and 8 -> 0x0102; amp a 5 | amp b 2 << 3 = 0x15; frequency 30; period 90
        self.assertEqual(T.machine(1, 8, 5, 2, 30, 90), bytes([0x27, 0x02, 0x01, 0x15, 30, 90]) + bytes(5))

    def test_all_blocks_11_bytes(self):
        for kind, eff in P.TRIGGER_EFFECTS.items():
            self.assertEqual(len(eff), 11, kind)
            self.assertNotEqual(eff[0], 0x00, kind)
        self.assertEqual(P.TRIGGER_EFFECTS["click"], R.TEST_EFFECTS["click"])


class PatchTests(unittest.TestCase):
    def test_empty_patch_has_no_flags(self):
        r = R.build_patch_output(R.OutputPatch())
        self.assertEqual(r, bytes([0x02]) + bytes(47))

    def test_rumble(self):
        r = R.build_patch_output(R.OutputPatch(rumble=(200, 50)))
        self.assertEqual(r[1] & 0x03, 0x03)
        self.assertEqual((r[3], r[4]), (50, 200))   # [3] right/small, [4] left/large
        self.assertEqual(r[39] & 0x04, 0x04)

    def test_lights(self):
        r = R.build_patch_output(R.OutputPatch(rgb=(1, 2, 3), player_leds=0b10101, led_brightness=2, mic_led=1))
        self.assertEqual(r[2], 0x04 | 0x10 | 0x01)
        self.assertEqual(r[45:48], bytes([1, 2, 3]))
        self.assertEqual((r[44], r[43], r[9]), (0b10101, 2, 1))
        self.assertEqual(r[39] & 0x01, 0x01)

    def test_triggers(self):
        r = R.build_patch_output(R.OutputPatch(l2=T.rigid(), r2=T.off()))
        self.assertEqual(r[1], 0x0C)
        self.assertEqual(r[22:25], bytes([1, 0x20, 0xFF]))
        self.assertEqual(r[11], 0x05)

    def test_player_overrides_and_identity(self):
        rep = bytes([0x02, 0x0C, 0x04]) + bytes(45)
        self.assertIs(R.apply_output_overrides(rep, None, False, 1.0, None, None), rep)
        out = R.apply_output_overrides(rep, player_brightness=1, player_leds=0x1F)
        self.assertEqual((out[43], out[44]), (1, 0x1F))
        self.assertEqual(out[2] & 0x10, 0x10)
        self.assertEqual(out[39] & 0x01, 0x01)

    def test_input_roundtrip_and_hat(self):
        b = R.BTN_CROSS | R.BTN_L3 | R.BTN_MUTE | R.BTN_TOUCHPAD | R.BTN_PS
        i = R.parse_input(R.usb_input_from_fields(hat=1, buttons=b, l2=9))
        self.assertEqual(i.buttons, b)
        self.assertEqual(i.l2, 9)
        self.assertEqual(R.hat_directions(i.hat), (True, True, False, False))
        self.assertEqual(R.hat_directions(8), (False,) * 4)
        for mask, _ in R.BUTTON_NAMES:
            self.assertTrue(R.parse_input(R.usb_input_from_fields(buttons=mask)).pressed(mask))


class StickTests(unittest.TestCase):
    def test_disabled_is_identity(self):
        cal = S.StickCal(enabled=False, center_x=100, deadzone_pct=20, range_pct=70, radial=True)
        for x in range(256):
            for y in (0, 77, 128, 255):
                self.assertEqual(S.apply_stick(x, y, cal), (x, y))
        rep = R.usb_input_from_fields(lx=3, ly=250, rx=9, ry=200)
        self.assertIs(S.apply_input_report(rep, S.StickCal(), S.StickCal()), rep)

    def test_enabled_neutral_settings_are_identity(self):
        cal = S.StickCal(enabled=True)
        for x in range(256):
            self.assertEqual(S.apply_stick(x, 255 - x, cal), (x, 255 - x))

    def test_center_shift(self):
        cal = S.StickCal(enabled=True, center_x=120, center_y=135)
        self.assertEqual(S.apply_stick(120, 135, cal), (128, 128))
        self.assertEqual(S.apply_stick(0, 0, cal), (0, 0))
        self.assertEqual(S.apply_stick(255, 255, cal), (255, 255))

    def test_deadzone_axis_and_radial(self):
        cal = S.StickCal(enabled=True, deadzone_pct=10)
        self.assertEqual(S.apply_stick(128 + 10, 128, cal), (128, 128))    # 10/127 = 7.9% < 10%
        self.assertEqual(S.apply_stick(255, 128, cal), (255, 128))
        rad = S.StickCal(enabled=True, deadzone_pct=10, radial=True)
        self.assertEqual(S.apply_stick(128 + 8, 128 + 8, rad), (128, 128))  # r = 8.9% < 10%
        x, y = S.apply_stick(128 + 60, 128 + 60, rad)
        self.assertEqual(x, y)

    def test_range_scaling(self):
        cal = S.StickCal(enabled=True, range_pct=80)
        self.assertEqual(S.apply_stick(128 + 102, 128, cal)[0], 255)        # 80% of 127 reaches full
        self.assertEqual(S.apply_stick(255, 128, cal)[0], 255)
        self.assertEqual(S.apply_stick(0, 128, cal)[0], 0)

    def test_radial_clamp(self):
        cal = S.StickCal(enabled=True, radial=True)
        x, y = S.apply_stick(255, 255, cal)   # corner -> pushed back onto the circle
        self.assertLess(x, 255)
        self.assertAlmostEqual((x - 128) / 127, (y - 128) / 127, places=1)

    def test_center_from_samples(self):
        self.assertEqual(S.center_from_samples([(130, 126), (132, 128)]), (131, 127))
        self.assertIsNone(S.center_from_samples([]))

    def test_rest_info(self):
        info = S.rest_info([(130, 127), (131, 128), (130, 127)])
        self.assertTrue(info.resting)
        self.assertEqual(info.jitter_x, 1)
        self.assertGreater(info.offset_x, 1.5)
        self.assertFalse(S.rest_info([(10, 10), (200, 200)]).resting)
        self.assertIsNone(S.rest_info([(1, 1)]))

    def test_circle_test(self):
        c = S.CircleTest()
        for i in range(720):
            a = i / 720 * 2 * math.pi
            c.add(int(127.5 + 120 * math.cos(a)), int(127.5 + 120 * math.sin(a)))
        self.assertEqual(c.covered, S.SECTORS)
        self.assertLess(c.circularity_error_pct, 2.0)
        self.assertAlmostEqual(c.avg_radius, 120 / 127.5, delta=0.02)
        self.assertEqual((c.min_x, c.max_x), (7, 247))
        c.reset()
        self.assertEqual(c.covered, 0)
        flat = S.CircleTest()   # squashed ellipse -> larger error
        for i in range(720):
            a = i / 720 * 2 * math.pi
            flat.add(int(127.5 + 120 * math.cos(a)), int(127.5 + 70 * math.sin(a)))
        self.assertGreater(flat.circularity_error_pct, 10)


class EngineTests(unittest.TestCase):
    def make(self):
        self.sent, self.restored = [], []
        return TestEngine(lambda p: self.sent.append(p), lambda t: self.restored.append(set(t)), hz=200)

    def test_runs_then_restores_once(self):
        e = self.make()
        e.start(TestProgram("x", "X", lambda t: R.OutputPatch(rumble=(1, 1), rgb=(1, 2, 3)), duration=0.15))
        self.assertTrue(e.is_active())
        self.assertIsNotNone(e.status())
        time.sleep(0.4)
        self.assertFalse(e.is_active())
        self.assertGreater(len(self.sent), 5)
        self.assertEqual(self.restored, [{"rumble", "rgb"}])
        self.assertIsNone(e.status())

    def test_stop_is_immediate_and_restores(self):
        e = self.make()
        e.start(TestProgram("x", "X", lambda t: R.OutputPatch(l2=T.rigid()), duration=30))
        time.sleep(0.05)
        e.stop()
        n = len(self.sent)
        self.assertEqual(self.restored, [{"l2"}])
        time.sleep(0.1)
        self.assertEqual(len(self.sent), n)    # nothing sent after stop
        self.assertFalse(e.is_active())
        e.stop()                               # second stop: nothing more to restore
        self.assertEqual(len(self.restored), 1)

    def test_replace_keeps_touched(self):
        e = self.make()
        e.start(TestProgram("a", "A", lambda t: R.OutputPatch(l2=T.rigid()), duration=30))
        time.sleep(0.05)
        e.start(TestProgram("b", "B", lambda t: R.OutputPatch(rumble=(9, 9)), duration=30))
        time.sleep(0.05)
        self.assertEqual(e.status().kind, "b")
        e.stop()
        self.assertEqual(self.restored, [{"l2", "rumble"}])
        self.sent.clear()
        time.sleep(0.05)
        self.assertEqual(self.sent, [])

    def test_callback_errors_do_not_kill_engine(self):
        calls = []

        def bad(p):
            calls.append(1)
            raise OSError("boom")
        e = TestEngine(bad, lambda t: calls.append("r"), hz=200)
        e.start(TestProgram("x", "X", lambda t: R.OutputPatch(rumble=(1, 1)), duration=0.05))
        time.sleep(0.2)
        self.assertIn("r", calls)

    def test_thread_safety_many_starts(self):
        e = self.make()
        progs = [TestProgram(str(i), "t", lambda t: R.OutputPatch(rumble=(1, 1)), duration=30) for i in range(20)]
        ts = [threading.Thread(target=e.start, args=(p,)) for p in progs]
        [t.start() for t in ts]
        [t.join() for t in ts]
        e.stop()
        time.sleep(0.05)
        n = len(self.sent)
        time.sleep(0.1)
        self.assertEqual(len(self.sent), n)
        self.assertFalse(e.is_active())


class ProgramTests(unittest.TestCase):
    def test_all_programs_build_and_yield_patches(self):
        kinds = [k for k, _ in P.TRIGGER_TESTS + P.RUMBLE_TESTS + P.LIGHT_TESTS]
        self.assertEqual(len(kinds), 21)
        for kind in kinds:
            for side in P.SIDES:
                prog = P.build_program(kind, side)
                for t in (0.0, 0.3, 1.7, 4.9):
                    patch = prog.fn(t)
                    R.build_patch_output(patch)
                    self.assertTrue(patch.touched(), kind)

    def test_side_selection(self):
        p = P.build_program("bow", "l2").fn(0)
        self.assertIsNotNone(p.l2)
        self.assertIsNone(p.r2)
        p = P.build_program("bow", "r2").fn(0)
        self.assertIsNone(p.l2)
        self.assertIsNotNone(p.r2)

    def test_rumble_ramp_and_unknown(self):
        self.assertEqual(P.build_program("ramp").fn(0).rumble, (0, 0))
        self.assertEqual(P.build_program("ramp").fn(5.0).rumble, (255, 255))
        self.assertEqual(P.build_program("rumble_left").fn(1).rumble[1], 0)
        with self.assertRaises(KeyError):
            P.build_program("nope")
        with self.assertRaises(ValueError):
            P.build_program("tight", "middle")


class RecoilTests(unittest.TestCase):
    def prog(self, kind, pos, side="r2"):
        box = [pos]
        return P.build_program(kind, side, None, lambda: (box[0] * 255, box[0] * 255)), box

    def test_auto_alternates_and_off_when_released(self):
        prog, box = self.prog("machinegun", 0.0)
        self.assertEqual(prog.duration, 8.0)
        self.assertGreaterEqual(prog.hz, 60)
        self.assertEqual(prog.fn(0.0).r2, P.FREE)              # released -> OFF
        self.assertIsNone(prog.fn(0.0).l2)
        box[0] = 0.8
        seq = [prog.fn(1.0 + i * 0.01).r2 for i in range(30)]   # 300 ms, 10 ms steps
        strong = [x == P.KICK for x in seq]
        self.assertEqual(set(seq), {P.KICK, P.FREE})
        self.assertEqual(sum(strong[:10]), 4)                   # first 100 ms shot: 40 ms strong
        self.assertTrue(all(strong[0:4]) and not any(strong[4:10]))
        self.assertTrue(all(strong[10:14]))                     # next shot 100 ms later
        box[0] = 0.0
        self.assertEqual(prog.fn(2.0).r2, P.FREE)
        box[0] = 0.8
        self.assertEqual(prog.fn(3.0).r2, P.KICK)               # new press restarts the shot clock
        box[0] = 0.2                                            # below start, above release -> keeps firing
        self.assertEqual(prog.fn(3.01).r2, P.KICK)
        box[0] = 0.1
        self.assertEqual(prog.fn(3.02).r2, P.FREE)

    def test_auto_below_threshold_never_fires(self):
        prog, _ = self.prog("machinegun", 0.2)
        self.assertTrue(all(prog.fn(i * 0.01).r2 == P.FREE for i in range(50)))

    def test_pistol_single_kick_and_rearm(self):
        prog, box = self.prog("pistol", 0.4, "both")
        self.assertEqual(prog.fn(0.0).l2, P.FREE)
        box[0] = 0.6
        self.assertEqual(prog.fn(1.00).r2, P.PISTOL_KICK)
        self.assertEqual(prog.fn(1.05).r2, P.PISTOL_KICK)
        self.assertEqual(prog.fn(1.07).r2, P.FREE)              # break-feel / free
        self.assertEqual(prog.fn(1.50).r2, P.FREE)              # still held: no second shot
        box[0] = 0.4                                            # released only to 40%: not re-armed
        prog.fn(2.0)
        box[0] = 0.7
        self.assertEqual(prog.fn(2.1).r2, P.FREE)
        box[0] = 0.2                                            # below 30%: re-armed
        prog.fn(2.2)
        box[0] = 0.7
        self.assertEqual(prog.fn(2.3).r2, P.PISTOL_KICK)

    def test_send_on_change_engine(self):
        sent = []
        e = TestEngine(lambda p: sent.append(p), lambda t: None, hz=30)
        e.start(TestProgram("x", "X", lambda t: R.OutputPatch(l2=T.rigid()), duration=0.6, hz=200, send_on_change=True))
        time.sleep(0.8)
        self.assertLessEqual(len(sent), 4)                      # first + keepalives, not 120
        self.assertGreaterEqual(len(sent), 1)


class PowerTests(unittest.TestCase):
    def test_mac(self):
        rep = bytes([0x09, 0x66, 0x55, 0x44, 0x33, 0x22, 0x11]) + bytes(12)
        addr = btpower.mac_from_pairing_report(rep)
        self.assertEqual(addr, 0x112233445566)
        self.assertEqual(btpower.format_mac(addr), "11:22:33:44:55:66")
        self.assertIsNone(btpower.mac_from_pairing_report(bytes([0x08]) + bytes(18)))
        self.assertIsNone(btpower.mac_from_pairing_report(None))
        self.assertIsNone(btpower.mac_from_pairing_report(bytes([0x09]) + bytes(18)))


class FakeBT:
    def __init__(self):
        self.sent = []

    def send_output(self, rep):
        self.sent.append(bytes(rep))
        return True


class BridgeTestRestore(unittest.TestCase):
    def make(self):
        from ps5joystick.core.bridge import Bridge
        b = Bridge(auto_attach=False)
        b._bt = FakeBT()
        return b

    def test_rumble_and_lights_restored(self):
        b = self.make()
        b._game_rgb = bytes([9, 8, 7])
        self.assertTrue(b.run_test("rumble_both", "both", 30))
        time.sleep(0.12)
        self.assertTrue(b.test_status() is not None)
        self.assertTrue(any(r[1] & 0x03 and (r[3] or r[4]) for r in b._bt.sent))
        b.stop_tests()
        last = b._bt.sent[-1]
        self.assertEqual((last[1] & 0x03, last[3], last[4]), (0x03, 0, 0))   # rumble flag set, motors 0
        self.assertIsNone(b.test_status())
        n = len(b._bt.sent)
        time.sleep(0.1)
        self.assertEqual(len(b._bt.sent), n)
        b.run_test("rainbow", "both", 30)
        time.sleep(0.1)
        b.stop_tests()
        last = b._bt.sent[-1]
        self.assertEqual((last[2] & 0x04, last[45:48]), (0x04, bytes([9, 8, 7])))   # game's lightbar back

    def test_trigger_test_restores_off_and_game_masked(self):
        b = self.make()
        self.assertTrue(b.test_trigger_effect("tight", 30))
        time.sleep(0.1)
        game = bytes([0x02, 0x0C, 0x04]) + bytes(8) + bytes(R.RIGID).ljust(11, bytes(1)) * 2 + bytes(15)
        b._bt.sent.clear()
        b._on_game_output(game)
        self.assertEqual(b._bt.sent[-1][1] & 0x0C, 0)    # game's trigger writes held back during the test
        b.stop_tests()
        last = b._bt.sent[-1]
        self.assertEqual(last[1] & 0x0C, 0x0C)
        self.assertEqual(last[11:14], bytes(R.RIGID))    # game's last effect restored
        with self.assertRaises(KeyError):
            b.test_trigger_effect("nope")

    def test_no_controller(self):
        from ps5joystick.core.bridge import Bridge
        self.assertFalse(Bridge(auto_attach=False).run_test("tight"))


if __name__ == "__main__":
    unittest.main()
