"""DualSense adaptive-trigger effect factory: every function returns the 11-byte effect block
(index 0 = mode, 1..10 = parameters), ready to put at USB output offset 11 (R2) / 22 (L2).

Byte layouts follow Nielk1's public "TriggerEffectGenerator" (DualSenseTriggerEffectGenerator, C#) and were
cross-checked against dualsensectl (nowrep/dualsensectl, main.c, GPL-2.0+), where the same data is written as
mode + param[0..8] (param[i] = effect[i+1]). NOT verified on hardware by this project; the zone/strength/
frequency semantic comes from those sources. Zone positions 0..9 are along the trigger travel; strengths are
given by the caller as 1..8 (stored as strength-1, 3 bits per zone).

  0x01 rigid simple  [0x01, start, force]
  0x02 section       [0x02, start, end, force]
  0x05 off
  0x21 feedback      [0x21, zones lo, zones hi, 4 bytes LE of 10 x 3-bit (strength-1)]
  0x22 bow           [0x22, zones lo, zones hi, (strength-1) | (snap-1) << 3]
  0x23 galloping     [0x23, zones lo, zones hi, second_foot | first_foot << 3, frequency]
  0x25 weapon        [0x25, zones lo, zones hi, strength-1]            zones = start | end bits
  0x26 vibration     [0x26, zones lo, zones hi, 4 bytes LE packed 3-bit (amplitude-1), 0, 0, frequency]
  0x27 machine       [0x27, zones lo, zones hi, amp_a | amp_b << 3, frequency, period]
"""
from typing import Sequence

EFFECT_LEN = 11


def _block(*vals: int) -> bytes:
    return bytes(v & 0xFF for v in vals).ljust(EFFECT_LEN, b"\0")


def _clamp(v, lo, hi) -> int:
    return max(lo, min(hi, int(v)))


def _pack_zones(strengths: Sequence[int]):
    """10 per-zone strengths (0 = zone inactive, 1..8) -> (active_zones u16, packed u32)."""
    active = packed = 0
    for i, s in enumerate(list(strengths)[:10]):
        s = _clamp(s, 0, 8)
        if s > 0:
            packed |= ((s - 1) & 7) << (3 * i)
            active |= 1 << i
    return active, packed


def _zones_block(mode: int, active: int, packed: int, tail: Sequence[int] = ()) -> bytes:
    return _block(mode, active, active >> 8, packed, packed >> 8, packed >> 16, packed >> 24, *tail)


def off() -> bytes:
    return _block(0x05)


def rigid(start: int = 0x20, force: int = 0xFF) -> bytes:
    return _block(0x01, start, force)


def section(start: int, end: int, force: int) -> bytes:
    return _block(0x02, start, end, force)


def feedback_zones(strengths: Sequence[int]) -> bytes:
    """0x21 with an individual strength (0 = none, 1..8) for each of the 10 zones."""
    active, packed = _pack_zones(strengths)
    if not active:
        return off()
    return _zones_block(0x21, active, packed)


def feedback(position: int, strength: int) -> bytes:
    """0x21 with constant strength from zone `position` (0..9) to the end."""
    position = _clamp(position, 0, 9)
    return feedback_zones([0] * position + [strength] * (10 - position))


def vibration_zones(amplitudes: Sequence[int], frequency: int) -> bytes:
    """0x26: per-zone amplitude (0 = none, 1..8), frequency 0..255 Hz-ish (written at index 9)."""
    active, packed = _pack_zones(amplitudes)
    if not active or frequency <= 0:
        return off()
    return _zones_block(0x26, active, packed, (0, 0, _clamp(frequency, 0, 255)))


def vibration(position: int, amplitude: int, frequency: int) -> bytes:
    position = _clamp(position, 0, 9)
    return vibration_zones([0] * position + [amplitude] * (10 - position), frequency)


def weapon(start: int, end: int, strength: int) -> bytes:
    """0x25: start 2..7, end start+1..8, strength 1..8 (0 -> off)."""
    if not (2 <= start <= 7) or not (start < end <= 8) or not (1 <= strength <= 8):
        return off()
    zones = (1 << start) | (1 << end)
    return _block(0x25, zones, zones >> 8, strength - 1)


def bow(start: int, end: int, strength: int, snap: int) -> bytes:
    """0x22: start 0..8, end start+1..8, strength 1..8, snap force 1..8."""
    if not (0 <= start <= 8) or not (start < end <= 8) or not (1 <= strength <= 8) or not (1 <= snap <= 8):
        return off()
    zones = (1 << start) | (1 << end)
    return _block(0x22, zones, zones >> 8, ((strength - 1) & 7) | (((snap - 1) & 7) << 3))


def galloping(start: int, end: int, first_foot: int, second_foot: int, frequency: int) -> bytes:
    """0x23: start 0..8, end start+1..9, first_foot 0..6, second_foot first+1..7, frequency 0..255."""
    if not (0 <= start <= 8) or not (start < end <= 9) or not (0 <= first_foot <= 6) \
            or not (first_foot < second_foot <= 7):
        return off()
    zones = (1 << start) | (1 << end)
    return _block(0x23, zones, zones >> 8, (second_foot & 7) | ((first_foot & 7) << 3), _clamp(frequency, 0, 255))


def machine(start: int, end: int, amp_a: int, amp_b: int, frequency: int, period: int) -> bytes:
    """0x27: start 0..8, end start+1..9, amplitudes 0..7, frequency/period 0..255."""
    if not (0 <= start <= 8) or not (start < end <= 9):
        return off()
    zones = (1 << start) | (1 << end)
    return _block(0x27, zones, zones >> 8, (amp_a & 7) | ((amp_b & 7) << 3), _clamp(frequency, 0, 255),
                  _clamp(period, 0, 255))
