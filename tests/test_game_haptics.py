"""Stage 2 (0.4.0): game haptics - descriptors, HID-only identity, UAC requests, ISO wire format and real-time
completion, channel extraction, jitter buffer, engine integration."""
import hashlib
import math
import os
import socket
import struct
import sys
import threading
import time
import unittest
from array import array

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ps5joystick.core import audio_test  # noqa: E402
from ps5joystick.core import game_haptics as G  # noqa: E402
from ps5joystick.core import usb_audio as ua  # noqa: E402
from ps5joystick.core import usbip_server as us  # noqa: E402
from ps5joystick.core.haptics_engine import HapticsEngine  # noqa: E402

# ---- what the 0.3.0 HID-only device looked like (captured before the 0.4.0 changes)
GOLD_CONFIG = "0902290001010080fa0904000002030000000921110100012211010705840340000107050303400001"
GOLD_DEVICE = "12010002000000404c05e60c000101020001"
GOLD_HIDDESC = "092111010001221101"
GOLD_REPORT_SHA = "7587a72ee49550f24da50cbbad203742a0eb9aefbb753c2aaa5bedf8466c0d33"
GOLD_STRUCT_TAIL = "054c0ce60100000000010101"
REAL_CONFIG_SHA = None   # computed from the bytes below; the real one is checked field by field


def make_server(game=False, **kw):
    srv = us.VirtualDualSense(lambda d: None, lambda r: None, lambda d: False, host="127.0.0.1", port=0,
                              game_haptics=game, **kw)
    srv.start()
    return srv, srv._srv.getsockname()[1]


class Client:
    """Minimal USB/IP client (what usbip-win2 does)."""

    def __init__(self, port):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.seq = 0

    def recv(self, n):
        b = b""
        while len(b) < n:
            c = self.s.recv(n - len(b))
            if not c:
                raise ConnectionError
            b += c
        return b

    def devlist(self):
        self.s.sendall(struct.pack(">HHI", 0x0111, 0x8005, 0))
        hdr = self.recv(12)
        n = struct.unpack(">I", hdr[8:])[0]
        dev = self.recv(312)
        nif = dev[-1]
        return hdr, dev, self.recv(4 * nif)

    def import_(self):
        self.s.sendall(struct.pack(">HHI", 0x0111, 0x8003, 0) + b"1-1".ljust(32, b"\0"))
        hdr = self.recv(8)
        return hdr, self.recv(312)

    def submit(self, ep, direction, data=b"", tlen=None, setup=b"\0" * 8, nop=0, descs=b"", sframe=0, flags=0):
        self.seq += 1
        tl = len(data) if tlen is None else tlen
        self.s.sendall(struct.pack(">IIIIIIiiiI", 1, self.seq, 0x10001, direction, ep, flags, tl, sframe,
                                   nop, 1) + setup + data + descs)
        return self.seq

    def reply(self):
        h = self.recv(48)
        cmd, seq = struct.unpack(">II", h[:8])
        status, actual, sf, nop, err = struct.unpack(">iiiii", h[20:40])
        return cmd, seq, status, actual, sf, nop, h

    def control(self, setup, data=b"", direction=1):
        seq = self.submit(0, direction, data, tlen=struct.unpack("<H", setup[6:8])[0], setup=setup)
        cmd, rseq, status, actual, sf, nop, h = self.reply()
        assert rseq == seq
        body = self.recv(actual) if direction == 1 and status == 0 else b""
        return status, body

    def close(self):
        self.s.close()


def iso_descs(n, size):
    return b"".join(struct.pack(">iiii", i * size, size, 0, 0) for i in range(n))


