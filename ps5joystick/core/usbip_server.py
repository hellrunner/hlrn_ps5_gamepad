"""USB/IP server presenting a virtual *wired* DualSense (VID 054C / PID 0CE6) to usbip-win2.

Handles OP_REQ_DEVLIST / OP_REQ_IMPORT, then CMD_SUBMIT / CMD_UNLINK: control transfers (descriptors,
HID GET/SET_REPORT), interrupt IN ep4 (input reports) and interrupt OUT ep3 (output reports).
The server knows nothing about Bluetooth: it talks to the bridge through callbacks.

Optional "game haptics" mode (game_haptics=True, stage 2): the device becomes the full DualSense (audio control, 4-ch
speaker ISO OUT ep 1, microphone ISO IN ep 2, HID on interface 3; see usb_audio.py). Isochronous URBs are completed in
real time by a timer-driven scheduler and the speaker bytes go to the on_speaker callback. With the mode off (the
default) the device and every code path below are exactly the HID-only device of 0.3.0.
"""
import re
import socket
import struct
import os
import subprocess
import threading
import time
from typing import Callable, List, Optional, Tuple

from . import usb_audio as ua
from .log import get_logger
from .reports import FEATURES, FEATURE_SIZES

log = get_logger("usbip")

USBIP_EXE = os.path.join(os.environ.get("ProgramW6432") or r"C:\Program Files", "USBip", "usbip.exe")
HOST, PORT, BUSID = "127.0.0.1", 3240, "1-1"
CREATE_NO_WINDOW = 0x08000000


# ---------------------------------------------------------------- USB descriptors
def _build_report_desc():
    d = bytearray.fromhex(
        "05 01 09 05 a1 01"                    # Generic Desktop / Gamepad / Collection(Application)
        "85 01"                                # Report ID 1 (input, 63 bytes payload)
        "09 30 09 31 09 32 09 35 09 33 09 34"  # X Y Z Rz Rx Ry
        "15 00 26 ff 00 75 08 95 06 81 02"     # 6 x u8
        "06 00 ff 09 20 95 01 81 02"           # vendor u8 (counter)
        "05 01 09 39 15 00 25 07 35 00 46 3b 01 65 14 75 04 95 01 81 42"  # hat switch, 4 bit
        "65 00 05 09 19 01 29 0f 15 00 25 01 75 01 95 0f 81 02"          # 15 buttons
        "06 00 ff 09 21 95 0d 81 02"           # 13 vendor bits
        "06 00 ff 09 22 15 00 26 ff 00 75 08 95 34 81 02"                # 52 vendor bytes
        "85 02 09 23 95 2f 91 02"              # Report ID 2 output, 47 bytes
    )
    for rid, usage, size in FEATURES:
        d += bytes([0x85, rid, 0x09, usage, 0x95, size, 0xB1, 0x02])
    d += b"\xc0"
    return bytes(d)


REPORT_DESC = _build_report_desc()

DEVICE_DESC = bytes([18, 1, 0x00, 0x02, 0, 0, 0, 64, 0x4C, 0x05, 0xE6, 0x0C, 0x00, 0x01, 1, 2, 0, 1])
EP_IN, EP_OUT = 4, 3
HID_DESC = bytes([9, 0x21, 0x11, 0x01, 0, 1, 0x22]) + struct.pack("<H", len(REPORT_DESC))
_iface = bytes([9, 4, 0, 0, 2, 3, 0, 0, 0])
_ep_in = bytes([7, 5, 0x80 | EP_IN, 3, 64, 0, 1])
_ep_out = bytes([7, 5, EP_OUT, 3, 64, 0, 1])
_cfg_body = _iface + HID_DESC + _ep_in + _ep_out
CONFIG_DESC = bytes([9, 2]) + struct.pack("<H", 9 + len(_cfg_body)) + bytes([1, 1, 0, 0x80, 250]) + _cfg_body


def string_desc(s):
    b = s.encode("utf-16-le")
    return bytes([2 + len(b), 3]) + b


