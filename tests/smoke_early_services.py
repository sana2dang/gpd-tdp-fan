import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
ROOT = _os.path.dirname(HERE)
import asyncio, os, sys, tempfile, types, logging, json, signal, threading, time
root = tempfile.mkdtemp(); hwroot = root + "/hwmon"; os.makedirs(hwroot)
sys.path.insert(0, _os.path.join(ROOT, "py_modules"))
from gpd_tdp_fan import hw as H, early as E, controller as C
H.HWMON_DIR = hwroot; H.HEARTBEAT = root + "/hb"; H.POWER_DIR = root + "/ps"
E.LIB_DIR = root + "/lib"; E.CONF_DIR = root + "/etc"; E.CONF_PATH = root + "/etc/settings.json"
E.HANDOFF = root + "/handoff"; E.UNIT_PATH = root + "/unit.service"
E.systemctl = lambda *a: types.SimpleNamespace(returncode=0, stderr="")
r = lambda f: open(f).read().strip()
logging.basicConfig(level=logging.INFO, format="  log: %(message)s")
def mk(i, name, files, cpus=False):
    p = f"{hwroot}/hwmon{i}"; os.makedirs(p)
    for k, v in {"name": name, **files}.items(): open(f"{p}/{k}", "w").write(v)
    if cpus: os.makedirs(f"{p}/device"); open(f"{p}/device/local_cpus","w").write("ff")
    return p
st = C._sanitize_settings({"mode": "manual_edge", "early_boot": True, "boot_pwm": 0})
E.SD_UNIT_PATH = root + "/sd.service"; E.WD_UNIT_PATH = root + "/wd.service"; E.sync(st)
print("lib:", sorted(os.listdir(E.LIB_DIR)), "| unit has gpd-fan:", "gpd-fan" in open(E.UNIT_PATH).read())

fan = None
def seq():
    global fan
    time.sleep(1.0); fan = mk(0, "gpdfan", {"pwm1": "255", "pwm1_enable": "2", "fan1_input": "6000"})
    time.sleep(1.0); print("  [driver up, sensors not yet] enable", r(fan+"/pwm1_enable"), "pwm", r(fan+"/pwm1"))
    mk(1, "amdgpu", {"temp1_input": "48000"}, cpus=True)
    time.sleep(1.5); print("  [sensors up] enable", r(fan+"/pwm1_enable"), "pwm", r(fan+"/pwm1"))
    open(E.HANDOFF, "w").write("x"); os.kill(os.getpid(), signal.SIGTERM)
threading.Thread(target=seq).start()
asyncio.run(E._service())
print("handoff ok: enable", r(fan+"/pwm1_enable"))

# fallback: sensors never appear
import shutil; shutil.rmtree(hwroot + "/hwmon1"); open(fan+"/pwm1_enable","w").write("2")
E.BOOT_HOLD_MAX_T = 1.5
asyncio.run(E._service()); print("no sensors -> enable", r(fan+"/pwm1_enable"))

# mode disabled -> untouched
json.dump(C._sanitize_settings({"mode": "disabled"}), open(E.CONF_PATH, "w"))
open(fan+"/pwm1_enable","w").write("2"); asyncio.run(E._service()); print("disabled -> enable", r(fan+"/pwm1_enable"))

# legacy cleanup: both older builds
paths = {k: root + "/" + k for k in ("old-hhd-lib", "old-gpd-lib", "old-gpd-etc")}
for p in paths.values(): os.makedirs(p)
open(root + "/old-hb", "w").write("1")
E.LEGACY = [
    {"services": ["hhd-fan-early.service"], "paths": [paths["old-hhd-lib"]]},
    {"services": ["gpd-fan-watchdog.service"], "paths": [paths["old-gpd-lib"], paths["old-gpd-etc"], root + "/old-hb"]},
]
r = E.remove_legacy()
print("legacy removed:", r, [os.path.exists(p) for p in paths.values()], os.path.exists(root + "/old-hb"))
