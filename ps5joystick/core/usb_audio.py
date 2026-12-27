"""USB audio side of the virtual DualSense (stage 2, "game haptics"): descriptors, UAC1 class requests,
isochronous URB wire format and the real-time completion scheduler.  Pure Python, no Bluetooth.

The full DualSense configuration (227 bytes, 4 interfaces) and the UAC1 request values follow
https://github.com/yyusvf/ds5-bt-haptics (DS5BtHaptics/Descriptors.cs, VirtualDualSense.cs, UsbIp.cs), MIT,
which took the descriptors 1:1 from DS5Dongle (https://github.com/awalol/DS5Dongle, src/usb_descriptors.cpp, MIT).
See THIRD_PARTY_NOTICES.md.

Interfaces: IF0 audio control, IF1 speaker (4 ch / 16 bit / 48 kHz, ISO OUT EP 0x01; channels 3-4 = haptics),
IF2 microphone (2 ch, ISO IN EP 0x82), IF3 HID (interrupt IN 0x84 / OUT 0x03).
"""
import heapq
import struct
import threading
import time
from typing import Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

from .haptics_engine import Pacer
from .log import get_logger

log = get_logger("usbaudio")

# ---------------------------------------------------------------- descriptors
FULL_CONFIG_REAL = bytes.fromhex(
    "09 02 E3 00 04 01 00 C0 FA 09 04 00 00 00 01 01 00 00 0A 24 01 00 01 49 00 02 01 02 0C 24 02 01"
    "01 01 06 04 33 00 00 00 0C 24 06 02 01 01 03 00 00 00 00 00 09 24 03 03 01 03 04 02 00 0C 24 02"
    "04 02 04 03 02 03 00 00 00 09 24 06 05 04 01 03 00 00 09 24 03 06 01 01 01 05 00 09 04 01 00 00"
    "01 02 00 00 09 04 01 01 01 01 02 00 00 07 24 01 01 01 01 00 0B 24 02 01 04 02 10 01 80 BB 00 09"
    "05 01 09 88 01 01 00 00 07 25 01 00 00 00 00 09 04 02 00 00 01 02 00 00 09 04 02 01 01 01 02 00"
    "00 07 24 01 06 01 01 00 0B 24 02 01 02 02 10 01 80 BB 00 09 05 82 05 C4 00 01 00 00 07 25 01 00"
    "00 00 00 09 04 03 00 02 03 00 00 00 09 21 11 01 00 01 22 51 01 07 05 84 03 40 00 01 07 05 03 03"
    "40 00 01")
assert len(FULL_CONFIG_REAL) == 227

HID_IFACE = 3
EP_AUDIO_OUT = 1          # ISO OUT, number as in the USB/IP ep field (address 0x01)
EP_MIC_IN = 2             # ISO IN,  address 0x82
IFACE_COUNT = 4
IFACE_CLASSES = bytes([1, 1, 0, 1, 2, 0, 1, 2, 0, 3, 0, 0])   # (class, subclass, protocol) x 4 for DEVLIST
MIC_BYTES_PER_MS = 48 * 2 * 2                                  # 2 ch x 16 bit x 48 kHz = 192
SPK_FRAME_BYTES = 8                                            # 4 ch x int16
_MAX_ALT = (0, 1, 1, 0)                                        # highest alt setting per interface


def full_config(hid_report_len: int) -> bytes:
    """The real 227-byte configuration, with wDescriptorLength of the HID class descriptor set to our report
    descriptor length (the only byte pair that differs from the real controller; the real one is 337)."""
    cfg = bytearray(FULL_CONFIG_REAL)
    cfg[-16] = hid_report_len & 0xFF
    cfg[-15] = (hid_report_len >> 8) & 0xFF
    return bytes(cfg)


# ---------------------------------------------------------------- UAC1 class requests
SET_CUR, GET_CUR, GET_MIN, GET_MAX, GET_RES = 0x01, 0x81, 0x82, 0x83, 0x84
ENT_SPK, ENT_MIC = 2, 5       # feature unit ids in the audio-control descriptor


