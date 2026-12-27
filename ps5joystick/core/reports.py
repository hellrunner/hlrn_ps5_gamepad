"""Pure functions for DualSense reports (no I/O, no ctypes).

Layouts used here:
  * USB input  0x01 : 64 bytes  [0]=0x01 [1..4]=LX LY RX RY [5]=L2 [6]=R2 [7]=counter
                      [8]=hat(low nibble)+face buttons(high) [9]=L1 R1 L2 R2 Create Options L3 R3
                      [10]=PS Touchpad Mute ... [53]=battery
  * BT  input  0x31 : 78 bytes  [0]=0x31 [1]=seq [2..64]=same payload as USB[1..63] [74..77]=CRC32 (seed 0xA1)
  * USB output 0x02 : 48 bytes  [0]=0x02 [1..47]="common" block (valid_flag0, valid_flag1, rumble, triggers, lightbar)
  * BT  output 0x31 : 78 bytes  [0]=0x31 [1]=seq<<4 [2]=0x10 [3..49]=common [74..77]=CRC32 (seed 0xA2)
  * BT feature set  : report + CRC32 (seed 0x53)
"""
import zlib
from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

# ---------------------------------------------------------------- constants
CRC_SEED_OUTPUT = 0xA2
CRC_SEED_INPUT = 0xA1
CRC_SEED_FEATURE = 0x53

# Feature report id -> (vendor usage, payload size) - same layout as a real USB DualSense.
FEATURES = [(0x05, 0x33, 40), (0x08, 0x34, 47), (0x09, 0x24, 19), (0x0A, 0x25, 26), (0x20, 0x26, 63),
            (0x21, 0x27, 4), (0x22, 0x40, 63), (0x80, 0x28, 63), (0x81, 0x29, 63), (0x82, 0x2A, 9),
            (0x83, 0x2B, 63), (0x84, 0x2C, 63), (0x85, 0x2D, 2), (0xA0, 0x2E, 1), (0xE0, 0x2F, 63),
            (0xF0, 0x30, 63), (0xF1, 0x31, 63), (0xF2, 0x32, 15), (0xF4, 0x35, 63), (0xF5, 0x36, 3)]
FEATURE_SIZES = {rid: size for rid, _, size in FEATURES}

# Trigger effects: 11 bytes, [0]=mode, rest = parameters.
RIGID = [0x01, 0x20, 0xFF]   # mode: continuous resistance, start pos, force
OFF = [0x05] + [0x00] * 10   # 0x05 = effect "off"; 0x00 is ignored by the controller

# USB output 0x02 (48 B) that switches both triggers off.
TRIGGERS_OFF = bytes([0x02, 0x0C, 0x00]) + bytes(8) + bytes([0x05] + [0] * 10) * 2 + bytes(15)

# offsets inside the USB output report
USB_OUT_LEN = 48
USB_OUT_FLAGS0, USB_OUT_FLAGS1 = 1, 2
USB_OUT_R2, USB_OUT_L2 = 11, 22          # 11-byte effect blocks
USB_OUT_RGB = 45
FLAG0_R2, FLAG0_L2 = 0x04, 0x08
FLAG1_LIGHTBAR = 0x04
EFFECT_LEN = 11
# more output fields (USB offset = common index + 1)
USB_OUT_RUMBLE_R, USB_OUT_RUMBLE_L = 3, 4     # right = small/high-freq motor, left = large/low-freq
USB_OUT_MIC = 9                               # mute button LED: 0 off, 1 on, 2 pulse
USB_OUT_FLAGS2 = 39
USB_OUT_LED_BRIGHT, USB_OUT_PLAYER = 43, 44   # brightness 0 high/1 mid/2 low; player LED bitmask bits 0..4
FLAG0_RUMBLE = 0x03                           # 0x01 compatible vibration + 0x02 haptics select (use motors)
FLAG1_MIC, FLAG1_PLAYER = 0x01, 0x10
FLAG2_BRIGHT, FLAG2_IMPROVED_RUMBLE = 0x01, 0x04
FLAG2_LIGHTBAR_SETUP, USB_OUT_LIGHTBAR_SETUP = 0x02, 42
LIGHTBAR_SETUP_LIGHT_OUT = 0x02   # Linux hid-playstation: fade out the firmware's own connect animation

