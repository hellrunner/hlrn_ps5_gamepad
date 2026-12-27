import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ps5joystick.core import haptics_bt as H  # noqa: E402


def sax_crc32(data: bytes) -> int:
    """Bit-by-bit port of SAxense.c crc32() (state ~0xEADA2D49 == state after the 0xA2 seed byte)."""
    crc = ~0xEADA2D49 & 0xFFFFFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ (0xEDB88320 & -(crc & 1) & 0xFFFFFFFF)
    return ~crc & 0xFFFFFFFF


L32 = [(i * 7) % 256 - 128 for i in range(32)]
R32 = [127 - (i * 5) % 256 for i in range(32)]


class TestReport(unittest.TestCase):
    def test_length_and_id(self):
        for variant in H.VARIANTS:
            r = H.build_haptic_report(3, L32, R32, 9, variant=variant)
            self.assertEqual(len(r), 142)
            self.assertEqual(r[0], 0x32)
            self.assertEqual(r[1], 0x30)

    def test_crc_matches_saxense_algorithm(self):
        for variant in H.VARIANTS:
            r = H.build_haptic_report(5, L32, R32, 200, variant=variant)
            self.assertEqual(int.from_bytes(r[-4:], "little"), sax_crc32(r[:-4]))
            self.assertTrue(H.check_crc(r))
            bad = bytearray(r)
            bad[20] ^= 1
            self.assertFalse(H.check_crc(bytes(bad)))

    def test_crc_seed_state(self):
        import zlib
        # raw CRC state after the 0xA2 seed byte == SAxense's initial value ~0xEADA2D49
        self.assertEqual(zlib.crc32(bytes([0xA2])) ^ 0xFFFFFFFF, ~0xEADA2D49 & 0xFFFFFFFF)
        self.assertEqual(H.crc32_bt(b""), sax_crc32(b""))

    def test_dongle_layout(self):
        r = H.build_haptic_report(1, L32, R32, 0x42)
        self.assertEqual(r[2:10], bytes([0x91, 0x04, 0x66, 48, 48, 0x42, 0x92, 0x40]))
        pcm = r[10:74]
        self.assertEqual(pcm[0::2], bytes(v & 0xFF for v in L32))
        self.assertEqual(pcm[1::2], bytes(v & 0xFF for v in R32))
        self.assertEqual(r[74:138], bytes(64))

    def test_sax_layout(self):
        r = H.build_haptic_report(0, L32, R32, 7, variant="sax")
        self.assertEqual(r[2:13], bytes([0x91, 0x07, 0xFE, 0, 0, 0, 0, 0xFF, 7, 0x92, 0x40]))
        self.assertEqual(r[13:77][0::2], bytes(v & 0xFF for v in L32))
        self.assertEqual(r[77:138], bytes(61))

    def test_double_frame(self):
        l, rr = L32 * 2, R32 * 2
        r = H.build_haptic_report(2, l, rr, 0)
        self.assertEqual(r[8], 0xD2)
        self.assertEqual(r[9], 0x40)
        self.assertEqual(len(r[10:138]), 128)
        self.assertEqual(r[10:138][1::2], bytes(v & 0xFF for v in rr))
        self.assertTrue(H.check_crc(r))
        with self.assertRaises(ValueError):
            H.build_haptic_report(2, l, rr, variant="sax")

    def test_bad_input(self):
        with self.assertRaises(ValueError):
            H.build_haptic_report(0, [0] * 31, [0] * 31)
        with self.assertRaises(ValueError):
            H.build_haptic_report(0, [0] * 32, [0] * 31)
        with self.assertRaises(ValueError):
            H.build_haptic_report(0, L32, R32, variant="nope")

    def test_clamp_and_packing(self):
        r = H.build_haptic_report(0, [999] + [0] * 31, [-999] + [0] * 31)
        self.assertEqual(r[10], 127)
        self.assertEqual(r[11], 0x80)   # -128 as unsigned byte

    def test_silence_and_stream(self):
        s = H.HapticStream()
        a = s.next_report([0] * 32, [0] * 32)
        b = s.next_report([0] * 64, [0] * 64)
        c = s.next_report([0] * 32, [0] * 32)
        self.assertEqual((a[1] >> 4, b[1] >> 4, c[1] >> 4), (0, 1, 2))
        self.assertEqual((a[7], b[7], c[7]), (0, 1, 3))
        self.assertEqual(H.build_silence_report(0)[10:74], bytes(64))

    def test_pad(self):
        r = H.build_haptic_report(0, L32, R32)
        p = H.pad_for_windows(r, 547)
        self.assertEqual(len(p), 547)
        self.assertEqual(p[:142], r)
        self.assertEqual(p[142:], bytes(405))


