"""HD haptics test patterns for a Bluetooth DualSense (report 0x32), standalone.

    python tools/haptics_bt_test.py pulse            # 150 Hz taps
    python tools/haptics_bt_test.py sweep            # 40 -> 400 Hz
    python tools/haptics_bt_test.py heartbeat | rain | left | right | all
    python tools/haptics_bt_test.py pulse --dry-run  # build packets, print stats, never touch the device
    python tools/haptics_bt_test.py tone --freq 150 --shape square   # continuous strong tone
    python tools/haptics_bt_test.py kick             # 20 ms full-scale bursts at 4 Hz
    python tools/haptics_bt_test.py matrix           # 8 numbered 2 s variants: say which one felt strongest

Options: --seconds N (per pattern, default 4)  --gain G (default 1.0)  --variant dongle|sax|anyps5
         --double (2 frames per report, every 21.3 ms)  --buf N (audio buffer length byte, default 48)
         --sign s8|u8 (sample encoding, default s8)  --freq HZ  --shape sine|square (tone/kick/matrix)
         --setup / --no-setup  send the 0x31 setup first (motor power reduction 0, haptic low-pass; default ON)

Opens the BT DualSense NON-exclusively (write-only handle, share read+write).  If the main app holds the
pad in its "exclusive-ish" mode (deny-write sharing) Windows refuses the open; close/restart it in
non-exclusive mode for this test.  Ctrl+C stops cleanly (a few silent frames are sent first).
Protocol sources: see ps5joystick/core/haptics_bt.py and docs/HAPTICS.md.
"""
import argparse
import ctypes
import math
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ps5joystick.core import haptics_bt as H  # noqa: E402
from ps5joystick.core.haptics_engine import Pacer  # noqa: E402

PATTERNS = ("pulse", "sweep", "heartbeat", "rain", "left", "right", "tone", "kick")
MATRIX_SECONDS, MATRIX_GAP = 2.0, 1.5
# Setup OFF first: the 0x31 setup persists inside the controller, so "off" after "on" would not be a fair test.
# Numbering: 1 dongle/s8/off, 2 dongle/u8/off, 3 sax/s8/off, 4 sax/u8/off, 5..8 = same with setup on.
MATRIX = [(v, sg, st) for st in (False, True) for v in ("dongle", "sax") for sg in ("s8", "u8")]


# ---------------------------------------------------------------- signal generators (float -1..1 at 3 kHz)
def _hann(i, n):
    return 0.5 - 0.5 * math.cos(2 * math.pi * i / max(1, n - 1))


def _osc(shape, freq, i, rate):
    ph = (freq * i / rate) % 1.0
    if shape == "square":
        return 1.0 if ph < 0.5 else -1.0
    return math.sin(2 * math.pi * ph)


def gen_tone(n, rate, freq=150.0, shape="sine"):
    """Continuous full-scale tone (4 ms fade in/out only, to avoid a click at the very edges)."""
    edge = max(1, int(0.004 * rate))
    out = [_osc(shape, freq, i, rate) * min(1.0, i / edge, (n - 1 - i) / edge) for i in range(n)]
    return out, out


def gen_kick(n, rate, freq=150.0, shape="square"):
    """Sharp 20 ms full-scale bursts at 4 Hz (period 250 ms), both actuators."""
    out = [0.0] * n
    burst, period = int(0.020 * rate), int(0.250 * rate)
    for start in range(0, n, period):
        for i in range(burst):
            if start + i < n:
                out[start + i] = _osc(shape, freq, i, rate)
    return out, out


def gen_pulse(n, rate):
    """150 Hz taps: 40 ms Hann burst every 400 ms, both actuators."""
    out = [0.0] * n
    burst, period = int(0.040 * rate), int(0.400 * rate)
    for start in range(0, n, period):
        for i in range(burst):
            if start + i < n:
                out[start + i] = 0.9 * _hann(i, burst) * math.sin(2 * math.pi * 150 * i / rate)
    return out, out


def gen_sweep(n, rate):
    """Linear chirp 40 -> 400 Hz over the whole duration."""
    out, phase = [], 0.0
    for i in range(n):
        f = 40 + (400 - 40) * i / max(1, n - 1)
        phase += 2 * math.pi * f / rate
        env = min(1.0, i / (0.1 * rate), (n - i) / (0.1 * rate))
        out.append(0.8 * env * math.sin(phase))
    return out, out