# USB output 0x02 that releases the lightbar from the firmware (sent once after connect, like hid-playstation).
LIGHTBAR_RELEASE = bytes(bytearray(b"\x02" + bytes(USB_OUT_LEN - 1))[:USB_OUT_FLAGS2] + bytes([FLAG2_LIGHTBAR_SETUP])
                         + bytes(USB_OUT_LIGHTBAR_SETUP - USB_OUT_FLAGS2 - 1) + bytes([LIGHTBAR_SETUP_LIGHT_OUT])
                         + bytes(USB_OUT_LEN - USB_OUT_LIGHTBAR_SETUP - 1))

# Button bits in InputState.buttons
BTN_SQUARE, BTN_CROSS, BTN_CIRCLE, BTN_TRIANGLE = 1 << 0, 1 << 1, 1 << 2, 1 << 3
BTN_L1, BTN_R1, BTN_L2, BTN_R2 = 1 << 4, 1 << 5, 1 << 6, 1 << 7
BTN_CREATE, BTN_OPTIONS, BTN_L3, BTN_R3 = 1 << 8, 1 << 9, 1 << 10, 1 << 11
BTN_PS, BTN_TOUCHPAD, BTN_MUTE = 1 << 12, 1 << 13, 1 << 14

BUTTON_NAMES = [(BTN_SQUARE, "Квадрат"), (BTN_CROSS, "Крест"), (BTN_CIRCLE, "Круг"), (BTN_TRIANGLE, "Треуг."),
                (BTN_L1, "L1"), (BTN_R1, "R1"), (BTN_L2, "L2"), (BTN_R2, "R2"), (BTN_CREATE, "Create"),
                (BTN_OPTIONS, "Options"), (BTN_L3, "L3"), (BTN_R3, "R3"), (BTN_PS, "PS"),
                (BTN_TOUCHPAD, "Тачпад"), (BTN_MUTE, "Mute")]
# hat 0..7 clockwise from north, 8 = neutral -> (up, right, down, left)
_HAT_DIRS = {0: (1, 0, 0, 0), 1: (1, 1, 0, 0), 2: (0, 1, 0, 0), 3: (0, 1, 1, 0), 4: (0, 0, 1, 0),
             5: (0, 0, 1, 1), 6: (0, 0, 0, 1), 7: (1, 0, 0, 1)}


def hat_directions(hat: int) -> Tuple[bool, bool, bool, bool]:
    """D-pad hat value -> (up, right, down, left) pressed flags."""
    return tuple(bool(x) for x in _HAT_DIRS.get(hat, (0, 0, 0, 0)))


CHARGE_DISCHARGING, CHARGE_CHARGING, CHARGE_FULL = 0, 1, 2
CHARGE_NAMES_RU = {CHARGE_DISCHARGING: "разряжается", CHARGE_CHARGING: "заряжается", CHARGE_FULL: "заряжен"}


# ---------------------------------------------------------------- CRC helpers
def crc32_with_seed(seed: int, data: bytes) -> bytes:
    """CRC32 of (seed byte + data), little-endian 4 bytes."""
    return (zlib.crc32(bytes([seed]) + bytes(data)) & 0xFFFFFFFF).to_bytes(4, "little")


def build_bt_output(common: bytes, seq: int = 0) -> bytes:
    """47-byte common block -> BT output report 0x31 (78 bytes, CRC seed 0xA2)."""
    common = bytes(common)[:47].ljust(47, b"\0")
    rep = bytearray(78)
    rep[0], rep[1], rep[2] = 0x31, (seq & 0x0F) << 4, 0x10
    rep[3:50] = common
    rep[74:78] = crc32_with_seed(CRC_SEED_OUTPUT, bytes(rep[:74]))
    return bytes(rep)


def build_bt_output_from_usb(usb_report: bytes, seq: int = 0) -> bytes:
    """USB output 0x02 (48 B) -> BT output 0x31 (78 B)."""
    return build_bt_output(bytes(usb_report[1:48]), seq)


def build_bt_feature(usb_report: bytes) -> bytes:
    """USB SET_REPORT(feature) data -> BT feature report with CRC (seed 0x53) appended."""
    rid = usb_report[0]
    size = FEATURE_SIZES.get(rid, len(usb_report) - 1) + 1
    rep = bytes(usb_report[:size].ljust(size, b"\0"))
    return rep + crc32_with_seed(CRC_SEED_FEATURE, rep)