class TestSignAndSetup(unittest.TestCase):
    def test_u8_offset(self):
        r = H.build_haptic_report(0, [-128, 0, 127] + [0] * 29, [127, -1, 0] + [0] * 29, sign="u8")
        self.assertEqual(list(r[10:16]), [0, 255, 128, 127, 255, 128])
        self.assertEqual(r[10 + 6:74], bytes([128]) * 58)           # silence is the centre, not 0
        self.assertTrue(H.check_crc(r))
        s = H.build_haptic_report(0, [-128, 0, 127] + [0] * 29, [127, -1, 0] + [0] * 29)
        self.assertEqual(list(s[10:16]), [0x80, 0x7F, 0, 0xFF, 127, 0])
        self.assertEqual(H.sample_byte(999, "u8"), 255)
        with self.assertRaises(ValueError):
            H.sample_byte(0, "x")

    def test_stream_sign_and_take_seq(self):
        st = H.HapticStream(sign="u8", seq=14)
        self.assertEqual(st.take_seq(), 14)
        r = st.next_report([0] * 32, [0] * 32)
        self.assertEqual(r[1] >> 4, 15)
        self.assertEqual(r[10:74], bytes([128]) * 64)
        self.assertEqual(st.seq, 0)

    def test_anyps5_variant(self):
        r = H.build_haptic_report(1, L32, R32, 5, variant="anyps5", buffer_len=16)
        self.assertEqual(r[2:13], bytes([0x91, 0x07, 0xFE, 16, 16, 16, 16, 16, 5, 0x92, 0x40]))
        self.assertTrue(H.check_crc(r))

    def test_setup_report(self):
        r = H.build_setup_report(3)
        self.assertEqual(len(r), 78)
        self.assertEqual(r[:3], bytes([0x31, 0x30, 0x10]))
        self.assertEqual(r[3], 0x00)                 # valid_flag0 stays 0 (rumble bits would leave audio mode)
        self.assertEqual(r[4], 0x62)                 # valid_flag1 = 0x02 | 0x20 | 0x40
        self.assertEqual(r[3 + 9], 0)                # haptic mute / power save off
        self.assertEqual(r[3 + 36], 0)               # motor power reduction 0
        self.assertEqual(r[3 + 39], 1)               # haptic low-pass on
        self.assertEqual(r[50:74], bytes(24))
        want = zlib_crc(bytes([0xA2]) + r[:74])
        self.assertEqual(int.from_bytes(r[74:], "little"), want)
        self.assertEqual(H.build_setup_report(3, power_reduction=3)[3 + 36], 3)

    def test_restore_and_audio_control(self):
        r = H.build_restore_report(1)
        self.assertEqual(r[3], 0)
        self.assertEqual(r[4], 0)
        self.assertEqual(r[3 + 39], 0)
        self.assertEqual(int.from_bytes(r[74:], 'little'), zlib_crc(bytes([0xA2]) + r[:74]))
        c = H.build_audio_control_report(2)
        self.assertEqual(len(c), 142)
        self.assertEqual(c[:5], bytes([0x32, 0x20, 0x91, 0x01, 0x02]))
        self.assertTrue(H.check_crc(c))
        self.assertEqual(H.build_audio_control_report(0, mic=True)[4], 0x03)


def zlib_crc(data):
    import zlib
    return zlib.crc32(data) & 0xFFFFFFFF


class TestToolPatterns(unittest.TestCase):
    def test_tone_kick_and_matrix(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
        import haptics_bt_test as T
        l, _ = T.generate("tone", 1.0, 150, "square")
        self.assertEqual(len(l), 3000)
        self.assertEqual(max(l), 1.0)
        k, _ = T.generate("kick", 1.0, 150, None)
        self.assertEqual(sum(1 for v in k if v), 4 * 60)             # 4 bursts/s x 20 ms @ 3 kHz
        self.assertEqual(len(T.MATRIX), 8)
        self.assertEqual(T.MATRIX[0], ("dongle", "s8", False))
        self.assertEqual(T.MATRIX[7], ("sax", "u8", True))
        reps, peak = T.build_reports("tone", 0.2, 1.0, "dongle", False, 48, "u8", 150, "square")
        self.assertEqual(peak, 127)
        self.assertTrue(all(H.check_crc(x) for x in reps))
        self.assertEqual(reps[-1][10:74], bytes([128]) * 64)         # u8 tail is centred silence


class TestResample(unittest.TestCase):
    def test_dc_and_length(self):
        r = H.Resampler48kTo3k()
        out = r.process([0.5] * 4800)
        self.assertEqual(len(out), 300 - 0)
        self.assertAlmostEqual(out[-1], 0.5, places=3)

    def test_chunked_equals_whole(self):
        sig = [math.sin(2 * math.pi * 150 * i / 48000) for i in range(4800)]
        whole = H.Resampler48kTo3k().process(sig)
        r = H.Resampler48kTo3k()
        parts = []
        for i in range(0, len(sig), 777):
            parts += r.process(sig[i:i + 777])
        self.assertEqual(len(whole), len(parts))
        for a, b in zip(whole, parts):
            self.assertAlmostEqual(a, b, places=9)

    def test_passband_and_alias_rejection(self):
        def peak(freq):
            sig = [math.sin(2 * math.pi * freq * i / 48000) for i in range(9600)]
            return max(abs(v) for v in H.Resampler48kTo3k().process(sig)[60:])
        self.assertGreater(peak(150), 0.95)
        self.assertLess(peak(2800), 0.05)   # would alias to 200 Hz without the low-pass

    def test_one_shot_and_extract(self):
        stereo = []
        for i in range(960):
            v = int(16000 * math.sin(2 * math.pi * 100 * i / 48000))
            stereo += [v, 0]
        l, r = H.resample_48k_stereo_to_s8(stereo, int16=True)
        self.assertEqual(len(l), 60)
        self.assertEqual(len(r), 60)
        self.assertTrue(max(l) > 20 and max(r) == 0)
        four = [1, 2, 3, 4, 5, 6, 7, 8]
        self.assertEqual(H.extract_channels(four, 4), ([3, 7], [4, 8]))


if __name__ == "__main__":
    unittest.main()
