# SPDX-License-Identifier: MPL-2.0
# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0. If a copy of the MPL was not
# distributed with this file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Pure functions for DualSense HD haptics over Bluetooth (no I/O, no ctypes).

Over USB games stream haptics as audio channels 3-4 (48 kHz).  Over Bluetooth the controller takes
the haptic "audio" inside HID output report 0x32 as 8-bit signed STEREO PCM at 3 kHz, 32 sample
frames (64 bytes) = 10.667 ms per frame, plus a CRC32 seeded with the BT HID header byte 0xA2 (the
same seed as output report 0x31).

Sources (all MPL-2.0 / open source; credit to SAxense is requested by its author):
  [SAxense]  https://github.com/egormanga/SAxense  (SAxense.c) - first public implementation.
             Report 0x32, 142 bytes (REPORT_SIZE 141 + id), pid 0x11 (len 7) + pid 0x12 (len 64) packets,
             CRC32 seed 0xA2 over bytes 0..137, 64 bytes of stereo s8 @ 3000 Hz per 10.667 ms tick.
  [DS5Dongle] https://github.com/awalol/DS5Dongle  (src/audio.cpp) - Pico W dongle, ported to C# in
  [ds5bth]   https://github.com/yyusvf/ds5-bt-haptics  (DS5BtHaptics/Protocol.cs, Streaming.cs): the
             "haptics only" 0x32 layout with a 4-byte 0x11 control packet, optional double frames
             (0x12 | 1<<6) and a 4-bit sequence number shared with the 0x31 reports.
  [AnyPS5]   https://github.com/boykopovar/AnyPS5/issues/2056 - independent description of the same
             0x32 format (0x91 0x07 / 0x92 0x40 tags, 32 stereo frames s8 @ 3 kHz, CRC over 0xA2 + 0..137).
  [chiaki]   https://github.com/streetpea/chiaki-ng (gui/src/streamsession.cpp) - PS Remote Play haptics
             are 3 kHz s16 stereo, i.e. the controller's native haptic rate.

Packet layout (index = byte offset in the report, confidence in docs/HAPTICS.md):

  Variant "dongle" (default; DS5Dongle / ds5-bt-haptics, single frame, 142 bytes)
     [0]  0x32                  report id
     [1]  seq << 4              4-bit sequence in the high nibble (low nibble = tag 0)
     [2]  0x91                  packet 0x11 | sized(bit7)  - control packet
     [3]  0x04                  its length: mask byte + 3 data bytes
     [4]  0x66                  bit mask (0x67 with mic enabled); bit 6 does not consume a byte
     [5]  buffer_len (48)       controller's audio buffer length in frames
     [6]  buffer_len (48)
     [7]  counter               packet counter, +1 per 64-byte frame (+2 for a double packet)
     [8]  0x92                  packet 0x12 | sized  (0xD2 = 0x12 | 1<<6 | 1<<7 for two frames)
     [9]  0x40                  length 64 (stays 64 also for a double packet)
     [10..73]                   32 x (L, R) signed 8-bit samples  (double: 128 bytes, [10..137])
     [74..137]                  zero padding
     [138..141]                 CRC32 little endian over 0xA2 + bytes [0..137]

  Variant "sax" (SAxense.c, single frame, 142 bytes)
     [0] 0x32  [1] seq << 4  [2] 0x91  [3] 0x07
     [4..10]  FE 00 00 00 00 FF counter     (counter is data[6], incremented every report)
     [11] 0x92  [12] 0x40  [13..76] 32 x (L, R) s8   [77..137] zero   [138..141] CRC32 (seed 0xA2)

