"""Test sound for game haptics: plays a 4-channel 48 kHz / 16-bit signal through the Windows audio endpoint of the
virtual DualSense (winmm waveOut via ctypes). Channels 1-2 (speaker) stay silent, channels 3-4 (the haptic actuators,
left / right) get a 150 Hz burst: left, right, both. Lets you test the whole chain without a game.
"""
import ctypes
import math
import sys
import time
from array import array
from ctypes import wintypes as wt
from typing import List, Optional, Tuple

from .log import get_logger

log = get_logger("audiotest")

RATE = 48000
CHANNELS = 4
CHANNEL_MASK_QUAD = 0x33          # FL FR BL BR
DEFAULT_HINT = "DualSense"


def make_test_pcm(freq: float = 150.0, burst_s: float = 0.45, gap_s: float = 0.15, amp: float = 0.8,
                  pattern: str = "LRB") -> bytes:
    """Interleaved int16 LE frames (ch1..ch4). Pattern letters: L = ch3 only, R = ch4 only, B = both, '-' = pause.
    Every burst has 15 ms fade in/out (no clicks). Channels 1-2 are always zero."""
    out = array("h")
    fade = int(0.015 * RATE)
    for ch in pattern:
        n = int(burst_s * RATE) if ch != "-" else 0
        for i in range(n):
            env = min(1.0, i / fade, (n - 1 - i) / fade)
            v = int(32767 * amp * env * math.sin(2 * math.pi * freq * i / RATE))
            l = v if ch in "LB" else 0
            r = v if ch in "RB" else 0
            out.extend((0, 0, l, r))
        out.extend([0] * (int(gap_s * RATE) * CHANNELS))
    if sys.byteorder == "big":
        out.byteswap()
    return out.tobytes()


# ---------------------------------------------------------------- winmm
class WAVEFORMATEXTENSIBLE(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("wFormatTag", wt.WORD), ("nChannels", wt.WORD), ("nSamplesPerSec", wt.DWORD),
                ("nAvgBytesPerSec", wt.DWORD), ("nBlockAlign", wt.WORD), ("wBitsPerSample", wt.WORD),
                ("cbSize", wt.WORD), ("wValidBitsPerSample", wt.WORD), ("dwChannelMask", wt.DWORD),
                ("SubFormat", ctypes.c_ubyte * 16)]


class WAVEHDR(ctypes.Structure):
    _fields_ = [("lpData", ctypes.c_void_p), ("dwBufferLength", wt.DWORD), ("dwBytesRecorded", wt.DWORD),
                ("dwUser", ctypes.c_size_t), ("dwFlags", wt.DWORD), ("dwLoops", wt.DWORD),
                ("lpNext", ctypes.c_void_p), ("reserved", ctypes.c_size_t)]


class WAVEOUTCAPSW(ctypes.Structure):
    _fields_ = [("wMid", wt.WORD), ("wPid", wt.WORD), ("vDriverVersion", wt.UINT), ("szPname", ctypes.c_wchar * 32),
                ("dwFormats", wt.DWORD), ("wChannels", wt.WORD), ("wReserved1", wt.WORD), ("dwSupport", wt.DWORD)]


WAVE_FORMAT_EXTENSIBLE = 0xFFFE
KSDATAFORMAT_SUBTYPE_PCM = bytes.fromhex("0100000000001000800000aa00389b71")
WHDR_DONE = 0x1
CALLBACK_NULL = 0
WAVE_FORMAT_QUERY = 0x1
MMSYSERR_NOERROR = 0


def _winmm():
    return ctypes.WinDLL("winmm")


def list_wave_out_devices() -> List[Tuple[int, str]]:
    """[(device id, name)] of the MME playback devices (names are cut to 31 characters by the API)."""
    w = _winmm()
    out = []
    for i in range(w.waveOutGetNumDevs()):
        caps = WAVEOUTCAPSW()
        if w.waveOutGetDevCapsW(ctypes.c_size_t(i), ctypes.byref(caps), ctypes.sizeof(caps)) == MMSYSERR_NOERROR:
            out.append((i, caps.szPname))
    return out