class UacState:
    """Volume / mute of the two feature units and the (fixed) 48 kHz sampling frequency; values as in DS5Dongle.
    Volume is in 1/256 dB (signed 16 bit). Windows' slider only changes these numbers - haptics are not scaled by them."""

    def __init__(self):
        self.spk_volume = 0
        self.mic_volume = 48 * 256
        self.spk_mute = 0
        self.mic_mute = 0
        self.on_change: Optional[Callable[[], None]] = None

    @staticmethod
    def _le16(v: int) -> bytes:
        return struct.pack("<h", v)

    def handle(self, rt: int, req: int, val: int, idx: int, data: bytes) -> Tuple[bool, Optional[bytes]]:
        """Class request to an audio interface/endpoint. (ok, reply_bytes); ok False = STALL."""
        get = bool(rt & 0x80)
        if (rt & 0x1F) == 2:                     # endpoint: sampling frequency control, always 48000 Hz
            if req not in (SET_CUR, GET_CUR):
                return False, None
            return (True, bytes([0x80, 0xBB, 0x00])) if get else (True, None)
        ent, ctl = idx >> 8, val >> 8
        if ent not in (ENT_SPK, ENT_MIC):
            return False, None
        spk = ent == ENT_SPK
        if not get:
            if req != SET_CUR:
                return False, None
            if ctl == 1 and len(data) >= 1:
                if spk:
                    self.spk_mute = data[0]
                else:
                    self.mic_mute = data[0]
            elif ctl == 2 and len(data) >= 2:
                v = struct.unpack("<h", data[:2])[0]
                if spk:
                    self.spk_volume = v
                else:
                    self.mic_volume = v
            else:
                return False, None
            if spk and self.on_change:
                self.on_change()
            return True, None
        if ctl == 1:
            return (True, bytes([self.spk_mute if spk else self.mic_mute])) if req == GET_CUR else (False, None)
        if ctl != 2:
            return False, None
        if req == GET_CUR:
            return True, self._le16(self.spk_volume if spk else self.mic_volume)
        if req == GET_MIN:
            return True, bytes([0x00, 0x9C]) if spk else bytes([0x00, 0x00])    # -100 dB / 0 dB
        if req == GET_MAX:
            return True, bytes([0x00, 0x00]) if spk else bytes([0x00, 0x30])    # 0 dB / 48 dB
        if req == GET_RES:
            return True, bytes([0x00, 0x01]) if spk else bytes([0x7A, 0x00])
        return False, None


def check_alt(iface: int, alt: int) -> bool:
    """SET_INTERFACE validity: IF1/IF2 have alt 0 and 1, IF0 / IF3 only alt 0."""
    return 0 <= iface < IFACE_COUNT and 0 <= alt <= _MAX_ALT[iface]


# ---------------------------------------------------------------- USB/IP isochronous wire format
class IsoDesc(NamedTuple):
    offset: int
    length: int
    actual: int = 0
    status: int = 0


ISO_DESC_LEN = 16


def parse_iso_descs(raw: bytes, n: int) -> List[IsoDesc]:
    """N x 16 bytes (big endian): offset, length, actual_length, status."""
    if len(raw) < n * ISO_DESC_LEN:
        raise ValueError("short iso descriptor block")
    return [IsoDesc(*struct.unpack_from(">iiii", raw, i * ISO_DESC_LEN)) for i in range(n)]


def build_iso_descs(descs: Sequence[IsoDesc]) -> bytes:
    return b"".join(struct.pack(">iiii", d.offset, d.length, d.actual, d.status) for d in descs)


def build_ret_submit_iso(seqnum: int, start_frame: int, descs: Sequence[IsoDesc], in_data: bytes = b"",
                         status: int = 0, error_count: int = 0) -> bytes:
    """USBIP_RET_SUBMIT of an isochronous URB: 48-byte header (number_of_packets = N, actual_length = sum of the
    packets' actual lengths), then (IN only) the packets' data back to back, then N x 16 bytes of descriptors."""
    actual = sum(d.actual for d in descs)
    hdr = struct.pack(">IIIIIiiiii", 3, seqnum, 0, 0, 0, status, actual, start_frame, len(descs), error_count)
    return hdr + b"\0" * 8 + in_data + build_iso_descs(descs)


def split_out_packets(data: bytes, descs: Sequence[IsoDesc]) -> bytes:
    """Payload of an ISO OUT URB as one byte string (packets in order, each cut by its offset/length)."""
    if len(descs) == 1:
        d = descs[0]
        return data[d.offset:d.offset + d.length]
    return b"".join(data[d.offset:d.offset + d.length] for d in descs)


def echo_descs(descs: Sequence[IsoDesc], in_lengths: Optional[Sequence[int]] = None) -> List[IsoDesc]:
    """Completion descriptors: OUT = everything accepted (actual = length); IN = in_lengths[i] bytes (<= length)."""
    if in_lengths is None:
        return [IsoDesc(d.offset, d.length, d.length, 0) for d in descs]
    return [IsoDesc(d.offset, d.length, min(d.length, a), 0) for d, a in zip(descs, in_lengths)]