def make_common(right_trigger: Optional[Sequence[int]] = None, left_trigger: Optional[Sequence[int]] = None,
                rgb: Optional[Sequence[int]] = None) -> bytearray:
    """Build the 47-byte output 'common' block."""
    c = bytearray(47)
    # offsets inside common block (= USB report offset - 1)
    if right_trigger is not None:
        c[0] |= FLAG0_R2
        c[10:10 + len(right_trigger)] = bytes(right_trigger)
    if left_trigger is not None:
        c[0] |= FLAG0_L2
        c[21:21 + len(left_trigger)] = bytes(left_trigger)
    if rgb is not None:
        c[1] |= FLAG1_LIGHTBAR  # lightbar control enable
        c[44:47] = bytes(rgb)
    return c


# ---------------------------------------------------------------- generic output patch
@dataclass
class OutputPatch:
    """Fields a test/override wants to set; None = leave to the game (valid flag stays 0)."""
    l2: Optional[bytes] = None            # 11-byte trigger effects
    r2: Optional[bytes] = None
    rumble: Optional[Tuple[int, int]] = None   # (left/large, right/small) 0..255
    rgb: Optional[Tuple[int, int, int]] = None
    player_leds: Optional[int] = None     # bitmask bits 0..4
    led_brightness: Optional[int] = None  # 0 high, 1 mid, 2 low
    mic_led: Optional[int] = None         # 0 off, 1 on, 2 pulse

    def touched(self) -> frozenset:
        names = (("l2", self.l2), ("r2", self.r2), ("rumble", self.rumble), ("rgb", self.rgb),
                 ("player", self.player_leds), ("brightness", self.led_brightness), ("mic", self.mic_led))
        return frozenset(n for n, v in names if v is not None)


def build_patch_output(patch: OutputPatch) -> bytes:
    """OutputPatch -> USB output report 0x02 (48 B); only the fields that are set get their valid flags."""
    out = bytearray(USB_OUT_LEN)
    out[0] = 0x02
    if patch.r2 is not None:
        out[USB_OUT_FLAGS0] |= FLAG0_R2
        out[USB_OUT_R2:USB_OUT_R2 + EFFECT_LEN] = bytes(patch.r2)[:EFFECT_LEN].ljust(EFFECT_LEN, b"\0")
    if patch.l2 is not None:
        out[USB_OUT_FLAGS0] |= FLAG0_L2
        out[USB_OUT_L2:USB_OUT_L2 + EFFECT_LEN] = bytes(patch.l2)[:EFFECT_LEN].ljust(EFFECT_LEN, b"\0")
    if patch.rumble is not None:
        out[USB_OUT_FLAGS0] |= FLAG0_RUMBLE
        out[USB_OUT_FLAGS2] |= FLAG2_IMPROVED_RUMBLE
        out[USB_OUT_RUMBLE_L] = max(0, min(255, int(patch.rumble[0])))
        out[USB_OUT_RUMBLE_R] = max(0, min(255, int(patch.rumble[1])))
    if patch.rgb is not None:
        out[USB_OUT_FLAGS1] |= FLAG1_LIGHTBAR
        out[USB_OUT_RGB:USB_OUT_RGB + 3] = bytes(max(0, min(255, int(x))) for x in patch.rgb)
    if patch.player_leds is not None:
        out[USB_OUT_FLAGS1] |= FLAG1_PLAYER
        out[USB_OUT_PLAYER] = int(patch.player_leds) & 0x1F
    if patch.led_brightness is not None:
        out[USB_OUT_FLAGS2] |= FLAG2_BRIGHT
        out[USB_OUT_LED_BRIGHT] = int(patch.led_brightness) & 3
    if patch.mic_led is not None:
        out[USB_OUT_FLAGS1] |= FLAG1_MIC
        out[USB_OUT_MIC] = int(patch.mic_led) & 3
    return bytes(out)


# ---------------------------------------------------------------- input conversion
def bt_input_to_usb(bt_report: bytes) -> Optional[bytes]:
    """BT input 0x31 -> USB input 0x01 (64 bytes). Other report ids (e.g. simple 0x01) -> None."""
    if not bt_report or bt_report[0] != 0x31:
        return None
    return b"\x01" + bytes(bt_report[2:65])


def usb_input_to_bt(usb_report: bytes, seq: int = 0) -> bytes:
    """Inverse of bt_input_to_usb (used for tests / simulation); adds CRC with seed 0xA1."""
    rep = bytearray(78)
    rep[0], rep[1] = 0x31, seq & 0xFF
    rep[2:65] = bytes(usb_report[1:64]).ljust(63, b"\0")
    rep[74:78] = crc32_with_seed(CRC_SEED_INPUT, bytes(rep[:74]))
    return bytes(rep)


