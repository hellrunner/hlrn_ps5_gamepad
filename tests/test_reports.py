import os
import sys
import unittest
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ps5joystick.core import reports as R  # noqa: E402
from ps5joystick.core.device_state import DeviceState  # noqa: E402
from ps5joystick.core.usbip_server import CONFIG_DESC, REPORT_DESC  # noqa: E402


def usb_input(**kw):
    r = bytearray(64)
    r[0] = 0x01
    r[1:5] = bytes([kw.get("lx", 0x80), kw.get("ly", 0x80), kw.get("rx", 0x80), kw.get("ry", 0x80)])
    r[5], r[6] = kw.get("l2", 0), kw.get("r2", 0)
    r[8], r[9], r[10] = kw.get("b8", 0x08), kw.get("b9", 0), kw.get("b10", 0)
    r[53] = kw.get("bat", 0)
    return bytes(r)


class TestEffectTests(unittest.TestCase):
    def test_build_test_output(self):
        for kind in R.TEST_EFFECTS:
            r = R.build_test_output(kind)
            self.assertEqual(len(r), R.USB_OUT_LEN)
            self.assertEqual(r[0], 0x02)
            self.assertEqual(r[R.USB_OUT_FLAGS0] & (R.FLAG0_L2 | R.FLAG0_R2), R.FLAG0_L2 | R.FLAG0_R2)
            self.assertEqual(r[R.USB_OUT_L2:R.USB_OUT_L2 + 11], r[R.USB_OUT_R2:R.USB_OUT_R2 + 11])
            self.assertNotEqual(r[R.USB_OUT_R2], 0x05)
        with self.assertRaises(KeyError):
            R.build_test_output("nope")


class OutputTests(unittest.TestCase):
    def test_triggers_off_layout(self):
        t = R.TRIGGERS_OFF
        self.assertEqual(len(t), 48)
        self.assertEqual(t[0:3], bytes([0x02, 0x0C, 0x00]))
        self.assertEqual(t[11], 0x05)
        self.assertEqual(t[22], 0x05)
        self.assertEqual(t[3:11], bytes(8))
        self.assertEqual(t[33:], bytes(15))

    def test_bt_output_crc(self):
        common = bytes(R.make_common(R.RIGID, R.OFF, rgb=(1, 2, 3)))
        for seq in (0, 1, 15, 17):
            rep = R.build_bt_output(common, seq)
            self.assertEqual(len(rep), 78)
            self.assertEqual(rep[:3], bytes([0x31, (seq & 0x0F) << 4, 0x10]))
            self.assertEqual(rep[3:50], common)
            self.assertEqual(rep[50:74], bytes(24))
            expected = zlib.crc32(b"\xA2" + rep[:74]) & 0xFFFFFFFF
            self.assertEqual(int.from_bytes(rep[74:], "little"), expected)

    def test_bt_output_from_usb(self):
        rep = R.build_bt_output_from_usb(R.TRIGGERS_OFF, 2)
        self.assertEqual(rep[3:50], R.TRIGGERS_OFF[1:48])
        self.assertEqual(rep[1], 0x20)

    def test_feature_crc(self):
        usb = bytes([0x08]) + bytes(range(47))
        bt = R.build_bt_feature(usb)
        self.assertEqual(len(bt), 48 + 4)
        self.assertEqual(bt[:48], usb)
        self.assertEqual(int.from_bytes(bt[48:], "little"), zlib.crc32(b"\x53" + usb) & 0xFFFFFFFF)

    def test_make_common(self):
        c = R.make_common(right_trigger=R.RIGID, left_trigger=R.OFF, rgb=(9, 8, 7))
        self.assertEqual(len(c), 47)
        self.assertEqual(c[0], 0x0C)
        self.assertEqual(c[1], 0x04)
        self.assertEqual(bytes(c[10:13]), bytes(R.RIGID))
        self.assertEqual(c[21], 0x05)
        self.assertEqual(bytes(c[44:47]), bytes([9, 8, 7]))


class InputTests(unittest.TestCase):
    def test_bt_to_usb_and_back(self):
        usb = usb_input(lx=1, l2=200, r2=100, bat=0x1A)
        bt = R.usb_input_to_bt(usb, seq=5)
        self.assertEqual(len(bt), 78)
        self.assertTrue(R.bt_input_crc_ok(bt))
        self.assertEqual(R.bt_input_to_usb(bt), usb)
        self.assertEqual(R.bt_input_to_usb(bt), b"\x01" + bt[2:65])

    def test_non_full_bt_report_ignored(self):
        self.assertIsNone(R.bt_input_to_usb(bytes([0x01]) + bytes(9)))

    def test_parse_sticks_triggers_buttons(self):
        # b8 high nibble 0xA = cross + triangle; b9 0x81 = L1 + R3-side bit7; b10 0x05 = PS + mute
        st = R.parse_input(usb_input(lx=1, ly=2, rx=3, ry=4, l2=250, r2=7, b8=0xA8, b9=0x81, b10=0x05))
        self.assertEqual((st.lx, st.ly, st.rx, st.ry), (1, 2, 3, 4))
        self.assertEqual((st.l2, st.r2), (250, 7))
        self.assertEqual(st.hat, 8)
        self.assertTrue(st.pressed(R.BTN_CROSS))
        self.assertTrue(st.pressed(R.BTN_TRIANGLE))
        self.assertTrue(st.pressed(R.BTN_L1))
        self.assertTrue(st.pressed(R.BTN_R3))
        self.assertTrue(st.pressed(R.BTN_PS))
        self.assertTrue(st.pressed(R.BTN_MUTE))
        self.assertFalse(st.pressed(R.BTN_TOUCHPAD))
        self.assertFalse(st.pressed(R.BTN_SQUARE))
        self.assertFalse(st.pressed(R.BTN_CIRCLE))

    def test_parse_battery(self):
        cases = [(0x03, 35, 0), (0x1A, 100, 1), (0x28, 85, 2), (0x00, 5, 0), (0x09, 95, 0)]
        for b, pct, state in cases:
            st = R.parse_input(usb_input(bat=b))
            self.assertEqual((st.battery_pct, st.charge_state), (pct, state), hex(b))
        self.assertTrue(R.parse_input(usb_input(bat=0x15)).charging)
        self.assertFalse(R.parse_input(usb_input(bat=0x25)).charging)

    def test_parse_rejects_bad(self):
        with self.assertRaises(ValueError):
            R.parse_input(b"\x01" * 10)
        with self.assertRaises(ValueError):
            R.parse_input(b"\x02" + bytes(63))


