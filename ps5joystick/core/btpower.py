"""Power off the Bluetooth controller (what DS4Windows does): IOCTL_BTH_DISCONNECT_DEVICE on the BT radio.

MAC: DualSense feature report 0x09 (pairing info): [0]=0x09, [1:7] = the 6 address bytes in reverse order
(least significant first), so the 64-bit BTH_ADDR is simply int.from_bytes(report[1:7], "little").
(Same layout as hid-playstation / DS4Windows use; the byte order was not verified on this hardware here.)
"""
import ctypes
import ctypes.wintypes as wt
from typing import Optional, Tuple

from .log import get_logger

log = get_logger("btpower")

IOCTL_BTH_DISCONNECT_DEVICE = 0x41000C


def mac_from_pairing_report(report: bytes) -> Optional[int]:
    """Feature report 0x09 -> 48-bit BT address as int (None if the report is unusable)."""
    if not report or len(report) < 7 or report[0] != 0x09:
        return None
    addr = int.from_bytes(bytes(report[1:7]), "little")
    return addr or None


def format_mac(addr: int) -> str:
    return ":".join(f"{(addr >> s) & 0xFF:02X}" for s in range(40, -8, -8))


class _FindRadioParams(ctypes.Structure):
    _fields_ = [("dwSize", wt.DWORD)]


def disconnect_device(addr: int) -> Tuple[bool, str]:
    """Ask every local BT radio to disconnect `addr`. Returns (ok, message in Russian). Never raises."""
    try:
        bth = ctypes.WinDLL("bthprops.cpl", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        bth.BluetoothFindFirstRadio.restype = ctypes.c_void_p
        bth.BluetoothFindFirstRadio.argtypes = [ctypes.POINTER(_FindRadioParams), ctypes.POINTER(ctypes.c_void_p)]
        bth.BluetoothFindNextRadio.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        bth.BluetoothFindRadioClose.argtypes = [ctypes.c_void_p]
        k32.DeviceIoControl.argtypes = [ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, wt.DWORD, ctypes.c_void_p,
                                        wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        params = _FindRadioParams(ctypes.sizeof(_FindRadioParams))
        radio = ctypes.c_void_p()
        find = bth.BluetoothFindFirstRadio(ctypes.byref(params), ctypes.byref(radio))
        if not find:
            return False, "Bluetooth-адаптер не найден"
        ok = False
        err = 0
        try:
            while True:
                a = ctypes.c_ulonglong(addr)
                ret = wt.DWORD()
                if k32.DeviceIoControl(radio, IOCTL_BTH_DISCONNECT_DEVICE, ctypes.byref(a), 8, None, 0,
                                       ctypes.byref(ret), None):
                    ok = True
                else:
                    err = ctypes.get_last_error()
                k32.CloseHandle(radio)
                if ok:
                    break
                radio = ctypes.c_void_p()
                if not bth.BluetoothFindNextRadio(find, ctypes.byref(radio)):
                    break
        finally:
            bth.BluetoothFindRadioClose(find)
        return (True, "Геймпад выключен") if ok else (False, f"Windows отказала в отключении (код {err})")
    except Exception as e:  # ctypes / missing DLL
        log.warning("Отключение геймпада: %s", e)
        return False, f"Не удалось отключить геймпад: {e}"