def bt_input_crc_ok(bt_report: bytes) -> bool:
    return len(bt_report) >= 78 and bytes(bt_report[74:78]) == crc32_with_seed(CRC_SEED_INPUT, bytes(bt_report[:74]))


@dataclass(frozen=True)
class InputState:
    """Parsed USB input report 0x01."""
    lx: int
    ly: int
    rx: int
    ry: int
    l2: int               # analog 0..255
    r2: int
    hat: int              # 0..7 clockwise from north, 8 = neutral
    buttons: int          # bitfield, see BTN_*
    battery_pct: int      # 0..100
    charge_state: int     # 0 discharging, 1 charging, 2 full

    @property
    def charging(self) -> bool:
        return self.charge_state == CHARGE_CHARGING

    def pressed(self, mask: int) -> bool:
        return (self.buttons & mask) == mask


def parse_battery(byte53: int) -> Tuple[int, int]:
    """Byte 53 -> (percent, charge_state). Low nibble*10+5 capped at 100; high nibble 0/1/2."""
    return min((byte53 & 0x0F) * 10 + 5, 100), byte53 >> 4


def parse_input(usb_report: bytes) -> InputState:
    """Parse a USB input report 0x01 (>= 54 bytes). Raises ValueError otherwise."""
    if len(usb_report) < 54 or usb_report[0] != 0x01:
        raise ValueError("not a USB input report 0x01 (>=54 bytes)")
    r = usb_report
    pct, state = parse_battery(r[53])
    buttons = (r[8] >> 4) | (r[9] << 4) | ((r[10] & 0x07) << 12)
    return InputState(lx=r[1], ly=r[2], rx=r[3], ry=r[4], l2=r[5], r2=r[6], hat=r[8] & 0x0F,
                      buttons=buttons, battery_pct=pct, charge_state=state)


def usb_input_from_fields(lx=128, ly=128, rx=128, ry=128, l2=0, r2=0, hat=8, buttons=0, battery_byte=0) -> bytes:
    """Inverse of parse_input (demo / tests): build a USB input report 0x01 (64 bytes)."""
    r = bytearray(64)
    r[0] = 0x01
    r[1:5] = bytes([lx & 0xFF, ly & 0xFF, rx & 0xFF, ry & 0xFF])
    r[5], r[6] = l2 & 0xFF, r2 & 0xFF
    r[8] = (hat & 0x0F) | ((buttons & 0x0F) << 4)
    r[9] = (buttons >> 4) & 0xFF
    r[10] = (buttons >> 12) & 0x07
    r[53] = battery_byte & 0xFF
    return bytes(r)


# ---------------------------------------------------------------- trigger effect scaling
def _scale_byte(v: int, scale: float) -> int:
    return max(0, min(255, int(v * scale + 0.5)))


def scale_trigger_effect(effect: bytes, scale: float) -> bytes:
    """Scale the strength of one 11-byte trigger effect (mode + params).

    * scale <= 0           -> OFF.   scale == 1.0 -> unchanged.
    * mode 0x01 (rigid: start, force)          -> force byte (eff[2]) scaled, clamp 0..255.
    * mode 0x02 (section: start, end, force)   -> force byte (eff[3]) scaled, clamp 0..255.
    * mode 0x21 / 0x26 (multi-zone feedback / vibration): eff[1:3] = 10-bit zone mask,
      eff[3:7] = 32-bit LE with 3-bit strength per zone. A stored value v means strength v+1 (1..8).
      Each active zone: strength = round((v+1)*scale) clamped to 8; if it drops below 1 the zone is
      removed from the mask. No zones left -> OFF.
    * mode 0x25 (weapon): eff[1:3] = zone mask, eff[3] low 3 bits = strength-1; same scaling,
      below 1 -> OFF.
    * any other mode (incl. 0x05 OFF) -> unchanged.
    NOTE: layouts of 0x21/0x25/0x26 follow community docs and are NOT verified on hardware here.
    """
    eff = bytearray(effect)
    if scale <= 0:
        return bytes(OFF)
    if scale == 1.0 or len(eff) < 1:
        return bytes(eff)
    mode = eff[0]
    if mode == 0x01 and len(eff) >= 3:
        eff[2] = _scale_byte(eff[2], scale)
    elif mode == 0x02 and len(eff) >= 4:
        eff[3] = _scale_byte(eff[3], scale)
    elif mode in (0x21, 0x26) and len(eff) >= 7:
        mask = eff[1] | (eff[2] << 8)
        packed = int.from_bytes(eff[3:7], "little")
        for z in range(10):
            if not (mask >> z) & 1:
                continue
            s = int(((packed >> (3 * z)) & 7) + 1)
            s2 = int(s * scale + 0.5)
            packed &= ~(7 << (3 * z))
            if s2 < 1:
                mask &= ~(1 << z)
            else:
                packed |= (min(s2, 8) - 1) << (3 * z)
        if not mask & 0x3FF:
            return bytes(OFF)
        eff[1], eff[2] = mask & 0xFF, (mask >> 8) & 0xFF
        eff[3:7] = (packed & 0xFFFFFFFF).to_bytes(4, "little")
    elif mode == 0x25 and len(eff) >= 4:
        s2 = int(((eff[3] & 7) + 1) * scale + 0.5)
        if s2 < 1:
            return bytes(OFF)
        eff[3] = (eff[3] & ~7) | (min(s2, 8) - 1)
    return bytes(eff)


