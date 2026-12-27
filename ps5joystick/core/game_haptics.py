"""Game haptics (stage 2): USB speaker audio of the virtual DualSense -> 3 kHz stereo for the HD-haptics engine.

Games drive DualSense HD haptics as channels 3-4 of a 4-channel / 48 kHz / 16-bit USB audio stream. This module
takes those raw bytes, extracts channels 3 and 4 (index 2, 3), decimates 48 kHz -> 3 kHz with
haptics_bt.Resampler48kTo3k and keeps the result in a small jitter buffer from which the engine pulls 32 frames
every 10.667 ms.

Latency control (all numbers in 3 kHz samples; 3 samples = 1 ms):
  * PREFILL  - playing starts only once this much is buffered (absorbs the 1-10 ms bursts of the USB side);
  * TARGET   - when more than TRIM_AT is buffered (clock drift / a stall) the OLDEST audio is dropped down to TARGET,
               so latency stays bounded (~40 ms target, 60 ms ceiling);
  * underrun - the missing part is played as silence and the buffer re-primes.
Silence: when the pulled audio has been silent for IDLE_FRAMES frames and the buffer is empty the stream goes
inactive; the engine then sends its short silent tail and stops (no 0x32 traffic while nothing plays).
"""
import sys
import threading
import time
from array import array
from typing import Callable, List, Optional, Tuple

from . import haptics_bt as H
from .log import get_logger

log = get_logger("gamehaptics")

RATE = H.SAMPLE_RATE                      # 3000
FRAME = H.FRAME_SAMPLES                   # 32
PREFILL = 96                              # 32 ms
TARGET = 120                              # 40 ms
TRIM_AT = 180                             # 60 ms
IDLE_FRAMES = 28                          # ~300 ms of silence -> inactive
SILENT_EPS = 0.5 / 127.0                  # below half an s8 step
FLUSH_AFTER_S = 0.02                      # a short tail (< PREFILL) is played out when nothing more arrives
IN_CHANNELS = 4
PICKS = (2, 3)                            # channels 3 and 4
SPK_FRAME = 2 * IN_CHANNELS               # bytes per 4-channel int16 frame


def decode_pcm16(data: bytes) -> array:
    """Little-endian int16 samples (the USB wire order)."""
    a = array("h")
    a.frombytes(data[: len(data) & ~1])
    if sys.byteorder == "big":
        a.byteswap()
    return a


def extract_channels16(pcm: array, channels: int = IN_CHANNELS, picks: Tuple[int, int] = PICKS):
    """Two channels of interleaved int16 frames (whole frames only)."""
    n = len(pcm) - len(pcm) % channels
    return pcm[picks[0]:n:channels], pcm[picks[1]:n:channels]


class GameHapticsStream:
    """Thread-safe: feed_pcm() from the USB thread, pull() / active() from the engine's streaming thread."""

    def __init__(self, wake: Optional[Callable[[], None]] = None, clock: Callable[[], float] = time.perf_counter):
        self._wake = wake
        self._clock = clock
        self._lock = threading.Lock()
        self._res = (H.Resampler48kTo3k(), H.Resampler48kTo3k())
        self._res_taps = len(self._res[0].h)
        self._l: List[float] = []
        self._r: List[float] = []
        self._rest = b""               # bytes of a partial 4-channel frame carried to the next call
        self._live = False
        self._primed = False
        self._quiet = 0                # consecutive silent frames pulled
        self._silent_in = 10 ** 9      # input frames since the last non-zero sample (resampler flushed when large)
        self._last_feed = 0.0
        # statistics (read by the test server / UI)
        self.bytes_in = 0
        self.frames_in = 0
        self.peak3 = 0                 # raw int16 peaks of channels 3 and 4 since reset_stats()
        self.peak4 = 0
        self.dropped = 0               # 3 kHz samples dropped by the latency limiter
        self.underruns = 0
        self.frames_pulled = 0

    # ------------------------------------------------------------ producer
    def feed_pcm(self, data: bytes) -> bool:
        """Raw bytes of 4-channel 16-bit 48 kHz audio. Returns True when the stream just became live."""
        if not data:
            return False
        with self._lock:
            if self._rest:
                data, self._rest = self._rest + data, b""
            tail = len(data) % SPK_FRAME
            if tail:
                data, self._rest = data[:-tail], data[-tail:]
            self.bytes_in += len(data)
        if not data:
            return False
        pcm = decode_pcm16(data)
        c3, c4 = extract_channels16(pcm)
        nframes = len(c3)
        p3 = max(max(c3), -min(c3)) if nframes else 0
        p4 = max(max(c4), -min(c4)) if nframes else 0
        woke = False
        with self._lock:
            self.frames_in += nframes
            self.peak3 = max(self.peak3, p3)
            self.peak4 = max(self.peak4, p4)
            self._last_feed = self._clock()
            quiet = p3 == 0 and p4 == 0
            if quiet and self._silent_in >= self._res_taps * self._res[0].factor:
                self._silent_in += nframes      # resampler state is all zeros anyway: skip the work
                return False
            self._silent_in = self._silent_in + nframes if quiet else 0
            discard = quiet and not self._live  # nothing playing: no stale zeros in front of the next sound
        k = 1.0 / 32768.0
        outs = [r.process([v * k for v in ch]) for r, ch in zip(self._res, (c3, c4))]
        with self._lock:
            if not discard:
                self._l.extend(outs[0])
                self._r.extend(outs[1])
            if len(self._l) > TRIM_AT:
                cut = len(self._l) - TARGET
                del self._l[:cut]
                del self._r[:cut]
                self.dropped += cut
            if (p3 or p4) and not self._live:
                self._live = True
                woke = True
        if woke and self._wake:
            self._wake()
        return woke

    # ------------------------------------------------------------ consumer
    def active(self) -> bool:
        with self._lock:
            return self._live

    def buffered(self) -> int:
        with self._lock:
            return len(self._l)

    def pull(self, n: int = FRAME) -> Tuple[List[float], List[float]]:
        """The next n sample frames (floats -1..1); silence while priming / on underrun."""
        with self._lock:
            have = len(self._l)
            if not self._primed and have and (have >= PREFILL or self._clock() - self._last_feed > FLUSH_AFTER_S):
                self._primed = True
            if not self._primed:
                L, R = [0.0] * n, [0.0] * n
            else:
                L, R = self._l[:n], self._r[:n]
                del self._l[:n]
                del self._r[:n]
                if len(L) < n:
                    pad = n - len(L)
                    L += [0.0] * pad
                    R += [0.0] * pad
                    self._primed = False
                    if have:
                        self.underruns += 1
            self.frames_pulled += 1
            loud = any(abs(x) > SILENT_EPS for x in L) or any(abs(x) > SILENT_EPS for x in R)
            self._quiet = 0 if loud else self._quiet + 1
            if self._quiet >= IDLE_FRAMES and not self._l:
                self._live = False
                self._primed = False
            return L, R

    def clear(self) -> None:
        """Forget everything buffered and go inactive (pause, link lost, haptics switched off)."""
        with self._lock:
            self._l.clear()
            self._r.clear()
            self._rest = b""
            self._live = False
            self._primed = False
            self._quiet = 0
            self._silent_in = 10 ** 9
            self._res = (H.Resampler48kTo3k(), H.Resampler48kTo3k())

    def reset_stats(self) -> None:
        with self._lock:
            self.bytes_in = self.frames_in = self.peak3 = self.peak4 = 0
            self.dropped = self.underruns = self.frames_pulled = 0