def gen_heartbeat(n, rate):
    """Two soft 60 Hz thumps (lub-dub) every 1.0 s."""
    out = [0.0] * n

    def thump(start, amp):
        ln = int(0.090 * rate)
        for i in range(ln):
            if start + i < n:
                out[start + i] += amp * _hann(i, ln) * math.sin(2 * math.pi * 60 * i / rate)
    for beat in range(0, n, rate):
        thump(beat, 0.95)
        thump(beat + int(0.28 * rate), 0.6)
    return out, out


def gen_rain(n, rate, rng=None):
    """Random tiny taps (3-8 ms, 180-260 Hz, low amplitude) on a random side."""
    rng = rng or random.Random(5)
    left, right = [0.0] * n, [0.0] * n
    pos = 0
    while pos < n:
        pos += int(rng.expovariate(1 / 0.080) * rate) + 1
        ln, amp, f = int(rng.uniform(0.003, 0.008) * rate) + 2, rng.uniform(0.15, 0.45), rng.uniform(180, 260)
        side = rng.choice((0, 1, 2))
        for i in range(ln):
            if pos + i < n:
                v = amp * _hann(i, ln) * math.sin(2 * math.pi * f * i / rate)
                if side in (0, 2):
                    left[pos + i] += v
                if side in (1, 2):
                    right[pos + i] += v
    return left, right


def gen_one_side(n, rate, side):
    """120 Hz pulsing hum (1 s on / 0.5 s off with soft edges) on one actuator only."""
    sig, period, on = [0.0] * n, int(1.5 * rate), int(1.0 * rate)
    for i in range(n):
        k = i % period
        if k < on:
            sig[i] = 0.8 * min(1.0, k / (0.05 * rate), (on - k) / (0.05 * rate)) * math.sin(2 * math.pi * 120 * i / rate)
    zero = [0.0] * n
    return (sig, zero) if side == "left" else (zero, sig)


def generate(name, seconds, freq=150.0, shape=None):
    n, rate = int(seconds * H.SAMPLE_RATE), H.SAMPLE_RATE
    if name == "tone":
        return gen_tone(n, rate, freq, shape or "sine")
    if name == "kick":
        return gen_kick(n, rate, freq, shape or "square")
    if name == "pulse":
        return gen_pulse(n, rate)
    if name == "sweep":
        return gen_sweep(n, rate)
    if name == "heartbeat":
        return gen_heartbeat(n, rate)
    if name == "rain":
        return gen_rain(n, rate)
    if name in ("left", "right"):
        return gen_one_side(n, rate, name)
    raise ValueError(name)


def build_reports(name, seconds, gain, variant, double, buf, sign="s8", freq=150.0, shape=None, stream=None):
    """-> list of (report_bytes) for the whole pattern, plus peak value, ending with silent frames."""
    lf, rf = generate(name, seconds, freq, shape)
    per = H.FRAME_SAMPLES * (2 if double else 1)
    ls = [H.to_s8(v, gain) for v in lf]
    rs = [H.to_s8(v, gain) for v in rf]
    pad = (-len(ls)) % per
    ls += [0] * pad
    rs += [0] * pad
    # a few silent frames so the voice coils stop cleanly (also the "stop" tail); silence is 0 (s8) / 128 (u8)
    ls += [0] * (4 * per)
    rs += [0] * (4 * per)
    if stream is None:
        stream = H.HapticStream(variant=variant, buffer_len=buf, sign=sign)
    else:
        stream.variant, stream.buffer_len, stream.sign = variant, buf, sign
    reports = [stream.next_report(ls[i:i + per], rs[i:i + per]) for i in range(0, len(ls), per)]
    peak = max(max(abs(v) for v in ls), max(abs(v) for v in rs))
    return reports, peak


# ---------------------------------------------------------------- timing
# Pacer lives in the core now (ps5joystick/core/haptics_engine.py), imported above.


