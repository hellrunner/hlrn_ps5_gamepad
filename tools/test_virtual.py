"""Send trigger effects to the *virtual USB* DualSense (goes through the bridge).

    python tools/test_virtual.py weapon    # R2: section effect, L2: rigid, lightbar red
    python tools/test_virtual.py off       # triggers off, lightbar blue
    python tools/test_virtual.py battery   # print battery level / charge state
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ps5joystick.core.reports import CHARGE_NAMES_RU, OFF, make_common, parse_input  # noqa: E402
from ps5joystick.core.winhid import DualSense  # noqa: E402


def main():
    ds = DualSense.find("usb")
    if not ds:
        sys.exit("Виртуальный USB DualSense не найден — мост запущен?")
    mode = sys.argv[1] if len(sys.argv) > 1 else "weapon"
    try:
        if mode == "battery":
            st = parse_input(ds.read())
            print(f"Батарея: ~{st.battery_pct}% ({CHARGE_NAMES_RU.get(st.charge_state, f'статус {st.charge_state}')})")
            return
        if mode == "weapon":
            # R2: resistance in the middle of the travel (mode 0x02: start, end, force); L2: rigid from the start
            common = make_common(right_trigger=[0x02, 0x40, 0x90, 0xFF], left_trigger=[0x01, 0x10, 0xFF],
                                 rgb=(255, 0, 0))
        else:
            common = make_common(right_trigger=OFF, left_trigger=OFF, rgb=(0, 0, 255))
        r = ds.read()
        print(f"Чтение через мост: report=0x{r[0]:02X}, L2={r[5]}, R2={r[6]}")
        print("Отправлено байт:", ds.write_common(common))
    finally:
        ds.close()


if __name__ == "__main__":
    main()
