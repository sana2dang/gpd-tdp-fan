import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
ROOT = _os.path.dirname(HERE)
import os, sys, tempfile, types, json, logging
root = tempfile.mkdtemp(); hwroot = root + "/hwmon"; os.makedirs(hwroot)
sys.path.insert(0, _os.path.join(ROOT, "py_modules"))
from gpd_tdp_fan import hw as H, early as E, controller as C
H.HWMON_DIR = hwroot; H.HEARTBEAT = root + "/hb"; H.POWER_DIR = root + "/ps"
E.LIB_DIR = root + "/lib"; E.CONF_DIR = root + "/etc"; E.CONF_PATH = root + "/etc/settings.json"
E.UNIT_PATH = root + "/early.service"; E.SD_UNIT_PATH = root + "/sd.service"; E.WD_UNIT_PATH = root + "/wd.service"
calls = []
E.systemctl = lambda *a: (calls.append(" ".join(a)), types.SimpleNamespace(returncode=0, stderr=""))[1]
state = {"v": "stopping", "jobs": "1 reboot.target start waiting"}
E._run = lambda *a: types.SimpleNamespace(stdout=(state["jobs"] if "list-jobs" in a else state["v"]) + "\n", returncode=0)
logging.basicConfig(level=logging.INFO, format="  log: %(message)s")
p = f"{hwroot}/hwmon0"; os.makedirs(p)
for k, v in {"name": "gpdfan", "pwm1": "0", "pwm1_enable": "2", "fan1_input": "0"}.items(): open(f"{p}/{k}", "w").write(v)
r = lambda f: open(f"{p}/{f}").read().strip()
ex = lambda: (os.path.exists(E.UNIT_PATH), os.path.exists(E.SD_UNIT_PATH), os.path.exists(E.LIB_DIR))

S = lambda **kw: C._sanitize_settings({"mode": "manual_junction", **kw})
calls.clear(); E.sync(S(keep_on_shutdown=True, shutdown_pwm=10)); print("sd only  ->", ex(), calls)
print("   lib:", sorted(os.listdir(E.LIB_DIR)), "| conf shutdown_pwm clamped:", json.load(open(E.CONF_PATH))["shutdown_pwm"])
calls.clear(); E.sync(S(keep_on_shutdown=True, early_boot=True)); print("both     ->", ex(), calls)
calls.clear(); E.sync(S(keep_on_shutdown=True, early_boot=True)); print("again    ->", calls)

E.write_conf(S(keep_on_shutdown=True, shutdown_pwm=40))
state["v"] = "running"; E.shutdown_main(); print("manual stop (running) -> enable", r("pwm1_enable"), "pwm", r("pwm1"))
state["v"] = "stopping"; E.shutdown_main(); print("system shutdown       -> enable", r("pwm1_enable"), "pwm", r("pwm1"), "(40% = 102)")
open(f"{p}/pwm1_enable","w").write("2"); open(f"{p}/pwm1","w").write("0")
state["jobs"] = "1 poweroff.target start waiting"; E.shutdown_main(); print("poweroff              -> enable", r("pwm1_enable"), "pwm", r("pwm1"))
state["jobs"] = "1 reboot.target start waiting"
E.write_conf(C._sanitize_settings({"mode": "disabled", "keep_on_shutdown": True})); E.shutdown_main(); print("mode disabled         -> enable", r("pwm1_enable"))

calls.clear(); E.sync(S(early_boot=True)); print("early only ->", ex(), calls)
calls.clear(); E.uninstall(); print("uninstall  ->", ex(), calls)
