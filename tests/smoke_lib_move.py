import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
ROOT = _os.path.dirname(HERE)
import os, sys, tempfile, types, logging
root = tempfile.mkdtemp()
sys.path.insert(0, _os.path.join(ROOT, "py_modules"))
from gpd_tdp_fan import early as E, controller as C, hw as H
H.HEARTBEAT = root + "/hb"
E.LIB_DIR = root + "/var/lib/gpd-fan"; E.OLD_LIB_DIRS = [root + "/usr/local/lib/gpd-fan"]
E.CONF_DIR = root + "/etc"; E.CONF_PATH = root + "/etc/settings.json"
E.UNIT_PATH = root + "/e.service"; E.SD_UNIT_PATH = root + "/s.service"; E.WD_UNIT_PATH = root + "/w.service"
calls = []; E.systemctl = lambda *a: (calls.append(" ".join(a)), types.SimpleNamespace(returncode=0, stderr="", stdout=""))[1]
# simulate a v0.5.1 install: old lib dir + old unit content
os.makedirs(E.OLD_LIB_DIRS[0] + "/gpd_tdp_fan"); open(E.WD_UNIT_PATH, "w").write("old unit with /usr/local/lib/gpd-fan")
E.sync(C._sanitize_settings({"watchdog": True}))
print("old lib removed:", not os.path.exists(E.OLD_LIB_DIRS[0]))
print("new lib:", sorted(os.listdir(E.LIB_DIR)))
print("unit uses new path:", E.LIB_DIR in open(E.WD_UNIT_PATH).read())
print("calls:", calls)
calls.clear(); E.sync(C._sanitize_settings({"watchdog": True})); print("2nd sync (no change):", calls)