class TestDescriptors(unittest.TestCase):
    def test_real_config_structure(self):
        cfg = ua.FULL_CONFIG_REAL
        self.assertEqual(len(cfg), 227)
        self.assertEqual(struct.unpack("<H", cfg[2:4])[0], 227)
        self.assertEqual(cfg[4], 4)                       # 4 interfaces
        o, kinds, eps = 0, [], {}
        iface = None
        while o < len(cfg):
            ln, t = cfg[o], cfg[o + 1]
            self.assertGreater(ln, 1)
            if t == 4:
                iface = (cfg[o + 2], cfg[o + 3])
                kinds.append((cfg[o + 2], cfg[o + 3], cfg[o + 5], cfg[o + 6]))
            if t == 5:
                eps[(iface, cfg[o + 2])] = (cfg[o + 3], struct.unpack("<H", cfg[o + 4:o + 6])[0])
            o += ln
        self.assertEqual(o, 227)                          # descriptors tile the whole block
        self.assertEqual(kinds, [(0, 0, 1, 1), (1, 0, 1, 2), (1, 1, 1, 2), (2, 0, 1, 2), (2, 1, 1, 2), (3, 0, 3, 0)])
        self.assertEqual(eps[((1, 1), 0x01)], (0x09, 0x0188))      # ISO OUT adaptive, 392 B
        self.assertEqual(eps[((2, 1), 0x82)], (0x05, 0x00C4))      # ISO IN async, 196 B
        self.assertEqual(eps[((3, 0), 0x84)], (0x03, 64))
        self.assertEqual(eps[((3, 0), 0x03)], (0x03, 64))
        self.assertEqual(cfg[-16:-14], b"\x51\x01")               # real HID report descriptor length 337

    def test_full_config_differs_only_in_hid_length(self):
        real = ua.FULL_CONFIG_REAL
        mine = ua.full_config(len(us.REPORT_DESC))
        self.assertEqual(len(mine), 227)
        diff = [i for i in range(227) if mine[i] != real[i]]
        self.assertEqual(diff, [len(real) - 16])      # 0x0111 vs 0x0151: only the low byte differs
        self.assertEqual(mine[-15], real[-15])
        self.assertEqual(struct.unpack("<H", mine[-16:-14])[0], len(us.REPORT_DESC))
        self.assertEqual(ua.full_config(337), real)

    def test_full_config_served(self):
        srv, port = make_server(True)
        try:
            self.assertEqual(srv.config_desc, ua.full_config(len(us.REPORT_DESC)))
            cfg = srv.control(struct.pack("<BBHHH", 0x80, 6, 0x0200, 0, 255), b"")
            self.assertEqual(cfg, srv.config_desc)
            self.assertEqual(srv.control(struct.pack("<BBHHH", 0x80, 6, 0x0200, 0, 9), b""), cfg[:9])
        finally:
            srv.stop()

    def test_strings_and_device_same_in_both_modes(self):
        for game in (False, True):
            srv, port = make_server(game)
            try:
                self.assertEqual(srv.control(struct.pack("<BBHHH", 0x80, 6, 0x0100, 0, 18), b"").hex(), GOLD_DEVICE)
                self.assertEqual(srv.control(struct.pack("<BBHHH", 0x80, 6, 0x0301, 0x409, 255), b""),
                                 us.string_desc("Sony Interactive Entertainment"))
                self.assertEqual(srv.control(struct.pack("<BBHHH", 0x80, 6, 0x0302, 0x409, 255), b""),
                                 us.string_desc("DualSense Wireless Controller"))
                self.assertEqual(srv.control(struct.pack("<BBHHH", 0x80, 6, 0x0300, 0, 255), b""), bytes([4, 3, 9, 4]))
            finally:
                srv.stop()


class TestHidOnlyIdentical(unittest.TestCase):
    def test_constants_unchanged(self):
        self.assertEqual(us.CONFIG_DESC.hex(), GOLD_CONFIG)
        self.assertEqual(us.DEVICE_DESC.hex(), GOLD_DEVICE)
        self.assertEqual(us.HID_DESC.hex(), GOLD_HIDDESC)
        self.assertEqual(hashlib.sha256(us.REPORT_DESC).hexdigest(), GOLD_REPORT_SHA)

    def test_default_is_off(self):
        srv = us.VirtualDualSense(lambda d: None, lambda r: None, lambda d: False)
        self.assertFalse(srv.game_haptics)
        from ps5joystick.app.settings_store import DEFAULTS
        self.assertIs(DEFAULTS["game_haptics"], False)
        from ps5joystick.core.bridge import Bridge
        self.assertFalse(Bridge().game_haptics)

    def test_device_struct_and_devlist(self):
        srv, port = make_server(False)
        try:
            st = srv.usb_device_struct()
            self.assertEqual(len(st), 312)
            self.assertEqual(st[-12:].hex(), GOLD_STRUCT_TAIL)
            self.assertEqual(srv.devlist_interfaces(), bytes([3, 0, 0, 0]))
            c = Client(port)
            hdr, dev, ifs = c.devlist()
            self.assertEqual(hdr, struct.pack(">HHII", 0x0111, 5, 0, 1))
            self.assertEqual(dev, st)
            self.assertEqual(ifs, bytes([3, 0, 0, 0]))
            c.close()
        finally:
            srv.stop()

    def test_control_config_is_old_config(self):
        srv, port = make_server(False)
        try:
            self.assertEqual(srv.config_desc, us.CONFIG_DESC)
            c = Client(port)
            c.import_()
            st, body = c.control(struct.pack("<BBHHH", 0x80, 6, 0x0200, 0, 255))
            self.assertEqual(body.hex(), GOLD_CONFIG)
            # audio class / GET_INTERFACE are NOT handled in HID-only mode (stall, as in 0.3.0)
            st, _ = c.control(struct.pack("<BBHHH", 0x81, 10, 0, 1, 1))
            self.assertEqual(st, -32)
            c.close()
        finally:
            srv.stop()

    def test_iso_in_hid_only_mode_is_stalled_like_before(self):
        srv, port = make_server(False)
        try:
            c = Client(port)
            c.import_()
            seq = c.submit(1, 0, b"\0" * 384, nop=2, descs=iso_descs(2, 192))
            cmd, rseq, status, actual, sf, nop, h = c.reply()
            self.assertEqual((rseq, status, nop), (seq, -32, 0))
            c.close()
        finally:
            srv.stop()


