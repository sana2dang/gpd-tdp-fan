import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
ROOT = _os.path.dirname(HERE)
import asyncio, os, sys, tempfile, json, logging, importlib.util as u
root = tempfile.mkdtemp(); hw = root + "/hwmon"; os.makedirs(hw)
sys.path.insert(0, _os.path.join(ROOT, "py_modules"))
from gpd_tdp_fan import hw as H, controller as C, tdp as T, smu as S
spec = u.spec_from_file_location("fs", _os.path.join(HERE, "fake_smu.py")); FS = u.module_from_spec(spec); spec.loader.exec_module(FS)
H.HWMON_DIR = hw; T.HWMON_DIR = hw; H.POWER_DIR = root + "/ps"; T.POWER_DIR = root + "/ps"; H.HEARTBEAT = root + "/hb"
H.HHD_STATE_FILES = []; H.HHD_STATE_GLOBS = []
C.AC_POLL_T = 0.1; C.AC_BURST = (0.0, 0.5, 1.0); C.IDLE_T = 0.2
os.makedirs(root + "/ps/ADP1"); open(root + "/ps/ADP1/type", "w").write("Mains"); open(root + "/ps/ADP1/online", "w").write("0")
ok = lambda c, m: print(("PASS " if c else "FAIL ") + m)
stapm = lambda f: [a for b, m, a in f.log if m == 0x14]
async def main():
    sp = root + "/s.json"; json.dump({"default": {"mode": "disabled", "tdp": {"enabled": True, "watts": 8}}, "tdp_interval": 15}, open(sp, "w"))
    c = C.FanController(sp, manage_tdp=True, runtime_dir=root, home=root)
    f = FS.FakeSmu(); c.smu = S.Smu("HAWKPOINT", pci_factory=f)
    t = asyncio.get_event_loop().create_task(c.run()); await asyncio.sleep(0.6)
    n0 = len(stapm(f)); ok(n0 == 1 and stapm(f)[0] == 8000, "battery: 8W applied once")
    await asyncio.sleep(0.8); ok(len(stapm(f)) == 1, "no extra re-apply within 15s interval")
    open(root + "/ps/ADP1/online", "w").write("1"); await asyncio.sleep(1.6)
    n1 = len(stapm(f)); ok(n1 >= 4 and all(v == 8000 for v in stapm(f)), f"charger plugged -> burst re-apply ({n1-1} times), still default 8W (no AC profile)")
    ok(c.status()["on_ac"] and c.status()["scope"] == "default", "on AC, scope default when AC profile off")
    # AC profile with different TDP
    c.set_ac_profile(True); c.set_tdp("watts", 20); await asyncio.sleep(0.5)
    ok(stapm(f)[-1] == 20000 and c.status()["scope"] == "ac", "AC profile on -> 20W applied while charging")
    open(root + "/ps/ADP1/online", "w").write("0"); await asyncio.sleep(1.6)
    ok(stapm(f)[-1] == 8000 and c.status()["scope"] == "default", "unplug -> back to 8W (default)")
    # interval option
    c.set_option("tdp_interval", 3); C_interval = c.settings["tdp_interval"]; n2 = len(stapm(f)); await asyncio.sleep(3.5)
    ok(C_interval == 3 and len(stapm(f)) >= n2 + 1, f"interval 3s -> periodic re-apply ({len(stapm(f))-n2} in 3.5s)")
    c.set_option("tdp_interval", 1); ok(c.settings["tdp_interval"] == 3, "interval clamped to >= 3s")
    st = c.status()["tdp"]; ok("pmf" in st and "loaded" in st["pmf"] and st["interval"] == 3, f"status pmf/interval: {st['pmf']}")
    t.cancel()
    try: await t
    except asyncio.CancelledError: pass
asyncio.run(main())
