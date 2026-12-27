"""Bluetooth side: opens the real DualSense over BT HID, reads 0x31 reports, writes 0x31 output + feature."""
import ctypes
import ctypes.wintypes as wt
import threading
import time

from . import haptics_bt as H
from . import winhid as w
from .log import get_logger
from .reports import build_bt_feature, build_bt_output_from_usb

log = get_logger("bt")


class ControllerNotFound(Exception):
    """No Bluetooth DualSense could be opened."""


class BTController:
    def __init__(self, quiet: bool = False):
        self.rh = self.wh = None
        self.caps = None
        self.path = None
        self.seq = 0
        self.wlock = threading.Lock()
        self.exclusive = False
        self._open(quiet)

    def _open(self, quiet: bool):
        for p in w.list_hid_paths():
            h = w.open_path(p, 0, w.FILE_SHARE_RW)
            if h is None:
                continue
            ok = w.is_dualsense_handle(h)
            w.close_handle(h)
            if not ok:
                continue
            if "usbip" in p.lower() or "vhci" in p.lower():
                continue
            # Try "exclusive-ish": deny other readers so games can't grab the BT device.
            exclusive = False
            rh = w.open_path(p, w.GENERIC_READ, w.FILE_SHARE_WRITE)
            if rh is not None:
                wh = w.open_path(p, w.GENERIC_WRITE, w.FILE_SHARE_READ)
                if wh is not None:
                    exclusive = True
                else:
                    w.close_handle(rh)
                    rh = None
            if not exclusive:
                rh = w.open_path(p, w.GENERIC_READ, w.FILE_SHARE_RW)
                wh = w.open_path(p, w.GENERIC_WRITE, w.FILE_SHARE_RW)
            if rh is None or wh is None:
                w.close_handle(rh)
                w.close_handle(wh)
                continue
            caps = w.get_caps(rh)
            if caps.InputReportByteLength == 64:
                log.info("Найден DualSense по USB, а нужен Bluetooth — пропускаю")
                w.close_handle(rh)
                w.close_handle(wh)
                continue
            self.rh, self.wh, self.caps, self.path, self.exclusive = rh, wh, caps, p, exclusive
            return
        if not quiet:
            log.info("DualSense по Bluetooth не найден. Отключи USB-кабель, нажми PS.")
        raise ControllerNotFound()

    def get_feature_raw(self, rid):
        buf = (ctypes.c_ubyte * self.caps.FeatureReportByteLength)()
        buf[0] = rid
        with self.wlock:
            ok = w.hid.HidD_GetFeature(self.wh, buf, len(buf))
        return bytes(buf) if ok else None

    def set_feature(self, usb_report):
        bt = build_bt_feature(bytes(usb_report))
        buf = (ctypes.c_ubyte * self.caps.FeatureReportByteLength)()
        ctypes.memmove(buf, bt, min(len(bt), len(buf)))
        with self.wlock:
            return bool(w.hid.HidD_SetFeature(self.wh, buf, len(buf)))

    def read_input(self):
        buf = (ctypes.c_ubyte * self.caps.InputReportByteLength)()
        n = wt.DWORD()
        if not w.kernel32.ReadFile(self.rh, buf, len(buf), ctypes.byref(n), None):
            raise OSError(f"BT ReadFile error {ctypes.get_last_error()}")
        return bytes(buf[: n.value])

    def _write_locked(self, rep: bytes) -> bool:
        """Write one output report (any id). The caller holds self.wlock."""
        out = (ctypes.c_ubyte * max(self.caps.OutputReportByteLength, len(rep)))()
        ctypes.memmove(out, rep, len(rep))
        n = wt.DWORD()
        if not w.kernel32.WriteFile(self.wh, out, len(out), ctypes.byref(n), None):
            log.warning("BT WriteFile error %s", ctypes.get_last_error())
            return False
        return True

    def _send_with_seq(self, build) -> bool:
        """build(seq) -> report bytes. Takes the single write lock and the one 4-bit seq shared by 0x31 and 0x32,
        so reports of both kinds never interleave mid-write and never reuse a seq."""
        with self.wlock:
            rep = build(self.seq)
            self.seq = (self.seq + 1) & 0x0F
            return self._write_locked(rep)

    def send_output(self, usb_report) -> bool:
        """usb_report: USB output 0x02 (48 bytes). Repacked as BT 0x31 with CRC. Returns success."""
        usb_report = bytes(usb_report)
        return self._send_with_seq(lambda seq: build_bt_output_from_usb(usb_report, seq))

    def write_haptic_frame(self, left, right, counter: int) -> bool:
        """One HD-haptics report 0x32 (32 stereo s8 frames, layout "dongle"); shares seq and lock with 0x31."""
        return self._send_with_seq(lambda seq: H.build_haptic_report(seq, left, right, counter))

    def write_haptic_setup(self) -> bool:
        """Stream start: 0x32 audio-control block, then the 0x31 setup (power reduction 0, haptic low-pass on;
        valid_flag0 = 0, so no rumble bits)."""
        ok = self._send_with_seq(H.build_audio_control_report)
        time.sleep(0.01)
        ok = self._send_with_seq(H.build_setup_report) and ok
        time.sleep(0.02)
        return ok

    def close(self):
        """Cancel pending I/O (unblocks a reader thread) and close both handles."""
        for h in (self.rh, self.wh):
            if h is not None:
                try:
                    w.kernel32.CancelIoEx(h, None)
                except OSError:
                    pass
        for h in (self.rh, self.wh):
            w.close_handle(h)
        self.rh = self.wh = None