class TestFullDevice(unittest.TestCase):
    def test_devlist_and_import_struct(self):
        srv, port = make_server(True)
        try:
            c = Client(port)
            hdr, dev, ifs = c.devlist()
            self.assertEqual(dev[-1], 4)
            self.assertEqual(ifs, bytes([1, 1, 0, 0, 1, 2, 0, 0, 1, 2, 0, 0, 3, 0, 0, 0]))
            c.close()
            c = Client(port)
            hdr, dev = c.import_()
            self.assertEqual(hdr, struct.pack(">HHI", 0x0111, 3, 0))
            self.assertEqual(dev[-12:], bytes.fromhex("054c0ce6010000000001" "0104"))
            c.close()
        finally:
            srv.stop()

    def test_interface_requests(self):
        seen = []
        srv, port = make_server(True, on_interface=lambda i, a: seen.append((i, a)))
        try:
            c = Client(port)
            c.import_()
            get_if = lambda i: c.control(struct.pack("<BBHHH", 0x81, 10, 0, i, 1))
            set_if = lambda i, a: c.control(struct.pack("<BBHHH", 0x01, 11, a, i, 0), direction=0)
            self.assertEqual(get_if(1), (0, b"\0"))
            self.assertEqual(set_if(1, 1)[0], 0)
            self.assertEqual(get_if(1), (0, b"\x01"))
            self.assertEqual(set_if(2, 1)[0], 0)
            self.assertEqual(set_if(1, 2)[0], -32)         # no such alt setting
            self.assertEqual(set_if(0, 1)[0], -32)
            self.assertEqual(set_if(3, 1)[0], -32)
            self.assertEqual(set_if(1, 0)[0], 0)
            self.assertEqual(get_if(1), (0, b"\0"))
            self.assertEqual(seen, [(1, 1), (2, 1), (1, 0)])
            c.close()
        finally:
            srv.stop()

    def test_hid_still_works_on_interface_3(self):
        got = []
        srv = us.VirtualDualSense(got.append, lambda r: bytes([r]) + b"\x55" * FEATURE_SIZE(r), lambda d: True,
                                  host="127.0.0.1", port=0, game_haptics=True)
        srv.start()
        port = srv._srv.getsockname()[1]
        try:
            c = Client(port)
            c.import_()
            rep = bytes([2]) + bytes(46)
            st, _ = c.control(struct.pack("<BBHHH", 0x21, 9, 0x0202, 3, 47), rep, direction=0)
            self.assertEqual(st, 0)
            self.assertEqual(got, [rep])
            st, body = c.control(struct.pack("<BBHHH", 0xA1, 1, 0x0305, 3, 41))
            self.assertEqual((st, body[:2]), (0, b"\x05\x55"))
            st, body = c.control(struct.pack("<BBHHH", 0x81, 6, 0x2200, 3, 300))
            self.assertEqual(body, us.REPORT_DESC)
            c.close()
        finally:
            srv.stop()


def FEATURE_SIZE(rid):
    from ps5joystick.core.reports import FEATURE_SIZES
    return FEATURE_SIZES[rid]