class DescriptorTests(unittest.TestCase):
    def test_report_desc_length(self):
        self.assertEqual(len(REPORT_DESC), 273)

    def test_config_total_length(self):
        self.assertEqual(int.from_bytes(CONFIG_DESC[2:4], "little"), len(CONFIG_DESC))


class OverrideTests(unittest.TestCase):
    def test_passthrough_is_identity(self):
        rep = bytes([0x02, 0x0C, 0x04]) + bytes(45)
        self.assertIs(R.apply_output_overrides(rep), rep)

    def test_lightbar(self):
        out = R.apply_output_overrides(bytes([0x02]) + bytes(47), lightbar_rgb=(1, 2, 3))
        self.assertEqual(out[2] & 0x04, 0x04)
        self.assertEqual(out[45:48], bytes([1, 2, 3]))

    def test_triggers_off_and_zero_scale(self):
        rep = bytearray(48)
        rep[0], rep[1] = 0x02, 0x0C
        rep[11:14] = bytes(R.RIGID)
        for kw in ({"triggers_off": True}, {"trigger_scale": 0.0}):
            out = R.apply_output_overrides(bytes(rep), **kw)
            self.assertEqual(out[11:22], bytes(R.OFF))
            self.assertEqual(out[22:33], bytes(R.OFF))

    def test_scale_only_flagged_triggers(self):
        rep = bytearray(48)
        rep[0], rep[1] = 0x02, 0x04   # R2 only
        rep[11:14] = bytes([0x01, 0x20, 200])
        rep[22:25] = bytes([0x01, 0x20, 200])
        out = R.apply_output_overrides(bytes(rep), trigger_scale=0.5)
        self.assertEqual(out[13], 100)
        self.assertEqual(out[24], 200)  # L2 not set by the game -> untouched

    def test_scale_modes(self):
        self.assertEqual(R.scale_trigger_effect(bytes([1, 0x20, 200]), 0.5)[2], 100)
        self.assertEqual(R.scale_trigger_effect(bytes([1, 0x20, 200]), 1.5)[2], 255)
        self.assertEqual(R.scale_trigger_effect(bytes([2, 0x40, 0x90, 200]), 0.5)[3], 100)
        self.assertEqual(R.scale_trigger_effect(bytes([2, 0x40, 0x90, 200]), 0), bytes(R.OFF))
        unk = bytes([0x23, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10])
        self.assertEqual(R.scale_trigger_effect(unk, 0.3), unk)
        self.assertEqual(R.scale_trigger_effect(bytes(R.OFF), 0.3), bytes(R.OFF))

    def test_scale_multizone(self):
        # zones 0 and 1 active, strengths 8 (v=7) and 4 (v=3)
        eff = bytearray(11)
        eff[0], eff[1] = 0x21, 0b11
        eff[3:7] = (7 | (3 << 3)).to_bytes(4, "little")
        out = R.scale_trigger_effect(bytes(eff), 0.5)
        packed = int.from_bytes(out[3:7], "little")
        self.assertEqual(packed & 7, 3)           # 8*0.5=4 -> v=3
        self.assertEqual((packed >> 3) & 7, 1)    # 4*0.5=2 -> v=1
        out = R.scale_trigger_effect(bytes(eff), 0.1)  # 8*.1=0.8->1 kept ; 4*.1=0.4->0 zone removed
        self.assertEqual(out[1], 0b01)
        self.assertEqual(int.from_bytes(out[3:7], "little") & 0x3F, 0)


class DeviceStateTests(unittest.TestCase):
    def test_subscribe_update(self):
        s, events = DeviceState(), []
        unsub = s.subscribe(lambda snap, ch: events.append((snap.bt_connected, set(ch))))
        s.update(bt_connected=True)
        s.update(bt_connected=True)  # no change -> no event
        unsub()
        s.update(bt_connected=False)
        self.assertEqual(events, [(True, {"bt_connected"})])

    def test_note_input_battery(self):
        s = DeviceState()
        s.note_input(usb_input(bat=0x1A))
        self.assertEqual((s.battery_pct, s.charging), (100, True))
        self.assertIsNotNone(s.last_input)

    def test_note_output_triggers(self):
        s = DeviceState()
        s.note_output(l2=bytes(R.OFF))
        s.note_output(r2=bytes(R.RIGID).ljust(11, b"\0"))
        self.assertEqual(s.out_reports_count, 2)
        self.assertEqual(s.last_output_triggers[0], bytes(R.OFF))
        self.assertEqual(s.last_output_triggers[1][0], 0x01)


if __name__ == "__main__":
    unittest.main()
