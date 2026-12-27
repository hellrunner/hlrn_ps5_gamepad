"""Stand-alone test USB/IP server for game haptics (stage 2): full virtual DualSense on 127.0.0.1:3241 and a DUMMY
sink instead of Bluetooth. It never touches port 3240 / the running app.

    python tools/game_haptics_testserver.py [--port 3241] [--seconds 120] [--attach] [--tone] [--iso-trace N]

Stats printed once per second: ISO OUT URBs / packets / bytes per second, raw int16 peaks of channels 3 and 4,
completion lateness (mean / max / count > 2 ms), the haptics engine's 0x32 frames (count, last s8 peak L/R),
jitter-buffer drops and underruns.  --attach runs `usbip -t PORT attach -r 127.0.0.1 -b 1-1` (our port only),
--tone plays the test tone through the Windows endpoint once the audio device shows up.
At the end (or Ctrl+C) it detaches ONLY the port that points at 127.0.0.1:PORT.
"""
import argparse
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ps5joystick.core import audio_test, usbip_server  # noqa: E402
from ps5joystick.core.haptics_engine import HapticsEngine  # noqa: E402
from ps5joystick.core.log import setup_logging  # noqa: E402
import logging  # noqa: E402


def classify(p3, p4, thr):
    a, b = p3 > thr, p4 > thr
    return "B" if a and b else "L" if a else "R" if b else "-"


def segments(samples, thr):
    """[(t, p3, p4)] -> [(label, start, duration)] with the silent '-' parts dropped."""
    out = []
    for t, p3, p4 in samples:
        lab = classify(p3, p4, thr)
        if out and out[-1][0] == lab:
            out[-1][2] = t - out[-1][1]
        else:
            out.append([lab, t, 0.0])
    return [(l, st, d) for l, st, d in out if l != "-"]


class DummyBT:
    """Stands in for BTController: counts the 0x32 frames and remembers their s8 peaks."""

    def __init__(self):
        self.frames = 0
        self.setups = 0
        self.peak_l = self.peak_r = 0
        self.nonzero_frames = 0
        self.max_peak_l = self.max_peak_r = 0
        self.timeline = []

    def write_haptic_frame(self, left, right, counter):
        self.frames += 1
        pl, pr = max(map(abs, left)), max(map(abs, right))
        self.timeline.append((time.perf_counter(), pl, pr))
        self.peak_l, self.peak_r = max(self.peak_l, pl), max(self.peak_r, pr)
        self.max_peak_l, self.max_peak_r = max(self.max_peak_l, pl), max(self.max_peak_r, pr)
        if pl or pr:
            self.nonzero_frames += 1
        return True

    def write_haptic_setup(self):
        self.setups += 1
        return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=3241)
    ap.add_argument("--seconds", type=float, default=120.0)
    ap.add_argument("--attach", action="store_true")
    ap.add_argument("--tone", action="store_true")
    ap.add_argument("--pattern", default="LRB", help="test tone pattern (L, R, B, -), e.g. LRBLRBLRB")
    ap.add_argument("--hid-only", action="store_true", help="game_haptics OFF: the 0.3.0 HID-only device")
    ap.add_argument("--iso-trace", type=int, default=0)
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    if args.port == usbip_server.PORT:
        sys.exit("Порт рабочего приложения (3240) трогать нельзя")

    log = setup_logging(args.verbose)
    for h in list(log.handlers):                     # console only: do not touch logs/bridge.log of the running app
        if isinstance(h, logging.FileHandler):
            log.removeHandler(h)
    bt = DummyBT()
    eng = HapticsEngine(lambda: bt)
    audio_tl = []

    def on_speaker(data):
        from ps5joystick.core.game_haptics import decode_pcm16, extract_channels16
        c3, c4 = extract_channels16(decode_pcm16(data))
        audio_tl.append((time.perf_counter(), max(map(abs, c3), default=0), max(map(abs, c4), default=0)))
        eng.feed_game_audio(data)

    srv = usbip_server.VirtualDualSense(lambda d: None, lambda r: None, lambda d: False, port=args.port,
                                        game_haptics=not args.hid_only, on_speaker=on_speaker,
                                        on_interface=lambda i, a: print(f"[iface] {i} alt {a}", flush=True))
    srv.iso_trace = args.iso_trace
    srv.start()
    print(f"test server on 127.0.0.1:{args.port} (game_haptics {"OFF" if args.hid_only else "ON"}, dummy sink)", flush=True)

    def runner():
        if args.attach:
            usbip_server.attach("127.0.0.1", args.port)
        if args.tone:
            for _ in range(40):
                if audio_test.find_device():
                    break
                time.sleep(0.5)
            time.sleep(1.0)
            print("[tone]", audio_test.play_test_tone(pattern=args.pattern), flush=True)
    threading.Thread(target=runner, daemon=True).start()

    t0 = time.monotonic()
    last = dict(srv.stats)
    last_frames = 0
    last_cpu = time.process_time()
    try:
        while time.monotonic() - t0 < args.seconds:
            time.sleep(1.0)
            st = dict(srv.stats)
            g = eng.game
            done, late_mean, late_max, late_over = srv.iso.stats()
            print("t=%3.0f urbs/s=%3d pkts/s=%4d B/s=%6d  peak3=%5d peak4=%5d  late mean=%.2fms max=%.2fms >2ms=%d  "
                  "0x32 frames/s=%2d (L%3d R%3d)  drop=%d under=%d unlinked=%d live=%s cpu=%d%%" % (
                      time.monotonic() - t0, st["iso_out_urbs"] - last["iso_out_urbs"],
                      st["iso_out_packets"] - last["iso_out_packets"], st["iso_out_bytes"] - last["iso_out_bytes"],
                      g.peak3, g.peak4, late_mean * 1e3, late_max * 1e3, late_over, bt.frames - last_frames,
                      bt.peak_l, bt.peak_r, g.dropped, g.underruns, st["iso_unlinked"], g.active(),
                      (time.process_time() - last_cpu) * 100), flush=True)
            last_cpu = time.process_time()
            g.peak3 = g.peak4 = 0
            bt.peak_l = bt.peak_r = 0
            last, last_frames = st, bt.frames
    except KeyboardInterrupt:
        pass
    finally:
        print("TOTAL", dict(srv.stats), "0x32 frames", bt.frames, "nonzero", bt.nonzero_frames,
              "max s8 L/R", bt.max_peak_l, bt.max_peak_r, "setups", bt.setups, "iso late (n, mean, max, >2ms)",
              srv.iso.stats(), flush=True)
        a_seg = segments(audio_tl, 1000)         # raw int16 peaks > 1000
        f_seg = segments(bt.timeline, 5)         # s8 peaks > 5
        if a_seg:
            t0 = a_seg[0][1]
            print("audio segments (label, start s, dur s):", [(l, round(st - t0, 3), round(d, 3)) for l, st, d in a_seg])
            print("0x32  segments (label, start s, dur s):", [(l, round(st - t0, 3), round(d, 3)) for l, st, d in f_seg])
            if f_seg:
                print("latency first audio -> first 0x32 frame: %.1f ms" % ((f_seg[0][1] - a_seg[0][1]) * 1e3))
        ports = usbip_server.detach_own("127.0.0.1", args.port)
        print("detached ports:", ports, flush=True)
        srv.stop()
        eng.shutdown()


if __name__ == "__main__":
    main()