Windows note: the DualSense BT HID descriptor's largest output report is 0x39 (547 bytes), so
WriteFile needs a buffer of OutputReportByteLength; pad the 142-byte report with zeros.
"""
import math
import zlib
from typing import Iterable, List, Sequence, Tuple

REPORT_ID = 0x32
REPORT_LEN = 142                  # [SAxense] sizeof(*report); CRC occupies the last 4 bytes
CRC_SEED = 0xA2                   # BT HID header byte (DATA | OUTPUT) - same as report 0x31
SAMPLE_RATE = 3000                # [SAxense] SAMPLE_RATE, [chiaki] "Haptics samples are coming in at 3KHZ"
FRAME_SAMPLES = 32                # stereo sample frames per 0x12 packet
FRAME_BYTES = 2 * FRAME_SAMPLES   # 64
FRAME_PERIOD_S = FRAME_SAMPLES / SAMPLE_RATE   # 10.667 ms - required send cadence per 64-byte frame
DEFAULT_BUFFER_LEN = 48           # [DS5Dongle] default audio_buffer_length (valid 16..127 per ds5-bt-haptics)

VARIANT_DONGLE = "dongle"
VARIANT_SAX = "sax"
VARIANT_ANYPS5 = "anyps5"         # SAxense-shaped 0x91 0x07 0xFE block, but with the queue depth (16) in bytes 5..9
VARIANTS = (VARIANT_DONGLE, VARIANT_SAX, VARIANT_ANYPS5)
ANYPS5_BUFFER_LEN = 16

SIGN_S8, SIGN_U8 = "s8", "u8"
SIGNS = (SIGN_S8, SIGN_U8)

# --- 0x31 "setup" (state) report, common block offsets (index inside the 47-byte common block = BT byte - 3)
# Field names/bit positions: DS5Dongle src/utils.h SetStateData.
SETUP_FLAG1 = 0x02 | 0x20 | 0x40  # AllowAudioMute (clears HapticMute/HapticPowerSave in [9]) | AllowHapticLowPassFilter | AllowMotorPowerLevel
C_FLAG0, C_FLAG1 = 0, 1
C_MUTE_CONTROL = 9                # bit2 HapticPowerSave, bit7 HapticMute (bit4 MicMute, 5 SpeakerMute, 6 HeadphoneMute)
C_POWER_REDUCTION = 36            # low nibble RumbleMotorPowerReduction (haptic actuators), high nibble Trigger
C_HAPTIC_LOWPASS = 39             # bit0 HapticLowPassFilter


# ---------------------------------------------------------------- CRC
def crc32_bt(report_without_crc: bytes) -> int:
    """CRC32 of (0xA2 + data) - equals SAxense's crc32() (state ~0xEADA2D49, reflected poly 0xEDB88320)."""
    return zlib.crc32(bytes([CRC_SEED]) + bytes(report_without_crc)) & 0xFFFFFFFF


def fill_crc(report: bytearray) -> None:
    """Write the CRC32 little endian into the last 4 bytes of *report* (computed over the bytes before)."""
    report[-4:] = crc32_bt(bytes(report[:-4])).to_bytes(4, "little")


def check_crc(report: bytes) -> bool:
    return bytes(report[-4:]) == crc32_bt(bytes(report[:-4])).to_bytes(4, "little")


# ---------------------------------------------------------------- sample helpers
def to_s8(x: float, gain: float = 1.0) -> int:
    """float in [-1, 1] -> signed 8-bit int (clamped)."""
    v = int(round(x * 127.0 * gain))
    return -128 if v < -128 else 127 if v > 127 else v


def clamp_s8(v: int) -> int:
    v = int(v)
    return -128 if v < -128 else 127 if v > 127 else v


def sample_byte(v: int, sign: str = SIGN_S8) -> int:
    """Signed sample (-128..127) -> wire byte.  s8: two's complement; u8: offset binary (0 -> 128, -128 -> 0)."""
    v = clamp_s8(v)
    if sign == SIGN_S8:
        return v & 0xFF
    if sign == SIGN_U8:
        return v + 128
    raise ValueError(f"unknown sign {sign!r}")


def pack_stereo_s8(left: Sequence[int], right: Sequence[int], sign: str = SIGN_S8) -> bytes:
    """Interleave two equally long lists of signed samples as L0 R0 L1 R1 ... (wire bytes; sign='u8' adds 128)."""
    if len(left) != len(right):
        raise ValueError("left and right must have the same length")
    out = bytearray(2 * len(left))
    out[0::2] = bytes(sample_byte(v, sign) for v in left)
    out[1::2] = bytes(sample_byte(v, sign) for v in right)
    return bytes(out)


