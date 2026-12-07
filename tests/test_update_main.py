"""main.py update API with a stub decky module."""
import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
ROOT = _os.path.dirname(HERE)
import asyncio, importlib.util, logging, sys, tempfile, types
sys.path.insert(0, _os.path.join(ROOT, "py_modules"))
root = tempfile.mkdtemp()
d = types.ModuleType("decky"); d.logger = logging.getLogger("decky")
d.DECKY_PLUGIN_SETTINGS_DIR = root + "/settings"; d.DECKY_HOME = root; d.DECKY_PLUGIN_RUNTIME_DIR = root + "/rt"
d.DECKY_USER_HOME = root + "/home"; d.DECKY_PLUGIN_DIR = root + "/plugins/gpd-tdp-fan"; d.DECKY_PLUGIN_VERSION = "0.9.0"
emitted = []
async def emit(ev, *a): emitted.append((ev, a))
d.emit = emit
sys.modules["decky"] = d
spec = importlib.util.spec_from_file_location("main", _os.path.join(ROOT, "main.py")); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
passed = failed = 0
def check(n, c):
    global passed, failed
    if c: passed += 1
    else: failed += 1; print("FAIL:", n)
calls = []
def fake_check(cur):
    return {"current": cur, "latest": "0.9.1", "available": True, "notes": "x", "html_url": "u", "error": None,
            "checked_at": 0, "info": {"version": "0.9.1", "asset": {"url": "z"}}}
def fake_install(info, pdir, restart=True, progress=None):
    calls.append((info["version"], pdir, restart))
    if progress: progress("download", 50, 100); progress("verify", 0, 0); progress("install", 0, 0)
    return {"ok": True, "error": None, "version": info["version"]}
restarts = []
m.updater.check = fake_check; m.updater.install = fake_install
m.updater.restart_decky = lambda: restarts.append(1)
m.Plugin.RESTART_DELAY = 0.05
P = m.Plugin()
async def main():
    v = await P.get_update()
    check("initial", v["current"] == "0.9.0" and v["repo"] == "sana2dang/gpd-tdp-fan" and "info" not in v)
    r = await P.install_update()
    check("install before check refused", not r["ok"])
    v = await P.check_update()
    check("check", v["available"] and v["latest"] == "0.9.1" and "info" not in v)
    r = await P.install_update()
    check("install", r["ok"] and calls == [("0.9.1", d.DECKY_PLUGIN_DIR, False)])
    v = await P.get_update()
    check("stage restart", v["stage"]["stage"] == "restart" and restarts == [])
    await asyncio.sleep(0.1)
    check("restart after delay", restarts == [1])
    m.Plugin.updating = True
    r = await P.install_update()
    check("no double install", not r["ok"] and "이미" in r["error"])
    m.Plugin.updating = False
    # loop notifies once per version
    class F: settings = {"update_check": True}
    m.Plugin.fan = F()
    m.Plugin.UPDATE_FIRST_DELAY = 0; m.Plugin.UPDATE_INTERVAL = 0.01
    t = asyncio.get_event_loop().create_task(m.Plugin._update_loop())
    await asyncio.sleep(0.1); t.cancel()
    check("notified once", [e for e in emitted if e[0] == "update_available"] == [("update_available", ({"current": "0.9.0", "latest": "0.9.1"},))])
    F.settings = {"update_check": False}; emitted.clear(); m.Plugin.update_notified = ""
    t = asyncio.get_event_loop().create_task(m.Plugin._update_loop())
    await asyncio.sleep(0.05); t.cancel()
    check("disabled -> no check", emitted == [])
asyncio.run(main())

# just-updated detection
import os
os.makedirs(d.DECKY_PLUGIN_SETTINGS_DIR, exist_ok=True)
lv = os.path.join(d.DECKY_PLUGIN_SETTINGS_DIR, "last_version")
if os.path.exists(lv): os.remove(lv)
m.Plugin.just_updated = ""
m.Plugin._note_version()
check("first run: no flag", m.Plugin.just_updated == "" and open(lv).read() == "0.9.0")
open(lv, "w").write("0.8.5")
m.Plugin._note_version()
check("updated flag", m.Plugin.just_updated == "0.8.5" and open(lv).read() == "0.9.0")
v = asyncio.run(P.get_update())
check("view has flag", v["just_updated_from"] == "0.8.5")
asyncio.run(P.ack_updated())
check("ack clears", m.Plugin.just_updated == "")
open(lv, "w").write("1.0.0")
m.Plugin._note_version()
check("downgrade not flagged", m.Plugin.just_updated == "")
print(f"update_main: {passed} passed, {failed} failed"); sys.exit(1 if failed else 0)