class TestUac(unittest.TestCase):
    def setUp(self):
        self.u = ua.UacState()

    def test_speaker_volume(self):
        u = self.u
        idx = (ua.ENT_SPK << 8)
        self.assertEqual(u.handle(0xA1, ua.GET_CUR, 0x0200, idx, b""), (True, b"\x00\x00"))
        self.assertEqual(u.handle(0xA1, ua.GET_MIN, 0x0200, idx, b""), (True, b"\x00\x9c"))   # -100 dB
        self.assertEqual(u.handle(0xA1, ua.GET_MAX, 0x0200, idx, b""), (True, b"\x00\x00"))
        self.assertEqual(u.handle(0xA1, ua.GET_RES, 0x0200, idx, b""), (True, b"\x00\x01"))
        ch = []
        u.on_change = lambda: ch.append(1)
        self.assertEqual(u.handle(0x21, ua.SET_CUR, 0x0200, idx, struct.pack("<h", -2560)), (True, None))
        self.assertEqual(u.spk_volume, -2560)
        self.assertEqual(u.handle(0xA1, ua.GET_CUR, 0x0200, idx, b""), (True, struct.pack("<h", -2560)))
        self.assertEqual(ch, [1])

    def test_mute_and_mic(self):
        u = self.u
        spk, mic = ua.ENT_SPK << 8, ua.ENT_MIC << 8
        self.assertEqual(u.handle(0xA1, ua.GET_CUR, 0x0100, spk, b""), (True, b"\x00"))
        u.handle(0x21, ua.SET_CUR, 0x0100, spk, b"\x01")
        self.assertEqual(u.handle(0xA1, ua.GET_CUR, 0x0100, spk, b""), (True, b"\x01"))
        self.assertEqual(u.handle(0xA1, ua.GET_CUR, 0x0200, mic, b""), (True, struct.pack("<h", 48 * 256)))
        self.assertEqual(u.handle(0xA1, ua.GET_MAX, 0x0200, mic, b""), (True, b"\x00\x30"))
        self.assertEqual(u.handle(0xA1, ua.GET_MIN, 0x0200, mic, b""), (True, b"\x00\x00"))
        self.assertEqual(u.handle(0xA1, ua.GET_RES, 0x0200, mic, b""), (True, b"\x7a\x00"))
        u.handle(0x21, ua.SET_CUR, 0x0200, mic, struct.pack("<h", 100))
        self.assertEqual(u.mic_volume, 100)
        self.assertEqual(u.mic_mute, 0)

    def test_sampling_frequency_and_errors(self):
        u = self.u
        self.assertEqual(u.handle(0x22, ua.SET_CUR, 0x0100, 0x0001, b"\x80\xbb\x00"), (True, None))
        self.assertEqual(u.handle(0xA2, ua.GET_CUR, 0x0100, 0x0082, b""), (True, b"\x80\xbb\x00"))
        self.assertFalse(u.handle(0xA1, ua.GET_CUR, 0x0200, 7 << 8, b"")[0])      # unknown unit
        self.assertFalse(u.handle(0xA1, 0x85, 0x0200, ua.ENT_SPK << 8, b"")[0])   # unknown request
        self.assertFalse(u.handle(0x21, 0x02, 0x0200, ua.ENT_SPK << 8, b"")[0])   # SET_MIN is not allowed
        self.assertFalse(u.handle(0xA1, ua.GET_CUR, 0x0500, ua.ENT_SPK << 8, b"")[0])   # unknown control selector

    def test_through_server(self):
        srv, port = make_server(True)
        try:
            c = Client(port)
            c.import_()
            st, b = c.control(struct.pack("<BBHHH", 0xA1, ua.GET_MIN, 0x0200, ua.ENT_SPK << 8, 2))
            self.assertEqual((st, b), (0, b"\x00\x9c"))
            st, b = c.control(struct.pack("<BBHHH", 0x21, ua.SET_CUR, 0x0200, ua.ENT_SPK << 8, 2),
                              struct.pack("<h", -512), direction=0)
            self.assertEqual(st, 0)
            self.assertEqual(srv.uac.spk_volume, -512)
            st, b = c.control(struct.pack("<BBHHH", 0x22, ua.SET_CUR, 0x0100, 0x0001, 3), b"\x80\xbb\x00", direction=0)
            self.assertEqual(st, 0)
            st, b = c.control(struct.pack("<BBHHH", 0xA1, ua.GET_CUR, 0x0200, 9 << 8, 2))
            self.assertEqual(st, -32)
            c.close()
        finally:
            srv.stop()


class TestIsoWire(unittest.TestCase):
    def test_parse_build_roundtrip(self):
        raw = iso_descs(3, 384)
        d = ua.parse_iso_descs(raw, 3)
        self.assertEqual(d, [ua.IsoDesc(0, 384), ua.IsoDesc(384, 384), ua.IsoDesc(768, 384)])
        self.assertEqual(ua.build_iso_descs(d), raw)
        with self.assertRaises(ValueError):
            ua.parse_iso_descs(raw[:40], 3)

    def test_ret_submit_out(self):
        d = ua.echo_descs(ua.parse_iso_descs(iso_descs(3, 384), 3))
        msg = ua.build_ret_submit_iso(77, 1234, d)
        self.assertEqual(len(msg), 48 + 3 * 16)
        cmd, seq, devid, dirn, ep, status, actual, sf, nop, err = struct.unpack(">IIIIIiiiii", msg[:40])
        self.assertEqual((cmd, seq, devid, dirn, ep, status, actual, sf, nop, err), (3, 77, 0, 0, 0, 0, 1152, 1234, 3, 0))
        self.assertEqual(msg[40:48], bytes(8))
        back = ua.parse_iso_descs(msg[48:], 3)
        self.assertEqual([(x.offset, x.length, x.actual, x.status) for x in back],
                         [(0, 384, 384, 0), (384, 384, 384, 0), (768, 384, 384, 0)])

    def test_ret_submit_in_mic(self):
        d, data = ua.mic_silence(ua.parse_iso_descs(iso_descs(4, 196), 4))
        self.assertEqual(data, bytes(4 * 192))
        msg = ua.build_ret_submit_iso(5, 0, d, data)
        self.assertEqual(len(msg), 48 + 4 * 192 + 4 * 16)
        self.assertEqual(struct.unpack(">i", msg[24:28])[0], 4 * 192)
        back = ua.parse_iso_descs(msg[48 + 4 * 192:], 4)
        self.assertEqual([(x.offset, x.length, x.actual) for x in back],
                         [(i * 196, 196, 192) for i in range(4)])

    def test_mic_short_packet_and_split(self):
        d, data = ua.mic_silence([ua.IsoDesc(0, 100)])
        self.assertEqual((d[0].actual, len(data)), (100, 100))
        data = bytes(range(30))
        out = ua.split_out_packets(data, [ua.IsoDesc(0, 10), ua.IsoDesc(10, 8), ua.IsoDesc(20, 10)])
        self.assertEqual(out, data[0:10] + data[10:18] + data[20:30])


