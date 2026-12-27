"""ctypes plumbing for Windows HID (hid.dll / setupapi.dll / kernel32). No third-party packages."""
import ctypes
import ctypes.wintypes as wt
from typing import List, Optional, Tuple

from .reports import build_bt_output

SONY_VID = 0x054C
DS5_PIDS = {0x0CE6, 0x0DF2}  # DualSense, DualSense Edge

hid = ctypes.WinDLL("hid")
setupapi = ctypes.WinDLL("setupapi")
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8)]


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("InterfaceClassGuid", GUID), ("Flags", wt.DWORD), ("Reserved", ctypes.c_void_p)]


class HIDD_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Size", wt.ULONG), ("VendorID", wt.USHORT), ("ProductID", wt.USHORT), ("VersionNumber", wt.USHORT)]


class HIDP_CAPS(ctypes.Structure):
    _fields_ = [("Usage", wt.USHORT), ("UsagePage", wt.USHORT),
                ("InputReportByteLength", wt.USHORT), ("OutputReportByteLength", wt.USHORT),
                ("FeatureReportByteLength", wt.USHORT), ("Reserved", wt.USHORT * 17),
                ("rest", wt.USHORT * 10)]


DIGCF_PRESENT, DIGCF_DEVICEINTERFACE = 0x2, 0x10
GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
FILE_SHARE_READ, FILE_SHARE_WRITE = 1, 2
FILE_SHARE_RW = 0x3
OPEN_EXISTING = 3
INVALID_HANDLE = ctypes.c_void_p(-1).value

kernel32.CreateFileW.restype = ctypes.c_void_p
kernel32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.c_void_p]
kernel32.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
kernel32.WriteFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
kernel32.CancelIoEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), wt.LPCWSTR, wt.HWND, wt.DWORD]
setupapi.SetupDiEnumDeviceInterfaces.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(GUID), wt.DWORD,
                                                 ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)]
setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [ctypes.c_void_p, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA),
                                                      ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
for _fn in ("HidD_GetAttributes", "HidD_GetPreparsedData", "HidD_FreePreparsedData", "HidD_GetFeature",
            "HidD_SetFeature"):
    getattr(hid, _fn).argtypes = [ctypes.c_void_p, ctypes.c_void_p] + (
        [wt.ULONG] if _fn in ("HidD_GetFeature", "HidD_SetFeature") else [])
hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(HIDP_CAPS)]


def is_invalid(handle) -> bool:
    return handle in (None, INVALID_HANDLE)


def close_handle(handle) -> None:
    if not is_invalid(handle):
        kernel32.CloseHandle(handle)


def open_path(path: str, access: int, share: int):
    """CreateFileW wrapper; returns the handle or None on failure."""
    h = kernel32.CreateFileW(path, access, share, None, OPEN_EXISTING, 0, None)
    return None if is_invalid(h) else h


def get_attributes(handle) -> Optional[Tuple[int, int]]:
    """(vendor_id, product_id) of an open HID handle, or None."""
    a = HIDD_ATTRIBUTES(Size=ctypes.sizeof(HIDD_ATTRIBUTES))
    if hid.HidD_GetAttributes(handle, ctypes.byref(a)):
        return a.VendorID, a.ProductID
    return None


def is_dualsense_handle(handle) -> bool:
    attrs = get_attributes(handle)
    return bool(attrs and attrs[0] == SONY_VID and attrs[1] in DS5_PIDS)


def get_caps(handle) -> HIDP_CAPS:
    pp = ctypes.c_void_p()
    hid.HidD_GetPreparsedData(handle, ctypes.byref(pp))
    caps = HIDP_CAPS()
    hid.HidP_GetCaps(pp, ctypes.byref(caps))
    hid.HidD_FreePreparsedData(pp)
    return caps


def list_hid_paths() -> List[str]:
    guid = GUID()
    hid.HidD_GetHidGuid(ctypes.byref(guid))
    devs = setupapi.SetupDiGetClassDevsW(ctypes.byref(guid), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE)
    paths, i = [], 0
    try:
        while True:
            ifd = SP_DEVICE_INTERFACE_DATA(cbSize=ctypes.sizeof(SP_DEVICE_INTERFACE_DATA))
            if not setupapi.SetupDiEnumDeviceInterfaces(devs, None, ctypes.byref(guid), i, ctypes.byref(ifd)):
                break
            i += 1
            need = wt.DWORD()
            setupapi.SetupDiGetDeviceInterfaceDetailW(devs, ctypes.byref(ifd), None, 0, ctypes.byref(need), None)
            buf = ctypes.create_string_buffer(need.value)
            ctypes.cast(buf, ctypes.POINTER(wt.DWORD))[0] = 8  # cbSize for 64-bit
            if setupapi.SetupDiGetDeviceInterfaceDetailW(devs, ctypes.byref(ifd), buf, need, None, None):
                paths.append(ctypes.wstring_at(ctypes.addressof(buf) + 4))
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(devs)
    return paths


class DualSense:
    """Simple single-handle DualSense (USB or BT) used by tools/tests; the bridge uses BTController."""

    def __init__(self, path, handle, caps):
        self.path, self.h, self.caps = path, handle, caps
        self.bt = caps.InputReportByteLength != 64  # USB input report is 64 bytes
        self.seq = 0

    @classmethod
    def find(cls, transport: Optional[str] = None):
        """First DualSense found. transport: None (any), "usb" or "bt"."""
        for p in list_hid_paths():
            h = open_path(p, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_RW)
            if h is None:
                continue
            if is_dualsense_handle(h):
                caps = get_caps(h)
                is_bt = caps.InputReportByteLength != 64
                if transport is None or (transport == "bt") == is_bt:
                    return cls(p, h, caps)
            close_handle(h)
        return None

    def enable_full_reports(self):
        # Reading calibration feature report 0x05 switches BT from simple 0x01 to full 0x31 reports.
        buf = (ctypes.c_ubyte * max(self.caps.FeatureReportByteLength, 64))()
        buf[0] = 0x05
        return bool(hid.HidD_GetFeature(self.h, buf, len(buf)))

    def read(self):
        buf = (ctypes.c_ubyte * self.caps.InputReportByteLength)()
        n = wt.DWORD()
        if not kernel32.ReadFile(self.h, buf, len(buf), ctypes.byref(n), None):
            raise OSError(ctypes.get_last_error())
        return bytes(buf[: n.value])

    def triggers(self, rep):
        rid = rep[0]
        if rid == 0x31 and self.bt:   # BT full
            return rep[6], rep[7]
        if rid == 0x01 and self.bt:   # BT simple
            return rep[8], rep[9]
        return rep[5], rep[6]         # USB 0x01

    def write_common(self, common):
        """common = 47-byte DualSense output 'common' block (valid_flag0 ...)."""
        assert len(common) == 47
        if self.bt:
            rep = build_bt_output(bytes(common), self.seq)
            self.seq = (self.seq + 1) & 0x0F
        else:
            rep = bytes([0x02]) + bytes(common)
        out = bytearray(max(self.caps.OutputReportByteLength, len(rep)))
        out[: len(rep)] = rep
        buf = (ctypes.c_ubyte * len(out)).from_buffer(out)
        n = wt.DWORD()
        if not kernel32.WriteFile(self.h, buf, len(out), ctypes.byref(n), None):
            raise OSError(f"WriteFile failed: {ctypes.get_last_error()}")
        return n.value

    def close(self):
        close_handle(self.h)
