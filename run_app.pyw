"""pythonw entry: python run_app.pyw [--demo] [--hidden]"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ps5joystick.app.main import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