def find_device(hint: str = DEFAULT_HINT) -> Optional[Tuple[int, str]]:
    hint = hint.lower()
    for i, name in list_wave_out_devices():
        if hint in name.lower():
            return i, name
    return None


def _format() -> WAVEFORMATEXTENSIBLE:
    f = WAVEFORMATEXTENSIBLE()
    f.wFormatTag, f.nChannels, f.nSamplesPerSec = WAVE_FORMAT_EXTENSIBLE, CHANNELS, RATE
    f.wBitsPerSample, f.nBlockAlign = 16, CHANNELS * 2
    f.nAvgBytesPerSec = RATE * CHANNELS * 2
    f.cbSize, f.wValidBitsPerSample, f.dwChannelMask = 22, 16, CHANNEL_MASK_QUAD
    f.SubFormat[:] = KSDATAFORMAT_SUBTYPE_PCM
    return f


def play_pcm(data: bytes, hint: str = DEFAULT_HINT, device: Optional[int] = None) -> Tuple[bool, str]:
    """Play interleaved 4-channel int16 48 kHz data and wait until it has finished. (ok, message)."""
    if sys.platform != "win32":
        return False, "Только Windows"
    dev = None
    if device is None:
        dev = find_device(hint)
        if dev is None:
            return False, f"Не найдено звуковое устройство «{hint}». Включи «Хаптика из игр» и дождись подключения."
        device, name = dev
    else:
        name = str(device)
    w = _winmm()
    w.waveOutOpen.argtypes = [ctypes.POINTER(ctypes.c_void_p), wt.UINT, ctypes.c_void_p, ctypes.c_size_t,
                              ctypes.c_size_t, wt.DWORD]
    fmt = _format()
    h = ctypes.c_void_p()
    r = w.waveOutOpen(ctypes.byref(h), device, ctypes.byref(fmt), 0, 0, CALLBACK_NULL)
    if r != MMSYSERR_NOERROR:
        return False, f"waveOutOpen({name}) ошибка {r}"
    buf = ctypes.create_string_buffer(data, len(data))
    hdr = WAVEHDR()
    hdr.lpData = ctypes.cast(buf, ctypes.c_void_p)
    hdr.dwBufferLength = len(data)
    try:
        for fn in ("waveOutPrepareHeader", "waveOutWrite", "waveOutUnprepareHeader"):
            getattr(w, fn).argtypes = [ctypes.c_void_p, ctypes.POINTER(WAVEHDR), wt.UINT]
        if w.waveOutPrepareHeader(h, ctypes.byref(hdr), ctypes.sizeof(hdr)) != MMSYSERR_NOERROR:
            return False, "waveOutPrepareHeader не удался"
        if w.waveOutWrite(h, ctypes.byref(hdr), ctypes.sizeof(hdr)) != MMSYSERR_NOERROR:
            return False, "waveOutWrite не удался"
        deadline = time.monotonic() + len(data) / (RATE * CHANNELS * 2) + 5.0
        while not (hdr.dwFlags & WHDR_DONE):
            if time.monotonic() > deadline:
                w.waveOutReset(h)
                return False, "Воспроизведение не завершилось (таймаут)"
            time.sleep(0.02)
        w.waveOutUnprepareHeader(h, ctypes.byref(hdr), ctypes.sizeof(hdr))
    finally:
        w.waveOutReset(h)
        w.waveOutClose(h)
    return True, f"Проиграно на «{name}»"


def play_test_tone(hint: str = DEFAULT_HINT, **kw) -> Tuple[bool, str]:
    """Blocking (about 1.8 s): left, right, both haptic bursts on channels 3-4 of the virtual DualSense."""
    pcm = make_test_pcm(**kw)
    ok, msg = play_pcm(pcm, hint)
    log.info("Тест звука в хаптику: %s", msg)
    return ok, msg