STRINGS = {0: bytes([4, 3, 0x09, 0x04]),
           1: string_desc("Sony Interactive Entertainment"),
           2: string_desc("DualSense Wireless Controller")}

IDLE_INPUT = bytes([0x01, 0x80, 0x80, 0x80, 0x80, 0, 0, 0, 0x08]).ljust(64, b"\0")


# ---------------------------------------------------------------- usbip.exe wrappers
def installed() -> bool:
    return os.path.exists(USBIP_EXE)


def attach(host: str = HOST, port: int = PORT, busid: str = BUSID):
    """Attach the virtual device to Windows via usbip.exe (blocking, ~1 s)."""
    time.sleep(0.5)
    tcp = [] if port == PORT else ["-t", str(port)]     # global option of usbip-win2: TCP port of the server
    try:
        r = subprocess.run([USBIP_EXE, *tcp, "attach", "-r", host, "-b", busid, "--once"], capture_output=True,
                           text=True, timeout=30, creationflags=CREATE_NO_WINDOW)
        log.info("usbip attach: %s", (r.stdout + r.stderr).strip() or f"код {r.returncode}")
    except (OSError, subprocess.SubprocessError) as e:
        log.error("usbip attach не удался: %s", e)


def detach():
    """Detach every usbip device and stop pending auto-attach."""
    for args in (["detach", "--all"], ["attach", "--stop-all"]):
        try:
            subprocess.run([USBIP_EXE, *args], capture_output=True, text=True, timeout=30,
                           creationflags=CREATE_NO_WINDOW)
        except (OSError, subprocess.SubprocessError) as e:
            log.error("usbip %s не удался: %s", args[0], e)


_PORT_RE = re.compile(r"^Port\s+(\d+):", re.M)
_URL_RE = re.compile(r"usbip://([^/\s]+)/(\S+)")


def parse_ports(text: str) -> List[Tuple[int, str, str]]:
    """Output of `usbip port` -> [(port number, "host:port", busid)] (entries without a usbip:// line are skipped)."""
    out = []
    parts = _PORT_RE.split(text)       # [pre, num, body, num, body ...]
    for i in range(1, len(parts) - 1, 2):
        m = _URL_RE.search(parts[i + 1])
        if m:
            out.append((int(parts[i]), m.group(1), m.group(2)))
    return out


def our_ports(text: str, host: str = HOST, port: int = PORT) -> List[int]:
    """Port numbers whose remote is exactly host:port (our own server; other usbip devices are never touched)."""
    want = f"{host}:{port}"
    return [n for n, hp, _ in parse_ports(text) if hp == want]


def detach_own(host: str = HOST, port: int = PORT) -> List[int]:
    """Detach only the usbip ports that point at our server (`usbip port` -> `usbip detach -p N`); never --all.
    Returns the detached port numbers."""
    done = []
    try:
        r = subprocess.run([USBIP_EXE, "port"], capture_output=True, text=True, timeout=30,
                           creationflags=CREATE_NO_WINDOW)
        for n in our_ports(r.stdout, host, port):
            d = subprocess.run([USBIP_EXE, "detach", "-p", str(n)], capture_output=True, text=True, timeout=30,
                               creationflags=CREATE_NO_WINDOW)
            log.info("usbip detach -p %d: %s", n, (d.stdout + d.stderr).strip() or f"код {d.returncode}")
            if d.returncode == 0:
                done.append(n)
    except (OSError, subprocess.SubprocessError) as e:
        log.error("usbip detach (свой порт) не удался: %s", e)
    return done


# ---------------------------------------------------------------- server
_PASS = object()