class TestIsoServer(unittest.TestCase):
    def test_paced_completion_audio_and_unlink(self):
        got = []
        srv, port = make_server(True, on_speaker=lambda b: got.append((time.perf_counter(), b)))
        try:
            c = Client(port)
            c.import_()
            c.control(struct.pack("<BBHHH", 0x01, 11, 1, 1, 0), direction=0)
            n_urbs, npk = 12, 5
            pkt = 384
            t0 = time.perf_counter()
            seqs = []
            for k in range(n_urbs):           # all at once, like a queued Windows stream
                data = b"".join(bytes([k]) * pkt for _ in range(npk))
                seqs.append(c.submit(1, 0, data, nop=npk, descs=iso_descs(npk, pkt), sframe=100 + k * npk))
            times = []
            for k in range(n_urbs):
                cmd, seq, status, actual, sf, nop, h = c.reply()
                times.append(time.perf_counter() - t0)
                self.assertEqual((cmd, seq, status, actual, sf, nop), (3, seqs[k], 0, npk * pkt, 100 + k * npk, npk))
                d = ua.parse_iso_descs(c.recv(16 * npk), npk)
                self.assertTrue(all(x.actual == pkt and x.status == 0 for x in d))
            # 12 URBs x 5 ms = 60 ms of audio: completions must be spread out, not delivered at once
            self.assertGreater(times[-1], 0.050)
            self.assertLess(times[-1], 0.120)
            gaps = [b - a for a, b in zip(times, times[1:])]
            self.assertGreater(min(gaps), 0.002)
            self.assertLess(max(gaps), 0.012)
            # audio arrives in order, one chunk per URB, spread over the playout time as well
            self.assertEqual([b[1] for b in got], [bytes([k]) * pkt * npk for k in range(n_urbs)])
            self.assertGreater(got[-1][0] - got[0][0], 0.040)
            self.assertEqual(srv.stats["iso_out_packets"], n_urbs * npk)

            # UNLINK of a still pending ISO URB: -ECONNRESET, and no RET_SUBMIT for it afterwards
            victim = c.submit(1, 0, bytes(npk * pkt), nop=npk, descs=iso_descs(npk, pkt))
            victim2 = c.submit(1, 0, bytes(npk * pkt), nop=npk, descs=iso_descs(npk, pkt))
            c.seq += 1
            c.s.sendall(struct.pack(">IIIII", 2, c.seq, 0x10001, 0, 1) + struct.pack(">I", victim2) + bytes(24))
            replies = []
            c.s.settimeout(1.0)
            for _ in range(3):
                try:
                    cmd, seq, status, *_ = c.reply()
                except socket.timeout:
                    break
                replies.append((cmd, seq, status))
                if cmd == 3:
                    c.recv(16 * npk)
            self.assertIn((4, c.seq, -104), replies)
            self.assertIn((3, victim, 0), replies)
            self.assertNotIn(victim2, [r[1] for r in replies if r[0] == 3])
            self.assertEqual(srv.stats["iso_unlinked"], 1)
            c.close()
        finally:
            srv.stop()

    def test_mic_in_silence_paced(self):
        srv, port = make_server(True)
        try:
            c = Client(port)
            c.import_()
            t0 = time.perf_counter()
            for k in range(6):
                c.submit(2, 1, b"", tlen=196 * 4, nop=4, descs=iso_descs(4, 196))
            for k in range(6):
                cmd, seq, status, actual, sf, nop, h = c.reply()
                self.assertEqual((cmd, status, actual, nop), (3, 0, 4 * 192, 4))
                data = c.recv(actual)
                self.assertEqual(data, bytes(actual))
                d = ua.parse_iso_descs(c.recv(64), 4)
                self.assertEqual([x.actual for x in d], [192] * 4)
            self.assertGreater(time.perf_counter() - t0, 0.020)    # 6 x 4 ms
            c.close()
        finally:
            srv.stop()

    def test_alt_reset_when_client_leaves(self):
        seen = []
        srv, port = make_server(True, on_interface=lambda i, a: seen.append((i, a)))
        try:
            c = Client(port)
            c.import_()
            c.control(struct.pack("<BBHHH", 0x01, 11, 1, 1, 0), direction=0)
            c.close()
            for _ in range(50):
                if seen[-1] == (1, 0):
                    break
                time.sleep(0.02)
            self.assertEqual(seen[-1], (1, 0))
            self.assertEqual(srv.alt, [0, 0, 0, 0])
        finally:
            srv.stop()


class TestScheduler(unittest.TestCase):
    def test_order_cancel_and_stats(self):
        s = ua.IsoScheduler()
        out = []
        now = s.clock()
        s.add(1, now + 0.030, lambda: out.append(1))
        s.add(2, now + 0.010, lambda: out.append(2))
        s.add(3, now + 0.020, lambda: out.append(3))
        self.assertTrue(s.cancel(3))
        self.assertFalse(s.cancel(99))
        time.sleep(0.12)
        self.assertEqual(out, [2, 1])
        done, mean, mx, over = s.stats()
        self.assertEqual(done, 2)
        self.assertLess(mx, 0.010)
        self.assertFalse(s.cancel(1))                  # already completed
        s.stop()


