"""Persistent app settings: JSON at %APPDATA%\\DS5Bridge\\settings.json."""
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULTS: Dict[str, Any] = {
    "lightbar_mode": "game",        # game | color | battery
    "lightbar_color": [0, 120, 255],
    "trigger_mode": "game",         # game | off
    "trigger_scale": 100,           # percent 0..150
    "low_battery_threshold": 20,
    "autostart": False,
    "player_led_brightness": "game",  # game | high | mid | low
    "player_led_mode": "game",        # game | custom
    "player_led_mask": 4,             # custom pattern, bits 0..4 (default: centre LED)
    "stick_cal_enabled": False,       # stick calibration of the forwarded input, OFF = as is
    "stick_cal_left": [128, 128],     # centre (raw x, y)
    "stick_cal_right": [128, 128],
    "stick_deadzone": 0,              # inner deadzone, % of full deflection
    "stick_range": 100,               # outer range, % (lower = reaches full deflection earlier)
    "stick_radial": False,            # circular instead of per-axis deadzone
    "haptics_enabled": True,          # HD haptics (tests) on/off
    "haptics_gain": 100,              # HD haptics intensity, percent 0..150
    "haptics_in_triggers": True,      # add haptics to the trigger tests (pistol, auto, bow, click, gas)
    "profiles": {},                   # exe name -> per-game settings, see profiles.py
    "window_transparency": 0,         # percent, 0 = solid
    "window_texture": True,           # worn specks and cracks on the background
    "hide_bt": False,                 # HidHide: games see only the virtual wired pad (0.8.0)
    "game_haptics": False,            # virtual DualSense with USB audio: game haptics forwarded over BT (0.4.0, beta)
}


def default_path() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "DS5Bridge" / "settings.json"


class SettingsStore:
    def __init__(self, path: Optional[Path] = None, persist: bool = True):
        self.path = Path(path) if path else default_path()
        self.persist = persist
        self.data: Dict[str, Any] = dict(DEFAULTS)
        if persist:
            self.load()

    def load(self):
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(raw, dict):
            for k, v in raw.items():
                if k in DEFAULTS and type(v) is type(DEFAULTS[k]):
                    self.data[k] = v

    def save(self):
        if not self.persist:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def get(self, key: str):
        return self.data[key]

    def set(self, key: str, value):
        if key not in DEFAULTS:
            raise KeyError(key)
        self.data[key] = value
        self.save()