def mic_silence(descs: Sequence[IsoDesc]) -> Tuple[List[IsoDesc], bytes]:
    """ISO IN of the microphone: 192 zero bytes (1 ms of 2 ch / 16 bit / 48 kHz silence) per packet."""
    out = echo_descs(descs, [MIC_BYTES_PER_MS] * len(descs))
    return out, b"\0" * sum(d.actual for d in out)


# ---------------------------------------------------------------- real-time completion scheduler
class IsoScheduler:
    """Runs callbacks at their due time (perf_counter seconds) on one thread: high-resolution waitable timer for the
    bulk of the wait, a short spin for the rest (the Pacer of the haptics engine). ISO completions MUST NOT come
    in bursts - Windows audio resets the endpoint if they do - so one URB of N packets is due N ms after the
    previous one on the same endpoint. Entries belong to a URB seq; cancel(seq) drops them all."""

    def __init__(self, pacer_factory: Callable[[], Pacer] = Pacer, clock: Callable[[], float] = time.perf_counter):
        self._pacer_factory = pacer_factory
        self.clock = clock
        self._cv = threading.Condition()
        self._heap: List[list] = []        # [due, n, seq, tag, fn, alive]
        self._by_seq: Dict[int, List[list]] = {}
        self._n = 0
        self._stop = False
        self._thread: Optional[threading.Thread] = None
        # stats of completions ("c" entries)
        self.done = 0
        self.late_sum = 0.0
        self.late_max = 0.0
        self.late_over_2ms = 0

    def add(self, seq: int, due: float, fn: Callable[[], None], tag: str = "c") -> None:
        with self._cv:
            self._n += 1
            e = [due, self._n, seq, tag, fn, True]
            heapq.heappush(self._heap, e)
            self._by_seq.setdefault(seq, []).append(e)
            if self._thread is None:
                self._stop = False
                self._thread = threading.Thread(target=self._run, name="usb-iso", daemon=True)
                self._thread.start()
            self._cv.notify()

    def cancel(self, seq: int) -> bool:
        """Drop every pending entry of the URB. True if its completion ("c") had not run yet."""
        with self._cv:
            entries = self._by_seq.pop(seq, [])
            pending = False
            for e in entries:
                e[5] = False
                if e[3] == "c":
                    pending = True
            return pending

    def clear(self) -> None:
        with self._cv:
            for e in self._heap:
                e[5] = False
            self._heap.clear()
            self._by_seq.clear()

    def pending(self) -> int:
        with self._cv:
            return sum(1 for e in self._heap if e[5])

    def stop(self) -> None:
        with self._cv:
            self._stop = True
            self._cv.notify_all()
            t, self._thread = self._thread, None
        if t is not None and t is not threading.current_thread():
            t.join(1.0)
        self.clear()

    def stats(self) -> Tuple[int, float, float, int]:
        return self.done, (self.late_sum / self.done if self.done else 0.0), self.late_max, self.late_over_2ms

    def _run(self) -> None:
        pacer = self._pacer_factory()
        try:
            while True:
                with self._cv:
                    while not self._stop:
                        while self._heap and not self._heap[0][5]:
                            heapq.heappop(self._heap)           # cancelled
                        if self._heap:
                            break
                        self._cv.wait(0.25)
                    if self._stop:
                        return
                    due = self._heap[0][0]
                wait = due - self.clock()
                if wait > 0.0007:
                    pacer.sleep(min(wait - 0.0005, 0.002))      # short naps: a new, earlier entry is noticed soon
                    continue
                if wait > 0:
                    continue                                    # spin the last ~0.7 ms
                with self._cv:
                    if not self._heap or self._heap[0][0] != due:
                        continue
                    e = heapq.heappop(self._heap)
                    if not e[5]:
                        continue
                    lst = self._by_seq.get(e[2])
                    if lst is not None:
                        try:
                            lst.remove(e)
                        except ValueError:
                            pass
                        if not lst:
                            self._by_seq.pop(e[2], None)
                    e[5] = False
                if e[3] == "c":
                    late = self.clock() - e[0]
                    self.done += 1
                    self.late_sum += late
                    self.late_max = max(self.late_max, late)
                    if late > 0.002:
                        self.late_over_2ms += 1
                try:
                    e[4]()
                except Exception:
                    log.exception("ISO-завершение не удалось")
        finally:
            pacer.close()