# ---------------------------------------------------------------- device (shared, write-only)
class SharedBT:
    """Write-only, share-read/write handle to the Bluetooth DualSense (does not conflict with the app's read handle)."""

    def __init__(self):
        from ps5joystick.core import winhid as w
        self.w = w
        self.h = None
        busy = 0
        for p in w.list_hid_paths():
            if "usbip" in p.lower() or "vhci" in p.lower():
                continue
            probe = w.open_path(p, 0, w.FILE_SHARE_RW)      # access 0: never conflicts, enough for attributes/caps
            if probe is None:
                continue
            ok = w.is_dualsense_handle(probe)
            caps = w.get_caps(probe) if ok else None
            w.close_handle(probe)
            if not ok or caps.InputReportByteLength == 64:    # USB pad has 64-byte input reports
                continue
            h = w.open_path(p, w.GENERIC_WRITE, w.FILE_SHARE_RW)
            if h is None:
                busy += 1
                continue
            self.h, self.caps, self.path = h, caps, p
            self.out_len = max(caps.OutputReportByteLength, H.REPORT_LEN)
            return
        if busy:
            raise SystemExit("DualSense по Bluetooth найден, но открыт приложением эксклюзивно (запрет записи). "
                             "Закрой приложение или включи в нём общий доступ и повтори.")
        raise SystemExit("DualSense по Bluetooth не найден (отключи USB-кабель, нажми PS).")

    def write(self, report):
        w = self.w
        data = H.pad_for_windows(report, self.out_len)
        buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        n = w.wt.DWORD()
        if not w.kernel32.WriteFile(self.h, buf, len(data), ctypes.byref(n), None):
            raise OSError(f"WriteFile failed: {ctypes.get_last_error()}")

    def close(self):
        self.w.close_handle(self.h)
        self.h = None


# ---------------------------------------------------------------- main
def effective_buf(args, variant):
    """The anyps5 variant wants queue depth 16 unless --buf was given explicitly."""
    if variant == H.VARIANT_ANYPS5 and args.buf == H.DEFAULT_BUFFER_LEN:
        return H.ANYPS5_BUFFER_LEN
    return args.buf


def send_setup(dev, stream, args, label=""):
    """0x32 audio-control block (DS5Dongle on connect) + 0x31 setup (AnyPS5): power reduction 0, low-pass on."""
    ctl = H.build_audio_control_report(stream.take_seq())
    st = H.build_setup_report(stream.take_seq())
    if args.dry_run:
        print(f"  setup{label}: 0x32 control {ctl[:6].hex()}... crc ok={H.check_crc(ctl)}")
        print(f"  setup{label}: 0x31 state ({len(st)} B) {st.hex()} crc ok={H.check_crc(st)}", flush=True)
        return
    dev.write(ctl)
    time.sleep(0.02)
    dev.write(st)
    time.sleep(0.05)
    print(f"  setup{label}: 0x32 control + 0x31 (power reduction 0, low-pass on) sent", flush=True)


def run_reports(reports, period, dev, pacer):
    t0 = time.perf_counter()
    nxt = t0
    worst_late = worst_write = 0.0
    try:
        for r in reports:
            pacer.wait_until(nxt)
            now = time.perf_counter()
            worst_late = max(worst_late, now - nxt)
            dev.write(r)
            worst_write = max(worst_write, time.perf_counter() - now)
            nxt += period
            if time.perf_counter() - nxt > 4 * period:      # fell behind (e.g. stalled) - resync, don't burst
                nxt = time.perf_counter()
    finally:
        print(f"  done in {time.perf_counter() - t0:.2f} s, worst wake lateness {worst_late * 1000:.2f} ms, "
              f"worst WriteFile {worst_write * 1000:.2f} ms", flush=True)


def play(name, args, dev, pacer, stream, *, variant=None, sign=None, seconds=None, shape=None):
    variant, sign = variant or args.variant, sign or args.sign
    seconds = args.seconds if seconds is None else seconds
    double = args.double and variant == H.VARIANT_DONGLE
    reports, peak = build_reports(name, seconds, args.gain, variant, double, effective_buf(args, variant), sign,
                                  args.freq, shape or args.shape, stream)
    period = H.FRAME_PERIOD_S * (2 if double else 1)
    if args.dry_run:
        print(f"[{name}] {variant}/{sign} {len(reports)} reports, {len(reports[0])} bytes, period {period * 1000:.3f} ms "
              f"({1 / period:.1f}/s), duration {len(reports) * period:.2f} s, peak {peak}/127, "
              f"crc ok={all(H.check_crc(r) for r in reports)}")
        print("  first:", reports[0].hex()[:60], "...", flush=True)
        return
    print(f"[{name}] playing {len(reports)} reports, {seconds:.1f} s ...", flush=True)
    run_reports(reports, period, dev, pacer)