# ---------------------------------------------------------------- report builder
def build_haptic_report(seq: int, left_samples: Sequence[int], right_samples: Sequence[int],
                        counter: int = 0, *, variant: str = VARIANT_DONGLE,
                        buffer_len: int = DEFAULT_BUFFER_LEN, mic: bool = False, sign: str = SIGN_S8) -> bytes:
    """Build one BT output report 0x32 (142 bytes, CRC included).

    seq      4-bit report sequence (only the low 4 bits are used; [ds5bth] shares it with 0x31 reports)
    left/right  signed 8-bit samples (-128..127), 32 each (one frame, 10.667 ms) or, for the "dongle"
             variant, 64 each (double frame, 21.33 ms, packet tag 0x12 | 1<<6)
    counter  packet counter byte (the caller increments it by the number of 64-byte frames sent)
    sign     "s8" (two's complement, silence = 0, the default) or "u8" (offset binary, silence = 128)
    """
    n = len(left_samples)
    if len(right_samples) != n:
        raise ValueError("left and right must have the same length")
    if n not in (FRAME_SAMPLES, 2 * FRAME_SAMPLES):
        raise ValueError(f"expected {FRAME_SAMPLES} or {2 * FRAME_SAMPLES} samples per channel, got {n}")
    double = n == 2 * FRAME_SAMPLES
    pcm = pack_stereo_s8(left_samples, right_samples, sign)
    pkt = bytearray(REPORT_LEN)
    pkt[0] = REPORT_ID
    pkt[1] = (seq & 0x0F) << 4
    if variant == VARIANT_DONGLE:
        pkt[2] = 0x11 | (1 << 7)
        pkt[3] = 4
        pkt[4] = 0b01100111 if mic else 0b01100110
        pkt[5] = pkt[6] = buffer_len & 0xFF
        pkt[7] = counter & 0xFF
        pkt[8] = 0x12 | ((1 << 6) if double else 0) | (1 << 7)
        pkt[9] = FRAME_BYTES
        pkt[10:10 + len(pcm)] = pcm
    elif variant == VARIANT_SAX:
        if double:
            raise ValueError("the 'sax' variant has no double-frame form")
        pkt[2] = 0x11 | (1 << 7)
        pkt[3] = 7
        pkt[4:11] = bytes([0b11111110, 0, 0, 0, 0, 0xFF, counter & 0xFF])
        pkt[11] = 0x12 | (1 << 7)
        pkt[12] = FRAME_BYTES
        pkt[13:13 + len(pcm)] = pcm
    elif variant == VARIANT_ANYPS5:
        if double:
            raise ValueError("the 'anyps5' variant has no double-frame form")
        pkt[2] = 0x11 | (1 << 7)
        pkt[3] = 7
        pkt[4] = 0b11111110
        pkt[5:10] = bytes([buffer_len & 0xFF]) * 5      # [AnyPS5] "bytes 5-9 the controller's internal queue depth"
        pkt[10] = counter & 0xFF
        pkt[11] = 0x12 | (1 << 7)
        pkt[12] = FRAME_BYTES
        pkt[13:13 + len(pcm)] = pcm
    else:
        raise ValueError(f"unknown variant {variant!r}")
    fill_crc(pkt)
    return bytes(pkt)


# ---------------------------------------------------------------- 0x31 setup (power / low-pass) and 0x32 control
STATE_REPORT_LEN = 78


def build_state_report(seq: int, flag0: int = 0, flag1: int = 0, *, power_reduction: int = 0,
                       low_pass: bool = False, mute_control: int = 0) -> bytes:
    """Minimal BT output report 0x31 (78 bytes, CRC seed 0xA2) that only touches what *flag0/flag1* validate.

    power_reduction  0..7 -> low nibble of common[36] (actuator/haptic power reduction, 12.5 % per step)
    low_pass         common[39] bit 0 (haptic low-pass filter)
    mute_control     common[9] (haptic mute / power save bits, applied when flag1 bit1 is set)
    """
    from ps5joystick.core import reports
    c = bytearray(47)
    c[C_FLAG0], c[C_FLAG1] = flag0 & 0xFF, flag1 & 0xFF
    c[C_MUTE_CONTROL] = mute_control & 0xFF
    c[C_POWER_REDUCTION] = power_reduction & 0x0F
    c[C_HAPTIC_LOWPASS] = 1 if low_pass else 0
    return reports.build_bt_output(bytes(c), seq)


def build_setup_report(seq: int, power_reduction: int = 0, low_pass: bool = True) -> bytes:
    """Pre-stream 0x31 as in [AnyPS5]: valid_flag0 = 0 (rumble bits would take the actuators out of audio mode),
    valid_flag1 = 0x02|0x20|0x40, motor power reduction 0, haptic low-pass on, haptic mute / power save off."""
    return build_state_report(seq, 0, SETUP_FLAG1, power_reduction=power_reduction, low_pass=low_pass)


def build_restore_report(seq: int) -> bytes:
    """Neutral 0x31 after a test: all valid flags 0, so nothing is overridden (the bridge sends its own state)."""
    return build_state_report(seq, 0, 0)