def apply_output_overrides(usb_report: bytes, lightbar_rgb: Optional[Sequence[int]] = None,
                           triggers_off: bool = False, trigger_scale: float = 1.0,
                           player_brightness: Optional[int] = None, player_leds: Optional[int] = None) -> bytes:
    """Pipeline step on a game's USB output 0x02 before it goes to the controller.

    Default (no override) returns the very same object: pure pass-through.
    * lightbar_rgb : force lightbar colour (sets the lightbar-enable flag).
    * triggers_off / trigger_scale == 0 : force both triggers OFF on every report.
    * trigger_scale != 1 : scale effects the game sets in this report (see scale_trigger_effect).
    * player_brightness (0 high/1 mid/2 low), player_leds (bitmask 0..31): force player LEDs (None = game).
    """
    off = triggers_off or trigger_scale <= 0
    if (lightbar_rgb is None and not off and trigger_scale == 1.0
            and player_brightness is None and player_leds is None):
        return usb_report
    out = bytearray(usb_report)
    if len(out) < USB_OUT_LEN:
        out.extend(bytes(USB_OUT_LEN - len(out)))
    if lightbar_rgb is not None:
        out[USB_OUT_FLAGS1] |= FLAG1_LIGHTBAR
        out[USB_OUT_RGB:USB_OUT_RGB + 3] = bytes(int(x) & 0xFF for x in lightbar_rgb)
    if player_brightness is not None:
        out[USB_OUT_FLAGS2] |= FLAG2_BRIGHT
        out[USB_OUT_LED_BRIGHT] = int(player_brightness) & 3
    if player_leds is not None:
        out[USB_OUT_FLAGS1] |= FLAG1_PLAYER
        out[USB_OUT_PLAYER] = int(player_leds) & 0x1F
    for flag, base in ((FLAG0_R2, USB_OUT_R2), (FLAG0_L2, USB_OUT_L2)):
        if off:
            out[USB_OUT_FLAGS0] |= flag
            out[base:base + EFFECT_LEN] = bytes(OFF)
        elif out[USB_OUT_FLAGS0] & flag:
            out[base:base + EFFECT_LEN] = scale_trigger_effect(bytes(out[base:base + EFFECT_LEN]), trigger_scale)
    return bytes(out)


# ---------------------------------------------------------------- one-shot test effects (UI "test" buttons)
# (effect bytes as used by the games; weapon/section layouts per community docs, see scale_trigger_effect)
TEST_EFFECTS = {
    "tight": bytes([0x01, 0x20, 0xFF]) + bytes(8),          # rigid, strong
    "click": bytes([0x25, 0x24, 0x00, 0x07]) + bytes(7),    # weapon: click between zones 2 and 5
}


def build_test_output(kind: str) -> bytes:
    """USB output 0x02 (48 B) putting the named test effect on both triggers. KeyError for unknown kind."""
    eff = TEST_EFFECTS[kind]
    out = bytearray(USB_OUT_LEN)
    out[0] = 0x02
    out[USB_OUT_FLAGS0] = FLAG0_R2 | FLAG0_L2
    out[USB_OUT_R2:USB_OUT_R2 + EFFECT_LEN] = eff
    out[USB_OUT_L2:USB_OUT_L2 + EFFECT_LEN] = eff
    return bytes(out)
