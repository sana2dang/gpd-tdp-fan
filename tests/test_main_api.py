import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
ROOT = _os.path.dirname(HERE)
import asyncio, os, sys, tempfile, types, logging, json, importlib.util
root = tempfile.mkdtemp(); hwroot = root + "/hwmon"; os.makedirs(hwroot)
sys.path.insert(0, _os.path.join(ROOT, "py_modules"))
d = types.ModuleType("decky"); d.logger = logging.getLogger("decky"); d.DECKY_PLUGIN_SETTINGS_DIR = root + "/settings/gpd-tdp-fan"; d.DECKY_HOME = root; d.DECKY_PLUGIN_RUNTIME_DIR = root + "/runtime"; d.DECKY_USER_HOME = root + "/userhome"
sys.modules["decky"] = d; logging.basicConfig(level=logging.WARNING)
from gpd_tdp_fan import hw as H, early as E
H.HWMON_DIR = hwroot; H.HEARTBEAT = root + "/hb"; H.POWER_DIR = root + "/ps"; H.HHD_STATE_FILES = []; H.HHD_STATE_GLOBS = []
E.LIB_DIR = root + "/lib"; E.CONF_DIR = root + "/etc"; E.CONF_PATH = root + "/etc/settings.json"
E.UNIT_PATH = root + "/e.service"; E.SD_UNIT_PATH = root + "/s.service"; E.WD_UNIT_PATH = root + "/w.service"
E.LEGACY = []
E.systemctl = lambda *a: types.SimpleNamespace(returncode=1 if a[0] == "is-active" else 0, stderr="", stdout="")
def mk(i, name, files, cpus=False):
    p = f"{hwroot}/hwmon{i}"; os.makedirs(p)
    for k, v in {"name": name, **files}.items(): open(f"{p}/{k}", "w").write(v)
    if cpus: os.makedirs(f"{p}/device"); open(f"{p}/device/local_cpus","w").write("ff")
    return p
fan = mk(0, "gpdfan", {"pwm1": "0", "pwm1_enable": "2", "fan1_input": "3000"})
mk(1, "amdgpu", {"temp1_input": "50000"}, cpus=True); mk(2, "k10temp", {"temp1_input": "70000"}, cpus=True)
os.makedirs(root + "/settings/gpd-fan"); json.dump({"default": {"mode": "fixed", "fixed": 64}, "early_boot": True}, open(root + "/settings/gpd-fan/settings.json", "w"))
spec = importlib.util.spec_from_file_location("main", _os.path.join(ROOT, "main.py")); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
ok = lambda c, msg: print(("PASS " if c else "FAIL ") + msg)
async def go():
    p = m.Plugin(); await p._migration(); await p._main(); await asyncio.sleep(1.2)
    s = await p.get_settings(); st = await p.get_status()
    ok(s["config"]["mode"] == "fixed" and s["config"]["fixed"] == 64 and s["options"]["early_boot"], "migrated from gpd-fan via plugin")
    ok(st["early_installed"] and st["watchdog_installed"] and not st["shutdown_installed"], "services synced on start (early+watchdog)")
    ok(open(fan + "/pwm1").read() == str(round(0.64 * 255)), "fixed 64% applied")
    s = await p.set_option("keep_on_shutdown", True); ok((await p.get_status())["shutdown_installed"], "keep_on_shutdown -> service")
    s = await p.set_option("watchdog", False); ok(not (await p.get_status())["watchdog_installed"], "watchdog off -> removed")
    s = await p.set_option("failsafe_temp", 200); ok(s["options"]["failsafe_temp"] == 100, "option clamped")
    s = await p.set_mode("manual_edge"); s = await p.set_response("linear"); s = await p.apply_preset("manual_edge", "performance")
    ok(s["config"]["response"] == "linear" and s["config"]["curves"]["manual_edge"][4]["speed"] == 65, "mode/response/preset via API")
    s = await p.set_game(570, "Dota 2"); s = await p.set_game_profile(True); await p.set_fixed(10)
    ok(s["scope"] == "game" and s["has_game_profile"], "game profile via API")
    s = await p.delete_game_profile("570"); ok(s["scope"] == "default" and not s["game_profiles"], "delete game profile")
    s = await p.set_ac_profile(True); ok(s["has_ac_profile"], "ac profile via API")
    h = await p.get_history(); ok(isinstance(h, list), f"history via API ({len(h)})")
    await p._unload(); ok(open(fan + "/pwm1_enable").read() == "2" and H.heartbeat_age() is None, "unload -> EC, heartbeat cleared")
    json.dumps(await p.get_settings()); json.dumps(await p.get_status()); print("PASS JSON-serializable responses")
    st = await p.get_status(); ok(isinstance(st["legacy_plugin"], list) and "tdp" in st, "status has legacy list + tdp block")
    s2 = await p.set_tdp("watts", 20); ok(s2["config"]["tdp"]["watts"] == 20, "set_tdp via API")
asyncio.run(go())