def run_matrix(args, dev, pacer, stream):
    print(f"Матрица: {len(MATRIX)} вариантов по {MATRIX_SECONDS:.0f} с, пауза {MATRIX_GAP} с. "
          f"Запомни номер, где чувствуется СИЛЬНЕЕ всего.", flush=True)
    for i, (variant, sign, setup) in enumerate(MATRIX, 1):
        print(f"Вариант {i}: {variant}, {sign}, setup {'on' if setup else 'off'}", flush=True)
        if setup:
            send_setup(dev, stream, args, f" #{i}")
        play("tone", args, dev, pacer, stream, variant=variant, sign=sign, seconds=MATRIX_SECONDS,
             shape=args.shape or "square")
        if not args.dry_run:
            pacer.sleep(MATRIX_GAP)
    print("Матрица закончена.", flush=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pattern", choices=PATTERNS + ("all", "matrix"))
    ap.add_argument("--seconds", type=float, default=4.0)
    ap.add_argument("--gain", type=float, default=1.0)
    ap.add_argument("--variant", choices=H.VARIANTS, default=H.VARIANT_DONGLE)
    ap.add_argument("--sign", choices=H.SIGNS, default=H.SIGN_S8, help="sample encoding: s8 (silence 0) or u8 (silence 128)")
    ap.add_argument("--freq", type=float, default=150.0, help="tone/kick/matrix frequency, Hz (voice coils: ~80-300)")
    ap.add_argument("--shape", choices=("sine", "square"), default=None, help="tone/kick waveform (matrix: square)")
    ap.add_argument("--setup", action=argparse.BooleanOptionalAction, default=True,
                    help="send 0x31 setup (motor power reduction 0, haptic low-pass) before streaming (default on)")
    ap.add_argument("--double", action="store_true", help="2 frames per report (dongle variant only)")
    ap.add_argument("--buf", type=int, default=H.DEFAULT_BUFFER_LEN)
    ap.add_argument("--dry-run", action="store_true", help="build packets and print stats, do not open the device")
    args = ap.parse_args(argv)
    if args.double and args.variant != H.VARIANT_DONGLE:
        ap.error("--double needs --variant dongle")
    names = PATTERNS if args.pattern == "all" else (args.pattern,)

    dev = pacer = None
    stream = H.HapticStream(args.variant, args.buf, sign=args.sign)
    setup_sent = False
    try:
        if not args.dry_run:
            dev = SharedBT()
            print(f"Открыт: {dev.path[:60]}... (out report {dev.out_len} B)")
            pacer = Pacer()
        if args.pattern == "matrix":
            setup_sent = True          # matrix sends the setup itself for its "on" half
            run_matrix(args, dev, pacer, stream)
        else:
            if args.setup:
                send_setup(dev, stream, args)
                setup_sent = True
            for i, name in enumerate(names):
                play(name, args, dev, pacer, stream)
                if not args.dry_run and i < len(names) - 1:
                    pacer.sleep(0.5)
    except KeyboardInterrupt:
        print("\nCtrl+C - останавливаю")
        if dev:
            try:
                z = [0] * H.FRAME_SAMPLES
                for _ in range(6):
                    dev.write(stream.next_report(z, z))
                    time.sleep(H.FRAME_PERIOD_S)
            except OSError:
                pass
    finally:
        if dev and setup_sent:
            try:        # neutral 0x31 (no valid flags): the bridge / app sends its own state anyway
                dev.write(H.build_restore_report(stream.take_seq()))
            except OSError:
                pass
        elif args.dry_run and setup_sent:
            r = H.build_restore_report(0)
            print(f"  restore: 0x31 ({len(r)} B) crc ok={H.check_crc(r)}")
        if pacer:
            pacer.close()
        if dev:
            dev.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
