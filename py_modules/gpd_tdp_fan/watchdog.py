# Minimal watchdog: returns the fan to the EC if the plugin stops sending heartbeats.
# Deliberately self-contained (only os/time) to keep its memory footprint small,
# since it runs for the whole session.
# License: LGPL-2.1-or-later

import os
import time

HWMON_DIR = "/sys/class/hwmon"
HEARTBEAT = "/run/gpd-tdp-fan-heartbeat"   # keep in sync with hw.HEARTBEAT
FAN_HWMONS = ("oxp_ec", "gpdfan", "ayaneo_ec", "acer")
LEGACY = ("oxpec",)
TIMEOUT = 10.0
INTERVAL = 5.0


def _age():
    try:
        with open(HEARTBEAT) as f:
            return time.monotonic() - float(f.read().strip())
    except (OSError, ValueError):
        return None


def _release():
    acted = False
    try:
        dirs = os.listdir(HWMON_DIR)
    except OSError:
        return False
    for d in dirs:
        base = os.path.join(HWMON_DIR, d)
        try:
            with open(os.path.join(base, "name")) as f:
                name = f.read().strip()
        except OSError:
            continue
        if name not in FAN_HWMONS and name not in LEGACY:
            continue
        for fn in os.listdir(base):
            if not (fn.startswith("pwm") and fn.endswith("_enable")):
                continue
            path = os.path.join(base, fn)
            try:
                with open(path) as f:
                    manual = f.read().strip() == "1"
                if manual:
                    with open(path, "w") as f:
                        f.write("0" if name in LEGACY else "2")
                    acted = True
            except OSError:
                pass
    return acted


def check():
    """One watchdog pass. Returns True if it had to intervene."""
    age = _age()
    if age is None or age <= TIMEOUT:
        return False
    acted = _release()
    try:
        os.remove(HEARTBEAT)
    except OSError:
        pass
    if acted:
        print(f"WARNING: no heartbeat for {age:.0f}s (plugin crashed?), fan returned to EC", flush=True)
    return acted


def main():
    print(f"INFO: watchdog started (timeout {TIMEOUT:.0f}s)", flush=True)
    while True:
        try:
            check()
        except Exception as e:
            print(f"ERROR: watchdog: {e}", flush=True)
        time.sleep(INTERVAL)