def build_audio_control_report(seq: int, mic: bool = False) -> bytes:
    """0x32 with just the 0x11 control packet (91 01 02), as DS5Dongle update_mic_status() sends on connect."""
    pkt = bytearray(REPORT_LEN)
    pkt[0] = REPORT_ID
    pkt[1] = (seq & 0x0F) << 4
    pkt[2], pkt[3], pkt[4] = 0x11 | (1 << 7), 1, 0b11 if mic else 0b10
    fill_crc(pkt)
    return bytes(pkt)


def build_silence_report(seq: int, counter: int = 0, **kw) -> bytes:
    z = [0] * FRAME_SAMPLES
    return build_haptic_report(seq, z, z, counter, **kw)


def pad_for_windows(report: bytes, output_report_len: int) -> bytes:
    """Pad with zeros to the HID OutputReportByteLength (547 for the BT DualSense); WriteFile needs it."""
    if len(report) >= output_report_len:
        return report
    return report + bytes(output_report_len - len(report))


class HapticStream:
    """Stateful helper: keeps the 4-bit seq and the packet counter, yields ready-to-send reports."""

    def __init__(self, variant: str = VARIANT_DONGLE, buffer_len: int = DEFAULT_BUFFER_LEN, seq: int = 0,
                 sign: str = SIGN_S8):
        self.variant, self.buffer_len, self.sign = variant, buffer_len, sign
        self.seq, self.counter = seq & 0x0F, 0

    def take_seq(self) -> int:
        """Current 4-bit seq (shared by 0x31/0x32 reports), then advance."""
        s = self.seq
        self.seq = (s + 1) & 0x0F
        return s

    def next_report(self, left: Sequence[int], right: Sequence[int]) -> bytes:
        rep = build_haptic_report(self.seq, left, right, self.counter, variant=self.variant,
                                  buffer_len=self.buffer_len, sign=self.sign)
        self.seq = (self.seq + 1) & 0x0F
        self.counter = (self.counter + len(left) // FRAME_SAMPLES) & 0xFF
        return rep


# ---------------------------------------------------------------- 48 kHz -> 3 kHz
def extract_channels(interleaved: Sequence, channels: int = 4, picks: Tuple[int, int] = (2, 3)):
    """Pick two channels (0-based; DualSense haptics = 2 and 3 of the 4-channel USB audio) from interleaved PCM."""
    return list(interleaved[picks[0]::channels]), list(interleaved[picks[1]::channels])


try:                                   # Python 3.12+: the FIR dot product in C (about 10x faster)
    from math import sumprod as _dot
except ImportError:                    # pragma: no cover
    def _dot(h, seg):
        return sum(a * b for a, b in zip(h, seg))


class Resampler48kTo3k:
    """Stateful anti-aliased decimator by 16 (Hann-windowed sinc FIR, cutoff ~1.35 kHz, DC gain 1).

    Works on float samples in [-1, 1] per channel; chunk sizes may be arbitrary (state is kept).
    Output is float at 3 kHz - use to_s8() / clamp for the wire format.  ~3 taps per input period.
    """

    def __init__(self, factor: int = 16, taps: int = 96, cutoff_hz: float = 1350.0, in_rate: int = 48000):
        self.factor = factor
        fc = cutoff_hz / in_rate           # cycles per input sample
        mid = (taps - 1) / 2.0
        h = []
        for i in range(taps):
            x = i - mid
            s = 2 * fc if x == 0 else math.sin(2 * math.pi * fc * x) / (math.pi * x)
            w = 0.5 - 0.5 * math.cos(2 * math.pi * i / (taps - 1))
            h.append(s * w)
        total = sum(h)
        self.h = [v / total for v in h]
        self._buf: List[float] = [0.0] * (taps - 1)   # leading zeros = silence before the stream
        self._pos = 0

    def process(self, x: Iterable[float]) -> List[float]:
        buf = self._buf
        buf.extend(x)
        h, f, n = self.h, self.factor, len(self.h)
        out, p = [], self._pos
        while p + n <= len(buf):
            seg = buf[p:p + n]
            out.append(_dot(h, seg))
            p += f
        del buf[:p]
        self._pos = 0
        return out


def resample_48k_stereo_to_s8(interleaved: Sequence, *, gain: float = 1.0, int16: bool = False
                              ) -> Tuple[List[int], List[int]]:
    """One-shot helper: interleaved stereo 48 kHz (float -1..1, or int16 if int16=True) -> (left, right) s8 @ 3 kHz."""
    scale = 1.0 / 32768.0 if int16 else 1.0
    chans = []
    for ch in (interleaved[0::2], interleaved[1::2]):
        r = Resampler48kTo3k()
        chans.append([to_s8(v, gain) for v in r.process(v * scale for v in ch)])
    return chans[0], chans[1]
