import math
import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ps5joystick.core import haptic_clips as C  # noqa: E402
from ps5joystick.core import haptics_bt as H  # noqa: E402
from ps5joystick.core import test_programs as P  # noqa: E402
from ps5joystick.core.haptics_engine import (TAIL_FRAMES, HapticsEngine, Mixer, NullHapticsEngine,  # noqa: E402
                                             pan_gains)
from ps5joystick.core.reports import OutputPatch  # noqa: E402


def const_clip(value=0.5, n=96, name="c", right=None):
    from ps5joystick.core.haptic_clips import Clip
    return Clip(name, name, (value,) * n, (value if right is None else right,) * n)


class FakeWriter:
    """Records the haptic calls like BTController would receive them."""

    def __init__(self):
        self.frames, self.setups, self.times = [], 0, []

    def write_haptic_frame(self, left, right, counter):
        self.frames.append((list(left), list(right), counter))
        self.times.append(time.perf_counter())
        return True

    def write_haptic_setup(self):
        self.setups += 1
        return True

    def send_output(self, rep):
        return True


class MixerTests(unittest.TestCase):
    def test_sum_and_clip(self):
        m = Mixer()
        m.add(const_clip(0.3, 64), 1.0)
        m.add(const_clip(0.4, 64), 1.0)
        L, R = m.mix(32)
        self.assertTrue(all(abs(x - 0.7) < 1e-9 for x in L))
        m.add(const_clip(0.9, 64), 1.0)       # 0.3 + 0.4 + 0.9 -> clipped at 1.0
        L, R = m.mix(32)
        self.assertTrue(all(x == 1.0 for x in L))
        m2 = Mixer()
        m2.add(const_clip(-0.9, 64), 1.0)
        m2.add(const_clip(-0.9, 64), 1.0)
        self.assertTrue(all(x == -1.0 for x in m2.mix(32)[0]))

    def test_gain_master_pan(self):
        m = Mixer()
        m.add(const_clip(0.5, 64), 0.5)
        L, R = m.mix(32, master=1.5)
        self.assertAlmostEqual(L[5], 0.5 * 0.5 * 1.5)
        m = Mixer()
        m.add(const_clip(0.5, 64), 1.0, pan=-1.0)
        L, R = m.mix(32)
        self.assertEqual((L[0], R[0]), (0.5, 0.0))
        m.add(const_clip(0.5, 64), 1.0, pan=1.0)
        L, R = m.mix(32)
        self.assertEqual((L[0], R[0]), (0.5, 0.5))      # left-only voice + right-only voice
        self.assertEqual(pan_gains(None), (1.0, 1.0))
        self.assertEqual(pan_gains(0.0), (1.0, 1.0))
        self.assertEqual(pan_gains(1.0), (0.0, 1.0))
        self.assertEqual(pan_gains(-5), (1.0, 0.0))

    def test_stereo_clip_channels_kept(self):
        m = Mixer()
        m.add(const_clip(0.6, 64, right=-0.2), 1.0)
        L, R = m.mix(32)
        self.assertEqual((L[0], R[0]), (0.6, -0.2))

    def test_one_shot_ends_loop_wraps(self):
        m = Mixer()
        m.add(const_clip(0.5, 40), 1.0)
        m.mix(32)
        self.assertTrue(m.active())
        L, _ = m.mix(32)
        self.assertEqual(L[7], 0.5)
        self.assertEqual(L[8], 0.0)          # clip over after 40 samples
        self.assertFalse(m.active())
        m.add(const_clip(0.5, 40), 1.0, loop=True)
        for _ in range(5):
            L, _ = m.mix(32)
            self.assertTrue(all(x == 0.5 for x in L))
        self.assertTrue(m.active())

    def test_stop_fades_out_and_removes(self):
        m = Mixer()
        vid = m.add(const_clip(0.8, 600), 1.0, loop=True)
        m.mix(32)
        m.stop(vid)
        L, _ = m.mix(32)
        self.assertGreater(L[0], L[-1])      # ramps down inside the frame
        self.assertAlmostEqual(L[-1], 0.0, places=6)
        self.assertFalse(m.active())

    def test_gain_ramp_is_smooth(self):
        m = Mixer()
        vid = m.add(const_clip(1.0, 600), 0.0, loop=True)
        m.mix(32)
        m.set_gain(vid, 1.0)
        L, _ = m.mix(32)
        self.assertLess(L[0], 0.1)
        self.assertAlmostEqual(L[-1], 1.0)
        self.assertTrue(all(b >= a for a, b in zip(L, L[1:])))

    def test_s8_conversion(self):
        m = Mixer()
        m.add(const_clip(1.0, 64), 1.0)
        L, R = m.mix_s8(32)
        self.assertEqual(L[0], 127)

    def test_voice_limit(self):
        m = Mixer(max_voices=4)
        for _ in range(10):
            m.add(const_clip(0.1, 64), 1.0)
        self.assertEqual(m.count(), 4)