class TestChannels(unittest.TestCase):
    def test_extract_ch3_ch4(self):
        frames = [(100 * i, -100 * i, 7 * i, -3 * i) for i in range(1, 9)]
        pcm = array("h", [v for f in frames for v in f])
        c3, c4 = G.extract_channels16(pcm)
        self.assertEqual(list(c3), [f[2] for f in frames])
        self.assertEqual(list(c4), [f[3] for f in frames])
        c3, c4 = G.extract_channels16(array("h", list(pcm) + [1, 2, 3]))      # trailing partial frame ignored
        self.assertEqual(len(c3), 8)

    def test_decode_little_endian(self):
        self.assertEqual(list(G.decode_pcm16(b"\x01\x00\xff\xff\x00\x80")), [1, -1, -32768])

    def test_sine_through_pipeline_and_peaks(self):
        st = G.GameHapticsStream()
        n = 48000 // 5
        data = array("h")
        for i in range(n):
            v = int(16384 * math.sin(2 * math.pi * 150 * i / 48000))
            data.extend((12000, 12000, v, -v // 2))               # ch1/2 loud (must be ignored), ch3 full, ch4 half
        st.feed_pcm(data.tobytes())
        self.assertEqual(st.peak3, max(data[2::4]))
        self.assertGreater(st.peak4, 8000)
        self.assertEqual(st.frames_in, n)
        self.assertEqual(st.bytes_in, n * 8)
        L, R = [], []
        while st.buffered() > 0:
            a, b = st.pull(32)
            L += a
            R += b
        tail = slice(len(L) // 2, None)
        self.assertAlmostEqual(max(L[tail]), 0.5, delta=0.06)
        self.assertAlmostEqual(min(R[tail]), -0.25, delta=0.04)   # -v/2: right is half amplitude, inverted
        self.assertAlmostEqual(max(R[tail]), 0.25, delta=0.04)

    def test_partial_frame_bytes_carried(self):
        st = G.GameHapticsStream()
        frame = struct.pack("<hhhh", 0, 0, 1000, -1000)
        raw = frame * 100
        st.feed_pcm(raw[:3])
        st.feed_pcm(raw[3:11])
        st.feed_pcm(raw[11:])
        self.assertEqual(st.frames_in, 100)
        self.assertEqual(st.bytes_in, 800)


class TestJitterBuffer(unittest.TestCase):
    def feed_ms(self, st, ms, amp=8000):
        data = array("h")
        for i in range(48 * ms):
            data.extend((0, 0, amp if (i // 160) % 2 else -amp, amp))
        st.feed_pcm(data.tobytes())

    def test_prefill_then_play_then_underrun(self):
        woke = []
        st = G.GameHapticsStream(wake=lambda: woke.append(1))
        self.assertFalse(st.active())
        self.feed_ms(st, 10)                       # 30 samples < PREFILL
        self.assertTrue(st.active())
        self.assertEqual(woke, [1])
        L, R = st.pull()
        self.assertEqual(L, [0.0] * 32)            # still priming
        self.assertEqual(st.buffered(), 30)
        self.feed_ms(st, 25)                       # now 105 >= PREFILL
        L, R = st.pull()
        self.assertTrue(any(L))
        self.assertEqual(woke, [1])                # woken only once
        while st.buffered() >= 32:
            st.pull()
        L, R = st.pull()                           # underrun: rest + zeros
        self.assertEqual(st.underruns, 1)
        self.assertEqual(L[-1], 0.0)

    def test_latency_bounded_by_dropping_oldest(self):
        st = G.GameHapticsStream()
        self.feed_ms(st, 500)                      # a 500 ms burst (stall on the USB side)
        self.assertLessEqual(st.buffered(), G.TRIM_AT)
        self.assertEqual(st.buffered(), G.TARGET)
        self.assertGreater(st.dropped, 1000)
        # continuous feeding in 1 ms packets while pulling at the engine's rate: stays within the bounds
        st = G.GameHapticsStream()
        mx = 0
        for i in range(1000):                      # 1 s of 1 ms packets, pulls every 10.667 ms (slightly slower sink)
            self.feed_ms(st, 1)
            if i % 12 == 0:
                st.pull()
            mx = max(mx, st.buffered())
        self.assertLessEqual(mx, G.TRIM_AT)
        self.assertGreater(st.dropped, 0)          # sink slower than source: oldest audio dropped, bounded

    def test_silence_goes_inactive_and_skips_work(self):
        st = G.GameHapticsStream()
        self.feed_ms(st, 100)
        for _ in range(60):
            st.pull()
        self.assertEqual(st.buffered(), 0)
        for _ in range(G.IDLE_FRAMES + 1):
            st.pull()
        self.assertFalse(st.active())
        # all-zero audio never wakes it and is skipped once the resampler state is flushed
        zeros = bytes(8 * 480)
        for _ in range(10):
            st.feed_pcm(zeros)
        self.assertFalse(st.active())
        self.assertEqual(st.buffered(), 0)

    def test_short_tail_is_flushed(self):
        st = G.GameHapticsStream()
        self.feed_ms(st, 10)                       # 30 samples, never reaches PREFILL
        time.sleep(0.03)
        L, R = st.pull()
        self.assertTrue(any(L) or any(R))


class FakeWriter:
    def __init__(self):
        self.frames = []
        self.setups = 0

    def write_haptic_frame(self, l, r, counter):
        self.frames.append((time.perf_counter(), max(map(abs, l)), max(map(abs, r))))
        return True

    def write_haptic_setup(self):
        self.setups += 1
        return True


def tone_bytes(ms, amp=20000, ch=2):
    data = array("h")
    for i in range(48 * ms):
        v = int(amp * math.sin(2 * math.pi * 150 * i / 48000))
        f = [0, 0, 0, 0]
        f[ch] = v
        data.extend(f)
    return data.tobytes()


def feed_realtime(e, total_ms, chunk_ms=10, ch=2, amp=20000):
    """Feed tone like the USB side does: chunk_ms of audio per chunk_ms of real time (catches up when late)."""
    t0 = time.perf_counter()
    fed = 0
    while fed < total_ms:
        due = int((time.perf_counter() - t0) * 1000) // chunk_ms * chunk_ms + chunk_ms
        due = min(due, total_ms)
        if due > fed:
            e.feed_game_audio(tone_bytes(due - fed, amp, ch))
            fed = due
        time.sleep(0.002)


class TestEngineIntegration(unittest.TestCase):
    def test_game_audio_streams_then_idles(self):
        w = FakeWriter()
        e = HapticsEngine(lambda: w)
        feed_realtime(e, 300)                            # 300 ms of tone, real time
        self.assertTrue(e.is_streaming())
        loud = [f for f in w.frames if f[1] > 20]
        self.assertGreater(len(loud), 10)
        self.assertTrue(all(f[2] == 0 for f in w.frames))       # tone only on channel 3 -> left only
        for f in loud:
            self.assertLessEqual(f[1], 127)
        # then silence: the engine stops by itself (tail only), no endless 0x32 traffic
        end = time.time() + 2.0
        while e.is_streaming() and time.time() < end:
            e.feed_game_audio(bytes(8 * 480))
            time.sleep(0.01)
        self.assertFalse(e.is_streaming())
        n = len(w.frames)
        time.sleep(0.15)
        self.assertEqual(len(w.frames), n)
        # a new sound starts a fresh stream
        feed_realtime(e, 120, ch=3)
        time.sleep(0.1)
        self.assertGreater(len(w.frames), n)
        e.shutdown()

    def test_cadence_is_10_667_ms(self):
        w = FakeWriter()
        e = HapticsEngine(lambda: w)
        feed_realtime(e, 600)
        e.shutdown()
        t = [f[0] for f in w.frames]
        self.assertGreater(len(t), 30)
        d = [b - a for a, b in zip(t, t[1:])]
        self.assertAlmostEqual(sum(d) / len(d), 0.010667, delta=0.0015)

    def test_off_and_gain(self):
        w = FakeWriter()
        e = HapticsEngine(lambda: w)
        e.configure(False)
        feed_realtime(e, 200)
        time.sleep(0.05)
        self.assertEqual(w.frames, [])
        self.assertFalse(e.is_streaming())
        e.configure(True, 50)
        feed_realtime(e, 300)
        e.shutdown()
        peak = max(f[1] for f in w.frames)
        self.assertGreater(peak, 20)
        self.assertLessEqual(peak, 42)                   # 20000/32768 * 127 * 0.5 = ~39
        w2 = FakeWriter()
        e2 = HapticsEngine(lambda: w2)
        e2.configure(True, 0)
        feed_realtime(e2, 200)
        e2.shutdown()
        self.assertEqual(max([f[1] for f in w2.frames] or [0]), 0)

    def test_mixes_with_clips(self):
        from ps5joystick.core import haptic_clips as C
        w = FakeWriter()
        e = HapticsEngine(lambda: w)
        e.play(C.get_clip("click"))
        feed_realtime(e, 150, ch=3)
        e.shutdown()
        self.assertTrue(any(f[1] > 0 for f in w.frames) and any(f[2] > 0 for f in w.frames))

    def test_shutdown_clears_game_stream(self):
        w = FakeWriter()
        e = HapticsEngine(lambda: w)
        e.feed_game_audio(tone_bytes(100))
        e.shutdown()
        self.assertFalse(e.game.active())
        self.assertEqual(e.game.buffered(), 0)


class TestMisc(unittest.TestCase):
    def test_parse_ports(self):
        text = """Imported USB devices
====================
Port 01: device in use at Full Speed(12Mbps)
         Sony Corp. : DualSense wireless controller (PS5) (054c:0ce6)
           -> usbip://127.0.0.1:3240/1-1
           -> remote bus/dev: 001/001
Port 03: device in use at Full Speed(12Mbps)
         Sony Corp. : DualSense wireless controller (PS5) (054c:0ce6)
           -> usbip://127.0.0.1:3241/1-1
Port 04: device in use at High Speed(480Mbps)
         Some : Other
           -> usbip://192.168.1.5:3240/2-3
"""
        self.assertEqual(us.parse_ports(text), [(1, "127.0.0.1:3240", "1-1"), (3, "127.0.0.1:3241", "1-1"),
                                                (4, "192.168.1.5:3240", "2-3")])
        self.assertEqual(us.our_ports(text), [1])
        self.assertEqual(us.our_ports(text, port=3241), [3])
        self.assertEqual(us.our_ports(text, host="192.168.1.5"), [4])
        self.assertEqual(us.our_ports("Imported USB devices\n====\n"), [])

    def test_detach_own_never_uses_all(self):
        from unittest import mock
        calls = []

        class R:
            def __init__(self, out=""):
                self.stdout, self.stderr, self.returncode = out, "", 0

        def fake_run(cmd, **kw):
            calls.append(cmd[1:])
            if cmd[1] == "port":
                return R("Port 02: device in use\n  -> usbip://127.0.0.1:3240/1-1\nPort 05: x\n  -> usbip://1.2.3.4:3240/1-1\n")
            return R()
        with mock.patch.object(us.subprocess, "run", fake_run):
            self.assertEqual(us.detach_own(), [2])
        self.assertEqual(calls, [["port"], ["detach", "-p", "2"]])
        self.assertFalse(any("--all" in c or "--stop-all" in c for c in calls))

    def test_attach_args_for_other_port(self):
        from unittest import mock
        calls = []

        class R:
            stdout, stderr, returncode = "ok", "", 0
        with mock.patch.object(us.subprocess, "run", lambda cmd, **kw: calls.append(cmd) or R()), \
                mock.patch.object(us.time, "sleep"):
            us.attach()
            us.attach("127.0.0.1", 3241)
        self.assertNotIn("-t", calls[0][:3])
        self.assertEqual(calls[1][1:3], ["-t", "3241"])

    def test_test_tone_pcm(self):
        pcm = audio_test.make_test_pcm()
        a = array("h")
        a.frombytes(pcm)
        self.assertEqual(len(a) % 4, 0)
        ch = [a[i::4] for i in range(4)]
        self.assertEqual(max(map(abs, ch[0])) + max(map(abs, ch[1])), 0)     # speaker channels silent
        self.assertGreater(max(ch[2]), 20000)
        self.assertGreater(max(ch[3]), 20000)
        n = len(ch[2])
        third = n // 3
        self.assertGreater(max(map(abs, ch[2][:third // 2])), 1000)           # L burst first: ch3 sounds, ch4 does not
        self.assertEqual(max(map(abs, ch[3][:third // 2])), 0)
        # the pipeline sees the same: ch3 / ch4 peaks
        st = G.GameHapticsStream()
        st.feed_pcm(pcm)
        self.assertGreater(st.peak3, 20000)
        self.assertGreater(st.peak4, 20000)

    def test_wave_format_size(self):
        import ctypes
        self.assertEqual(ctypes.sizeof(audio_test.WAVEFORMATEXTENSIBLE), 40)
        f = audio_test._format()
        self.assertEqual((f.nChannels, f.nSamplesPerSec, f.wBitsPerSample, f.nBlockAlign, f.nAvgBytesPerSec),
                         (4, 48000, 16, 8, 384000))

    def test_bridge_flag_and_callbacks(self):
        from ps5joystick.core.bridge import Bridge
        b = Bridge(game_haptics=True)
        b.haptics._get_writer = lambda: FakeWriter()
        self.assertTrue(b.game_haptics)
        b._server.on_speaker_cb(tone_bytes(10))               # reaches the haptics engine's stream
        self.assertTrue(b.haptics.game.active())
        b._on_interface(1, 0)
        self.assertFalse(b.haptics.game.active())
        b.haptics.shutdown()

    def test_toggle_detaches_only_own_port_then_attaches(self):
        from unittest import mock
        from ps5joystick.core import bridge as bridge_mod
        b = bridge_mod.Bridge()
        b._running, b._bt = True, object()
        order = []
        with mock.patch.object(bridge_mod.usbip_server, "detach_own", side_effect=lambda h, p: order.append(("own", h, p)) or [2]),                 mock.patch.object(bridge_mod.usbip_server, "attach", side_effect=lambda h, p: order.append(("attach", h, p))),                 mock.patch.object(bridge_mod.usbip_server, "detach", side_effect=lambda: order.append(("ALL",))):
            b.apply_game_haptics(True)
            self.assertTrue(b.game_haptics)
            self.assertEqual(b._server.config_desc, ua.full_config(len(us.REPORT_DESC)))
            b.apply_game_haptics(False)
            self.assertFalse(b.game_haptics)
            self.assertEqual(b._server.config_desc, us.CONFIG_DESC)
            b._bt = None                                  # no controller: detach only, no attach
            b.apply_game_haptics(True)
        self.assertEqual(order, [("own", "127.0.0.1", 3240), ("attach", "127.0.0.1", 3240)] * 2 + [("own", "127.0.0.1", 3240)])
        b._bt = None
        b.haptics.shutdown()


if __name__ == "__main__":
    unittest.main()