class VirtualDualSense:
    """USB/IP device. Callbacks (all optional-safe):
        on_output(data)      game's USB output report 0x02 (bytes, includes report id)
        get_feature(rid)     -> raw feature report bytes from the real controller, or None
        set_feature(data)    -> bool, forward SET_REPORT(feature) to the real controller
        on_attached(bool)    virtual device imported by Windows / gone
        on_speaker(bytes)    game_haptics only: raw 4-ch int16 48 kHz speaker audio, paced in real time
        on_interface(i, alt) game_haptics only: Windows changed an alternate setting
    """

    def __init__(self, on_output: Callable[[bytes], None],
                 get_feature: Callable[[int], Optional[bytes]],
                 set_feature: Callable[[bytes], bool],
                 on_attached: Optional[Callable[[bool], None]] = None,
                 host: str = HOST, port: int = PORT, game_haptics: bool = False,
                 on_speaker: Optional[Callable[[bytes], None]] = None,
                 on_interface: Optional[Callable[[int, int], None]] = None):
        self.on_output_cb, self.get_feature_cb, self.set_feature_cb = on_output, get_feature, set_feature
        self.on_attached_cb = on_attached
        self.on_speaker_cb, self.on_interface_cb = on_speaker, on_interface
        self.host, self.port = host, port
        self.game_haptics = bool(game_haptics)
        self.alt = [0] * ua.IFACE_COUNT
        self.uac = ua.UacState()
        self.iso = ua.IsoScheduler()            # completions (1 packet = 1 ms, real time)
        self.iso_audio = ua.IsoScheduler()      # hand-over of the audio to on_speaker at its playout time
        self._iso_next_due = {}
        self.iso_trace = 0                      # log the next N ISO URBs (diagnostics)
        self.stats = {"iso_out_urbs": 0, "iso_out_packets": 0, "iso_out_bytes": 0, "iso_in_urbs": 0,
                      "iso_in_packets": 0, "iso_unlinked": 0}
        self.sock = None
        self.slock = threading.Lock()
        self.qlock = threading.Lock()
        self.pending_in = []          # list of (seqnum, length)
        self.latest = IDLE_INPUT
        self.fresh = False
        self.feature_cache = {}
        self.out_count = 0
        self._stop = threading.Event()
        self._srv = None
        self._accept_thread = None

    @property
    def attached(self) -> bool:
        return self.sock is not None

    # --- lifecycle
    def start(self):
        """Bind and start accepting connections. Raises OSError if the port is busy."""
        self._stop.clear()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            srv.bind((self.host, self.port))
        except OSError:
            srv.close()
            raise
        srv.listen(4)
        srv.settimeout(1.0)
        self._srv = srv
        log.info("USB/IP сервер на %s:%s", self.host, self.port)
        self._accept_thread = threading.Thread(target=self._accept_loop, name="usbip-accept", daemon=True)
        self._accept_thread.start()

    def set_game_haptics(self, on: bool):
        """Choose the device layout used for the NEXT import (the attached device does not change)."""
        self.game_haptics = bool(on)

    @property
    def config_desc(self) -> bytes:
        return ua.full_config(len(REPORT_DESC)) if self.game_haptics else CONFIG_DESC

    def stop(self):
        self._stop.set()
        self.drop_client()
        self.iso.stop()
        self.iso_audio.stop()
        if self._accept_thread:
            self._accept_thread.join(timeout=3)
        if self._srv:
            self._srv.close()
            self._srv = None

    def drop_client(self):
        """Close the active USB/IP connection (the virtual device disappears from Windows)."""
        s = self.sock
        if s is not None:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                s.close()
            except OSError:
                pass

    def _accept_loop(self):
        while not self._stop.is_set():
            try:
                c, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            c.settimeout(None)
            threading.Thread(target=self.handle_client, args=(c,), name="usbip-client", daemon=True).start()

    # --- BT -> host
    def push_input(self, usb_report: bytes):
        """Latest input report (USB 0x01, 64 bytes) from the controller."""
        with self.qlock:
            self.latest, self.fresh = usb_report, True
            job = self.pending_in.pop(0) if self.pending_in else None
            if job:
                self.fresh = False
        if job:
            try:
                self.ret_submit(job[0], 0, usb_report[: job[1]])
            except (OSError, AttributeError):
                pass  # client went away; serve_urbs notices on its own

    def reset_input(self):
        with self.qlock:
            self.latest, self.fresh = IDLE_INPUT, False

    def prime_feature(self, rid: int, raw: Optional[bytes]):
        if raw:
            self.feature_cache[rid] = raw[: FEATURE_SIZES[rid] + 1]

    def clear_feature_cache(self):
        self.feature_cache.clear()

    # --- wire helpers
    def send(self, data):
        with self.slock:
            self.sock.sendall(data)

    def ret_submit(self, seqnum, status, data=b"", nop=0):
        hdr = struct.pack(">IIIIIiiiii", 3, seqnum, 0, 0, 0, status, len(data), 0, nop, 0) + b"\0" * 8
        self.send(hdr + data)

    @staticmethod
    def recv_exact(s, n):
        b = b""
        while len(b) < n:
            c = s.recv(n - len(b))
            if not c:
                raise ConnectionError("closed")
            b += c
        return b

    def usb_device_struct(self):
        path = b"/sys/devices/ds5bridge/" + BUSID.encode()
        return (path.ljust(256, b"\0") + BUSID.encode().ljust(32, b"\0") +
                struct.pack(">III", 1, 1, 2) +                       # busnum, devnum, speed=FULL
                struct.pack(">HHH", 0x054C, 0x0CE6, 0x0100) +
                bytes([0, 0, 0, 1, 1, ua.IFACE_COUNT if self.game_haptics else 1]))

    def devlist_interfaces(self) -> bytes:
        """Per-interface (class, subclass, protocol, pad) block that follows the device in OP_REP_DEVLIST."""
        if not self.game_haptics:
            return bytes([3, 0, 0, 0])
        c = ua.IFACE_CLASSES
        return b"".join(bytes([c[i * 3], c[i * 3 + 1], c[i * 3 + 2], 0]) for i in range(ua.IFACE_COUNT))

    # --- control endpoint
    def _control_full(self, rt, req, val, idx, ln, out_data):
        """game_haptics only: alt settings and UAC1 class requests. _PASS = not ours (HID / standard requests)."""
        if rt == 0x81 and req == 10:                       # GET_INTERFACE
            itf = idx & 0xFF
            return bytes([self.alt[itf]])[:ln] if itf < ua.IFACE_COUNT else None
        if rt == 0x01 and req == 11:                       # SET_INTERFACE
            itf, alt = idx & 0xFF, val
            if not ua.check_alt(itf, alt):
                log.info("SET_INTERFACE %d alt %d: нет такого — STALL", itf, alt)
                return None
            changed = self.alt[itf] != alt
            self.alt[itf] = alt
            log.info("SET_INTERFACE %d alt %d", itf, alt)
            if changed and itf in (1, 2):
                self._iso_next_due.pop((ua.EP_AUDIO_OUT, 0) if itf == 1 else (ua.EP_MIC_IN, 1), None)
            if changed and self.on_interface_cb:
                try:
                    self.on_interface_cb(itf, alt)
                except Exception:
                    log.exception("on_interface callback failed")
            return b""
        if (rt in (0x21, 0xA1) and (idx & 0xFF) != ua.HID_IFACE) or rt in (0x22, 0xA2):   # UAC1 class requests
            ok, data = self.uac.handle(rt, req, val, idx, out_data)
            log.debug("UAC rt=%02X req=%02X val=%04X idx=%04X data=%s -> %s", rt, req, val, idx, out_data.hex(),
                      "STALL" if not ok else (data or b"").hex())
            if not ok:
                return None
            return (data or b"")[:ln] if rt & 0x80 else b""
        return _PASS

    def control(self, setup, out_data):
        rt, req, val, idx, ln = struct.unpack("<BBHHH", setup)
        hi, lo = val >> 8, val & 0xFF
        if self.game_haptics:
            r = self._control_full(rt, req, val, idx, ln, out_data)
            if r is not _PASS:
                return r
        if rt == 0x80 and req == 6:
            d = {1: DEVICE_DESC, 2: self.config_desc}.get(hi)
            if hi == 3:
                d = STRINGS.get(lo)
            return d[:ln] if d is not None else None
        if rt == 0x81 and req == 6:
            if hi == 0x22:
                return REPORT_DESC[:ln]
            if hi == 0x21:
                return HID_DESC[:ln]
            return None
        if rt == 0x80 and req == 0:
            return b"\0\0"[:ln]
        if rt == 0x80 and req == 8:
            return b"\x01"[:ln]
        if rt in (0x00, 0x01, 0x02) and req in (1, 3, 9, 11):
            return b""
        if rt == 0x21 and req in (0x0A, 0x0B):    # SET_IDLE / SET_PROTOCOL
            return b""
        if rt == 0x21 and req == 9:                # SET_REPORT
            if hi == 2:
                self.on_output(out_data)
            elif hi == 3:
                ok = self.set_feature_cb(out_data)
                log.info("SET feature 0x%02X -> %s", lo, "ok" if ok else "fail")
            return b""
        if rt == 0xA1 and req == 1:                # GET_REPORT
            if hi == 1:
                return self.latest[:ln]
            if hi == 3:
                return self.get_feature(lo, ln)
        log.info("Неизвестный control: %s", setup.hex())
        return None

    def get_feature(self, rid, ln):
        size = FEATURE_SIZES.get(rid)
        if size is None:
            return None
        if rid not in self.feature_cache or rid not in (0x05, 0x09, 0x20, 0x22):
            raw = self.get_feature_cb(rid)
            if raw is None:
                log.info("GET feature 0x%02X: на BT нет — отдаю нули", rid)
                raw = bytes([rid]) + b"\0" * size
            self.feature_cache[rid] = raw[: size + 1]
        log.debug("GET feature 0x%02X (%s)", rid, ln)
        return self.feature_cache[rid][:ln]

    def on_output(self, data):
        if not data or data[0] != 0x02:
            return
        self.out_count += 1
        msg = "Вывод от игры: flags=%02X %02X R2=%s L2=%s"
        args = (data[1], data[2], data[11:14].hex(), data[22:25].hex())
        if self.out_count <= 3:
            log.info(msg, *args)
        else:
            log.debug(msg, *args)
        self.on_output_cb(bytes(data))

    # --- main URB loop
    def serve_urbs(self, s):
        while not self._stop.is_set():
            hdr = self.recv_exact(s, 48)
            cmd, seq, devid, direction, ep = struct.unpack(">IIIII", hdr[:20])
            if cmd == 2:  # UNLINK
                victim = struct.unpack(">I", hdr[20:24])[0]
                with self.qlock:
                    before = len(self.pending_in)
                    self.pending_in = [j for j in self.pending_in if j[0] != victim]
                    found = len(self.pending_in) != before
                if self.game_haptics:
                    self.iso_audio.cancel(victim)
                    if self.iso.cancel(victim):
                        found = True
                        self.stats["iso_unlinked"] += 1
                self.send(struct.pack(">IIIIIi", 4, seq, 0, 0, 0, -104 if found else 0) + b"\0" * 24)
                continue
            if cmd != 1:
                raise ConnectionError(f"unknown cmd {cmd}")
            flags, tlen, sframe, nop, interval = struct.unpack(">IiiiI", hdr[20:40])
            setup = hdr[40:48]
            out = self.recv_exact(s, tlen) if direction == 0 and tlen > 0 else b""
            descs = []
            if nop not in (0, -1) and nop > 0:
                raw = self.recv_exact(s, 16 * nop)  # iso descriptors (not expected in HID-only mode)
                if self.game_haptics:
                    descs = ua.parse_iso_descs(raw, nop)
            if descs and ((ep == ua.EP_AUDIO_OUT and direction == 0) or (ep == ua.EP_MIC_IN and direction == 1)):
                self._submit_iso(s, seq, direction, ep, sframe, descs, out)
            elif ep == 0:
                res = self.control(setup, out)
                if res is None:
                    self.ret_submit(seq, -32)
                else:
                    self.ret_submit(seq, 0, res if direction == 1 else b"")
            elif ep == EP_IN and direction == 1:
                with self.qlock:
                    if self.fresh:
                        data, self.fresh = self.latest, False
                    else:
                        self.pending_in.append((seq, tlen))
                        data = None
                if data is not None:
                    self.ret_submit(seq, 0, data[:tlen])
            elif ep == EP_OUT and direction == 0:
                self.on_output(out)
                self.ret_submit(seq, 0)
            else:
                self.ret_submit(seq, -32)

    # --- isochronous (game_haptics)
    def _send_to(self, s, data: bytes):
        try:
            with self.slock:
                s.sendall(data)
        except OSError:
            pass          # the client went away; serve_urbs notices on its own

    def _submit_iso(self, s, seq, direction, ep, sframe, descs, out):
        """One ISO URB. The audio reaches on_speaker at the moment it would start playing, the URB is completed
        when its last packet would have finished (N packets = N ms after the previous URB of this endpoint)."""
        key = (ep, direction)
        now = self.iso.clock()
        if self.iso_trace > 0:
            self.iso_trace -= 1
            log.info("ISO %s ep%d seq=%d n=%d sf=%d len0=%d total=%d", "IN" if direction else "OUT", ep, seq,
                     len(descs), sframe, descs[0].length, sum(d.length for d in descs))
        start = max(now, self._iso_next_due.get(key, 0.0))
        due = start + len(descs) * 0.001
        self._iso_next_due[key] = due
        st = self.stats
        if direction == 0:
            payload = ua.split_out_packets(out, descs)
            st["iso_out_urbs"] += 1
            st["iso_out_packets"] += len(descs)
            st["iso_out_bytes"] += len(payload)
            if self.on_speaker_cb is not None and payload:
                if start <= now + 0.0003:
                    self._deliver(payload)
                else:
                    self.iso_audio.add(seq, start, lambda p=payload: self._deliver(p), "d")
            reply = ua.build_ret_submit_iso(seq, sframe, ua.echo_descs(descs))
        else:
            st["iso_in_urbs"] += 1
            st["iso_in_packets"] += len(descs)
            d, data = ua.mic_silence(descs)
            reply = ua.build_ret_submit_iso(seq, sframe, d, data)
        self.iso.add(seq, due, lambda: self._send_to(s, reply), "c")

    def _deliver(self, payload: bytes):
        try:
            self.on_speaker_cb(payload)
        except Exception:
            log.exception("on_speaker callback failed")

    def _end_iso(self):
        self.iso.clear()
        self.iso_audio.clear()
        self._iso_next_due.clear()
        had = any(self.alt)
        self.alt = [0] * ua.IFACE_COUNT
        if had and self.on_interface_cb:
            try:
                self.on_interface_cb(1, 0)
            except Exception:
                log.exception("on_interface callback failed")

    def _notify_attached(self, value: bool):
        if self.on_attached_cb:
            try:
                self.on_attached_cb(value)
            except Exception:
                log.exception("on_attached callback failed")

    def handle_client(self, s):
        try:
            hdr = self.recv_exact(s, 8)
        except (ConnectionError, OSError):
            s.close()
            return
        ver, code, status = struct.unpack(">HHI", hdr)
        if code == 0x8005:  # DEVLIST
            s.sendall(struct.pack(">HHII", 0x0111, 0x0005, 0, 1) + self.usb_device_struct() + self.devlist_interfaces())
            s.close()
            return
        if code == 0x8003:  # IMPORT
            busid = self.recv_exact(s, 32).rstrip(b"\0").decode()
            if busid != BUSID:
                s.sendall(struct.pack(">HHI", 0x0111, 0x0003, 1))
                s.close()
                return
            s.sendall(struct.pack(">HHI", 0x0111, 0x0003, 0) + self.usb_device_struct())
            log.info("Виртуальный проводной DualSense подключён к Windows%s",
                     " (с аудио: хаптика из игр)" if self.game_haptics else "")
            self.sock = s
            self._notify_attached(True)
            try:
                self.serve_urbs(s)
            except (ConnectionError, OSError) as e:
                log.info("USB/IP соединение закрыто: %s", e)
            with self.qlock:
                self.pending_in.clear()
            if self.game_haptics:
                self._end_iso()
            if self.sock is s:
                self.sock = None
                self._notify_attached(False)
            try:
                s.close()
            except OSError:
                pass