class EngineScheduleTests(unittest.TestCase):
    def make(self):
        w = FakeWriter()
        return w, HapticsEngine(lambda: w)

    def test_idle_sends_nothing(self):
        w, e = self.make()
        time.sleep(0.2)
        self.assertEqual((len(w.frames), w.setups), (0, 0))
        self.assertFalse(e.is_streaming())

    def test_plays_then_goes_silent_and_idle(self):
        w, e = self.make()
        self.assertGreater(e.play(const_clip(0.5, 32 * 6)), 0)
        deadline = time.time() + 3
        while e.is_streaming() and time.time() < deadline:
            time.sleep(0.01)
        self.assertFalse(e.is_streaming())
        self.assertEqual(w.setups, 1)
        self.assertEqual(len(w.frames), 6 + TAIL_FRAMES)
        for f in w.frames[:6]:
            self.assertTrue(all(v == 64 for v in f[0]))
        for f in w.frames[6:]:
            self.assertEqual(f[0], [0] * 32)
            self.assertEqual(f[1], [0] * 32)
        self.assertEqual([f[2] for f in w.frames], list(range(len(w.frames))))   # packet counter +1 per frame
        n = len(w.frames)
        time.sleep(0.15)
        self.assertEqual(len(w.frames), n)       # idle again: no traffic

    def test_cadence_is_10_667_ms(self):
        w, e = self.make()
        e.play(const_clip(0.2, 32 * 60), 1.0)
        while e.is_streaming():
            time.sleep(0.01)
        t = w.times
        self.assertGreater(len(t), 55)
        avg = (t[-1] - t[0]) / (len(t) - 1)
        self.assertAlmostEqual(avg, H.FRAME_PERIOD_S, delta=0.0008)

    def test_stop_all_sends_silent_tail_and_ends(self):
        w, e = self.make()
        e.play(const_clip(0.5, 3000), 1.0, loop=True)
        time.sleep(0.1)
        e.stop_all()
        deadline = time.time() + 2
        while e.is_streaming() and time.time() < deadline:
            time.sleep(0.01)
        self.assertFalse(e.is_streaming())
        self.assertEqual(w.frames[-1][0], [0] * 32)
        self.assertEqual(w.frames[-TAIL_FRAMES][0], [0] * 32)

    def test_new_play_after_end_restarts_without_new_setup(self):
        w, e = self.make()
        e.play(const_clip(0.5, 32 * 2))
        while e.is_streaming():
            time.sleep(0.01)
        e.play(const_clip(0.5, 32 * 2))
        while e.is_streaming():
            time.sleep(0.01)
        self.assertEqual(w.setups, 1)            # the setup persists in the controller
        self.assertEqual(len(w.frames), 2 * (2 + TAIL_FRAMES))

    def test_disabled_plays_nothing_and_off_stops(self):
        w, e = self.make()
        e.configure(enabled=False)
        self.assertEqual(e.play(const_clip()), 0)
        time.sleep(0.1)
        self.assertEqual(len(w.frames), 0)
        e.configure(enabled=True, gain_percent=50)
        e.play(const_clip(0.8, 3000), 1.0, loop=True)
        time.sleep(0.05)
        self.assertEqual(w.frames[0][0][0], round(0.4 * 127))      # global 50 %
        e.configure(enabled=False)
        deadline = time.time() + 2
        while e.is_streaming() and time.time() < deadline:
            time.sleep(0.01)
        self.assertFalse(e.is_streaming())

    def test_intensity_up_to_150_percent_clips(self):
        w, e = self.make()
        e.configure(True, 400)                    # clamped to 150 %
        self.assertAlmostEqual(e.gain, 1.5)
        e.play(const_clip(0.9, 64))
        while e.is_streaming():
            time.sleep(0.01)
        self.assertEqual(w.frames[0][0][0], 127)

    def test_no_writer_drops_voices(self):
        e = HapticsEngine(lambda: None)
        e.play(const_clip(0.5, 3000), loop=True)
        deadline = time.time() + 2
        while e.is_streaming() and time.time() < deadline:
            time.sleep(0.01)
        self.assertFalse(e.is_streaming())
        self.assertFalse(e.mixer.active())

    def test_session_token_ignores_stale_calls(self):
        w, e = self.make()
        old = e.session()
        e.begin_session()
        self.assertEqual(old.play(const_clip()), 0)
        self.assertGreater(e.session().play(const_clip()), 0)
        e.shutdown()

    def test_thread_safety(self):
        w, e = self.make()

        def hammer():
            for i in range(40):
                v = e.play(const_clip(0.3, 200), 1.0, pan=(-1 if i % 2 else 1), loop=i % 5 == 0)
                e.set_gain(v, 0.5)
                if i % 7 == 0:
                    e.stop(v)
        ts = [threading.Thread(target=hammer) for _ in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        e.shutdown()
        self.assertFalse(e.is_streaming())
        self.assertFalse(e.mixer.active())


class SharedSeqTests(unittest.TestCase):
    def make_bt(self):
        from ps5joystick.core.bt_transport import BTController
        bt = BTController.__new__(BTController)
        bt.seq, bt.wlock = 0, threading.Lock()
        bt.written = []
        bt._write_locked = lambda rep: bt.written.append(bytes(rep)) or True
        return bt

    def test_seq_shared_between_0x31_and_0x32(self):
        bt = self.make_bt()
        out = bytes([0x02]) + bytes(47)
        z = [0] * 32
        assert bt.send_output(out)
        assert bt.write_haptic_frame(z, z, 0)
        assert bt.send_output(out)
        assert bt.write_haptic_frame(z, z, 1)
        self.assertEqual([r[0] for r in bt.written], [0x31, 0x32, 0x31, 0x32])
        self.assertEqual([r[1] >> 4 for r in bt.written], [0, 1, 2, 3])
        self.assertEqual(bt.seq, 4)
        for r in bt.written:
            self.assertTrue(H.check_crc(r))

    def test_seq_wraps_at_16_and_setup_uses_two_seqs(self):
        bt = self.make_bt()
        bt.seq = 15
        z = [0] * 32
        bt.write_haptic_frame(z, z, 0)
        bt.write_haptic_setup()
        self.assertEqual([r[1] >> 4 for r in bt.written], [15, 0, 1])
        self.assertEqual([r[0] for r in bt.written], [0x32, 0x32, 0x31])
        setup = bt.written[2]
        self.assertEqual(setup[3] & 0x03, 0)                 # flag0 has no rumble bits (stays 0)
        self.assertEqual(setup[4], H.SETUP_FLAG1)

    def test_writes_never_interleave(self):
        bt = self.make_bt()
        inside, bad = [0], []

        def slow_write(rep):
            inside[0] += 1
            if inside[0] != 1:
                bad.append(1)
            time.sleep(0.0005)
            inside[0] -= 1
            return True
        bt._write_locked = slow_write
        z = [0] * 32
        out = bytes([0x02]) + bytes(47)

        def a():
            for _ in range(50):
                bt.send_output(out)

        def b():
            for i in range(50):
                bt.write_haptic_frame(z, z, i)
        ts = [threading.Thread(target=a), threading.Thread(target=b)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(bad, [])
        self.assertEqual(bt.seq, 100 & 0x0F)


class ClipTests(unittest.TestCase):
    @staticmethod
    def env_cv(ch, win=60):
        e = [math.sqrt(sum(x * x for x in ch[i:i + win]) / win) for i in range(0, len(ch) - win, win)]
        m = sum(e) / len(e)
        return (sum((x - m) ** 2 for x in e) / len(e)) ** 0.5 / m

    def test_ui_clips_list(self):
        names = [n for n, _ in C.UI_CLIPS]
        self.assertEqual(len(names), 10)
        self.assertEqual(set(names), set(C.CLIP_HINTS))
        for n in names + ["auto_shot", "click", "bow_creak", "bow_twang", "engine_idle", "engine_rev"]:
            C.get_clip(n)
        with self.assertRaises(KeyError):
            C.get_clip("nope")
        self.assertIs(C.get_clip("steps"), C.get_clip("steps"))      # cached

    def test_length_amplitude_texture(self):
        for name in C.clip_names():
            c = C.get_clip(name)
            self.assertEqual(len(c.left), len(c.right), name)
            self.assertGreater(c.duration, 0.04, name)
            self.assertLessEqual(c.duration, 4.0, name)
            peak = max(max(map(abs, c.left)), max(map(abs, c.right)))
            self.assertLessEqual(peak, 1.0, name)
            self.assertGreaterEqual(peak, 0.5, name)
            self.assertGreater(len({round(v, 4) for v in c.left}), 20, name)       # not constant
            if not c.loop:
                self.assertLess(abs(c.left[-1]), 0.05, name)                      # no click at the end
        for name, _ in C.UI_CLIPS:
            c = C.get_clip(name)
            ch = c.left if max(map(abs, c.left)) >= max(map(abs, c.right)) else c.right
            self.assertGreater(self.env_cv(ch), 0.3, name)           # envelope varies a lot = texture, not a steady tone

    def test_steps_alternate_sides(self):
        c = C.get_clip("steps")
        step = int(0.5 * C.RATE)
        t0 = int(0.12 * C.RATE)
        for k in range(6):
            a = t0 + k * step
            el = sum(x * x for x in c.left[a:a + 400])
            er = sum(x * x for x in c.right[a:a + 400])
            self.assertTrue((el > 3 * er) if k % 2 == 0 else (er > 3 * el), k)

    def test_ball_pans_left_to_right(self):
        c = C.get_clip("ball_roll")
        n = len(c)
        third = n // 3
        e = lambda ch, a, b: sum(x * x for x in ch[a:b])
        self.assertGreater(e(c.left, 0, third), 2 * e(c.right, 0, third))
        self.assertGreater(e(c.right, 2 * third, n), 2 * e(c.left, 2 * third, n))

    def test_shots_are_short_and_decay(self):
        p = C.get_clip("pistol")
        sig = p.left
        early = max(abs(v) for v in sig[:int(0.02 * C.RATE)])
        late = max(abs(v) for v in sig[int(0.2 * C.RATE):])
        self.assertGreater(early, 0.9)
        self.assertLess(late, 0.1)
        self.assertLess(C.get_clip("auto_shot").duration, 0.1)       # fits the 10 shots/s period
        self.assertEqual(C.get_clip("auto_burst").duration, 0.9)

    def test_bowstring_grows_then_twangs(self):
        c = C.get_clip("bowstring").left
        rms = lambda a, b: math.sqrt(sum(x * x for x in c[int(a * C.RATE):int(b * C.RATE)]) / ((b - a) * C.RATE))
        self.assertGreater(rms(1.7, 2.3), 2 * rms(0.2, 0.8))         # creak grows
        self.assertLess(rms(2.35, 2.5), 0.05)                         # short pause
        self.assertGreater(max(abs(x) for x in c[int(2.55 * C.RATE):int(2.6 * C.RATE)]), 0.7)   # twang

    def test_loops_are_seamless_and_deterministic(self):
        for n in ("bow_creak", "engine_idle", "engine_rev"):
            c = C.get_clip(n)
            self.assertTrue(c.loop)
            jump = abs(c.left[0] - c.left[-1])
            self.assertLess(jump, 0.4, n)
        a = C._steps()
        self.assertEqual(a.left, C._steps().left)


class FakeBT:
    def __init__(self):
        self.sent = []
        self.frames = []
        self.setups = 0

    def send_output(self, rep):
        self.sent.append(bytes(rep))
        return True

    def write_haptic_frame(self, left, right, counter):
        self.frames.append((list(left), list(right)))
        return True

    def write_haptic_setup(self):
        self.setups += 1
        return True

    def close(self):
        pass


def make_bridge():
    from ps5joystick.core.bridge import Bridge
    b = Bridge(auto_attach=False)
    b._bt = FakeBT()
    return b


class BridgeHapticsTests(unittest.TestCase):
    def wait_idle(self, b, t=3.0):
        end = time.time() + t
        while b.haptics.is_streaming() and time.time() < end:
            time.sleep(0.01)

    def test_hd_test_plays_and_ends_without_0x31_traffic(self):
        b = make_bridge()
        self.assertTrue(b.run_test("hd_pistol", "both", 5.0))
        time.sleep(0.2)
        self.wait_idle(b)
        self.assertGreater(len(b._bt.frames), 3)
        self.assertEqual(b._bt.setups, 1)
        self.assertEqual(b._bt.sent, [])         # no 0x31 at all (empty patches are not written)
        end = time.time() + 2
        while b.test_status() is not None and time.time() < end:
            time.sleep(0.02)
        self.assertIsNone(b.test_status())

    def test_stop_tests_stops_haptics(self):
        b = make_bridge()
        b.haptics.play(C.get_clip("engine_idle"), 1.0, loop=True)
        time.sleep(0.05)
        self.assertTrue(b.haptics.is_streaming())
        b.stop_tests()
        self.wait_idle(b)
        self.assertFalse(b.haptics.is_streaming())
        self.assertFalse(b.haptics.mixer.active())

    def test_new_test_replaces_old_voices(self):
        b = make_bridge()
        b.run_test("hd_explosion", "both", 5.0)
        time.sleep(0.1)
        b.run_test("hd_pistol", "both", 5.0)
        time.sleep(0.15)
        self.assertLessEqual(b.haptics.mixer.count(), 1)       # explosion faded out, only the pistol (if still on)
        b.stop_tests()

    def test_bridge_stop_shuts_haptics_down(self):
        from ps5joystick.core import bridge as bridge_mod
        b = make_bridge()
        b._running = True
        b._server = mock.MagicMock()
        b.haptics.play(C.get_clip("bow_creak"), 1.0, loop=True)
        time.sleep(0.05)
        self.assertTrue(b.haptics.is_streaming())
        with mock.patch.object(bridge_mod.usbip_server, "detach"):
            b.stop()
        self.assertFalse(b.haptics.is_streaming())
        self.assertFalse(b.haptics.mixer.active())
        self.assertEqual(b._bt, None)

    def test_lost_link_and_detach_stop_haptics(self):
        from ps5joystick.core import bridge as bridge_mod
        b = make_bridge()
        b._server = mock.MagicMock()
        b.haptics.play(C.get_clip("bow_creak"), 1.0, loop=True)
        time.sleep(0.05)
        with mock.patch.object(bridge_mod.usbip_server, "detach"):
            b._on_lost()
        self.assertFalse(b.haptics.is_streaming())
        self.assertFalse(b.haptics.mixer.active())

    def test_rumble_bits_dropped_while_streaming(self):
        b = make_bridge()
        b.haptics.play(C.get_clip("engine_idle"), 1.0, loop=True)
        time.sleep(0.05)
        b._test_send(OutputPatch(rumble=(200, 200), rgb=(1, 2, 3)))
        rep = b._bt.sent[-1]
        self.assertEqual(rep[1] & 0x03, 0)        # no rumble valid bits in flag0
        self.assertEqual(rep[2] & 0x04, 0x04)     # lightbar still written
        b._test_send(OutputPatch(rumble=(200, 200)))
        self.assertEqual(len(b._bt.sent), 1)      # a rumble-only patch becomes empty: nothing written
        b.haptics.shutdown()
        b._test_send(OutputPatch(rumble=(200, 200)))
        self.assertEqual(b._bt.sent[-1][1] & 0x03, 0x03)         # rumble works as before when no stream
        b.stop_tests()

    def test_set_haptics_applies(self):
        b = make_bridge()
        b.set_haptics(False, 80, False)
        self.assertEqual((b.haptics.enabled, round(b.haptics.gain, 2), b.haptics.in_trigger_tests),
                         (False, 0.8, False))
        self.assertFalse(b.run_test("hd_pistol") and b.haptics.is_streaming())


class Recorder:
    """Stands in for the haptics session: records play / set_gain / stop calls."""

    def __init__(self, in_trigger_tests=True):
        self.in_trigger_tests = in_trigger_tests
        self.calls, self._id = [], 0

    def play(self, clip, gain=1.0, pan=None, loop=False):
        self._id += 1
        self.calls.append(("play", clip.name, round(gain, 3), pan, loop, self._id))
        return self._id

    def set_gain(self, vid, gain):
        self.calls.append(("gain", vid, round(gain, 3)))

    def stop(self, vid):
        self.calls.append(("stop", vid))

    def plays(self, name=None):
        return [c for c in self.calls if c[0] == "play" and (name is None or c[1] == name)]


class TriggerHapticsTests(unittest.TestCase):
    @staticmethod
    def run_prog(prog, script, dt=0.01):
        """script: list of (l2, r2) per tick; returns the patches."""
        out = []
        for i, _ in enumerate(script):
            out.append(prog.fn(i * dt))
        return out

    def program(self, kind, side, script, rec):
        it = iter(script)
        last = [(0, 0)]

        def get():
            try:
                last[0] = next(it)
            except StopIteration:
                pass
            return last[0]
        return P.build_program(kind, side, None, get, rec)

    def test_hd_programs(self):
        rec = Recorder()
        for n, _ in C.UI_CLIPS:
            prog = P.build_program("hd_" + n, "both", 5.0, None, rec)
            self.assertAlmostEqual(prog.duration, min(5.0, C.get_clip(n).duration + 0.3))
            self.assertEqual(prog.fn(0.0), OutputPatch())
            prog.fn(0.05)
        self.assertEqual(len(rec.plays()), 10)               # each clip once, not on every tick
        self.assertEqual([c[1] for c in rec.plays()], [n for n, _ in C.UI_CLIPS])
        with self.assertRaises(KeyError):
            P.build_program("hd_nope", "both", None, None, rec)
        self.assertIn("hd_steps", P.LABELS)

    def test_pistol_plays_clip_per_kick_panned(self):
        rec = Recorder()
        prog = self.program("pistol", "r2", [(0, 0)] * 3 + [(0, 255)] * 10 + [(0, 0)] * 40 + [(0, 255)] * 5, rec)
        self.run_prog(prog, [0] * 58)
        pl = rec.plays("pistol")
        self.assertEqual(len(pl), 2)
        self.assertEqual(pl[0][3], 1.0)                      # right trigger -> right grip
        prog = self.program("pistol", "l2", [(255, 0)] * 5, Recorder())
        rec2 = Recorder()
        prog = self.program("pistol", "l2", [(255, 0)] * 5, rec2)
        self.run_prog(prog, [0] * 5)
        self.assertEqual(rec2.plays("pistol")[0][3], -1.0)

    def test_pistol_trigger_effect_unchanged_by_haptics(self):
        script = [(0, 0)] * 3 + [(255, 255)] * 12 + [(0, 0)] * 30 + [(255, 255)] * 5
        a = self.program("pistol", "both", script, Recorder())
        b = self.program("pistol", "both", script, None)
        self.assertEqual(self.run_prog(a, script), self.run_prog(b, script))
        script = [(255, 255)] * 40 + [(0, 0)] * 10
        a = self.program("machinegun", "both", script, Recorder())
        b = self.program("machinegun", "both", script, None)
        self.assertEqual(self.run_prog(a, script, 0.01), self.run_prog(b, script, 0.01))

    def test_machinegun_shot_per_period_pan_sides(self):
        rec = Recorder()
        script = [(0, 255)] * 100            # R2 held for 1 s at 100 Hz ticks
        prog = self.program("machinegun", "both", script, rec)
        self.run_prog(prog, script)
        pl = rec.plays("auto_shot")
        self.assertEqual(len(pl), 10)        # 10 shots per second
        self.assertTrue(all(c[3] == 1.0 for c in pl))
        self.assertTrue(len({c[2] for c in pl}) > 1)          # slight gain variation
        rec = Recorder()
        script = [(255, 0)] * 30
        self.run_prog(self.program("machinegun", "both", script, rec), script)
        self.assertTrue(all(c[3] == -1.0 for c in rec.plays("auto_shot")))
        rec = Recorder()
        script = [(255, 255)] * 30            # both triggers on the same tick -> centre
        self.run_prog(self.program("machinegun", "both", script, rec), script)
        self.assertTrue(rec.plays("auto_shot") and all(c[3] is None for c in rec.plays("auto_shot")))
        rec = Recorder()
        script = [(0, 0)] * 30
        self.run_prog(self.program("machinegun", "both", script, rec), script)
        self.assertEqual(rec.plays(), [])

    def test_click_once_at_break_rearms(self):
        rec = Recorder()
        script = [(0, 0), (60, 0), (120, 0), (160, 0), (200, 0), (255, 0), (100, 0), (20, 0), (0, 0), (200, 0)]
        prog = self.program("click", "l2", script, rec)
        self.assertEqual(prog.hz, 60.0)
        self.run_prog(prog, script)
        pl = rec.plays("click")
        self.assertEqual(len(pl), 2)         # break at 55 %, again after the release below 35 %
        self.assertEqual(pl[0][3], -1.0)

    def test_bow_creak_follows_travel_twang_after_full_pull(self):
        rec = Recorder()
        pulls = [int(v) for v in range(0, 256, 15)]
        script = [(0, p) for p in pulls] + [(0, 255)] * 3 + [(0, 100), (0, 60), (0, 0)]
        prog = self.program("bow", "r2", script, rec)
        self.run_prog(prog, script)
        creak = rec.plays("bow_creak")
        self.assertEqual(len(creak), 1)
        self.assertTrue(creak[0][4])                         # looped voice
        vid = creak[0][5]
        gains = [c[2] for c in rec.calls if c[0] == "gain" and c[1] == vid]
        self.assertGreater(len(gains), 5)
        self.assertEqual(gains, sorted(gains))               # grows with the pull
        self.assertGreater(gains[-1], 0.8)
        tw = rec.plays("bow_twang")
        self.assertEqual(len(tw), 1)
        self.assertIn(("stop", vid), rec.calls)
        self.assertEqual(tw[0][3], 1.0)

    def test_bow_partial_pull_no_twang(self):
        rec = Recorder()
        script = [(0, 40), (0, 80), (0, 100), (0, 30), (0, 0), (0, 0)]
        prog = self.program("bow", "r2", script, rec)
        self.run_prog(prog, script)
        self.assertEqual(len(rec.plays("bow_creak")), 1)
        self.assertEqual(rec.plays("bow_twang"), [])
        self.assertTrue(any(c[0] == "stop" for c in rec.calls))

    def test_gas_engine_intensity_follows_travel(self):
        rec = Recorder()
        script = [(0, 0), (0, 40), (0, 120), (0, 220), (0, 255), (0, 120), (0, 0)]
        prog = self.program("gas", "r2", script, rec)
        self.run_prog(prog, script)
        idle, rev = rec.plays("engine_idle"), rec.plays("engine_rev")
        self.assertEqual((len(idle), len(rev)), (1, 1))
        g_idle = [c[2] for c in rec.calls if c[0] == "gain" and c[1] == idle[0][5]]
        g_rev = [c[2] for c in rec.calls if c[0] == "gain" and c[1] == rev[0][5]]
        self.assertEqual(g_idle[:4], sorted(g_idle[:4]))
        self.assertEqual(g_rev[:4], sorted(g_rev[:4]))
        self.assertGreater(g_rev[3], g_rev[0])
        self.assertEqual([c for c in rec.calls if c[0] == "stop"], [("stop", idle[0][5]), ("stop", rev[0][5])])

    def test_checkbox_off_means_old_programs(self):
        rec = Recorder(in_trigger_tests=False)
        for kind in ("pistol", "machinegun", "click", "bow", "gas"):
            prog = P.build_program(kind, "both", None, lambda: (255, 255), rec)
            for i in range(30):
                prog.fn(i * 0.01)
        self.assertEqual(rec.calls, [])
        old = P.build_program("click", "both")
        self.assertIsNone(old.hz)                            # unchanged: default tick, no send_on_change
        self.assertFalse(old.send_on_change)

    def test_haptics_errors_never_break_trigger_effect(self):
        class Boom(Recorder):
            def play(self, *a, **k):
                raise RuntimeError("boom")
        prog = P.build_program("click", "both", None, lambda: (255, 255), Boom())
        self.assertEqual(prog.fn(0.0).l2, P.TRIGGER_EFFECTS["click"])
        prog = P.build_program("pistol", "both", None, lambda: (255, 255), Boom())
        self.assertIsNotNone(prog.fn(0.0).l2)


class NullEngineAndSettingsTests(unittest.TestCase):
    def test_null_engine_api(self):
        e = NullHapticsEngine()
        v = e.play(C.get_clip("click"), 1.0, -1.0)
        self.assertGreater(v, 0)
        self.assertTrue(e.is_active())
        e.stop_all()
        self.assertFalse(e.is_active())
        e.configure(False)
        self.assertEqual(e.play(C.get_clip("click")), 0)
        s = e.session()
        e.configure(True)
        e.begin_session()
        self.assertEqual(s.play(C.get_clip("click")), 0)

    def test_settings_defaults(self):
        from ps5joystick.app.settings_store import DEFAULTS
        self.assertEqual((DEFAULTS["haptics_enabled"], DEFAULTS["haptics_gain"], DEFAULTS["haptics_in_triggers"]),
                         (True, 100, True))

    def test_version(self):
        import ps5joystick
        self.assertEqual(ps5joystick.__version__, "0.6.0-beta")


if __name__ == "__main__":
    unittest.main()
