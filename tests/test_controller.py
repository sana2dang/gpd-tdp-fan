import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
ROOT = _os.path.dirname(HERE)
import asyncio, os, sys, tempfile, json, logging, threading, time
root = tempfile.mkdtemp(); hwroot = root + "/hwmon"; os.makedirs(hwroot)
sys.path.insert(0, _os.path.join(ROOT, "py_modules"))
from gpd_tdp_fan import hw as H, controller as C, early as E
H.HWMON_DIR = hwroot; H.POWER_DIR = root + "/ps"; H.HEARTBEAT = root + "/hb"
H.HHD_STATE_FILES = [root + "/state.yml"]; H.HHD_STATE_GLOBS = []; H.hhd_installed = lambda: True
C.AC_POLL_T = 0.1; C.HISTORY_T = 0.2; C.STALL_T = 1.0; C.HHD_POLL_T = 0.1
logging.basicConfig(level=logging.WARNING, format="  log: %(message)s")
def mk(i, name, files, cpus=False):
    p = f"{hwroot}/hwmon{i}"; os.makedirs(p)
    for k, v in {"name": name, **files}.items(): open(f"{p}/{k}", "w").write(v)
    if cpus: os.makedirs(f"{p}/device"); open(f"{p}/device/local_cpus","w").write("ff")
    return p
fan = mk(0, "gpdfan", {"pwm1": "0", "pwm1_enable": "2", "fan1_input": "0"})
gpu = mk(1, "amdgpu", {"temp1_input": "50000"}, cpus=True)
k10 = mk(2, "k10temp", {"temp1_input": "60000"}, cpus=True)
os.makedirs(root + "/ps/ADP1"); open(root+"/ps/ADP1/type","w").write("Mains"); open(root+"/ps/ADP1/online","w").write("0")
r = lambda f: open(fan + "/" + f).read().strip()
w = lambda p, v: open(p, "w").write(str(v))
fake = {"stuck": False}
def fan_sim():  # rpm follows pwm with lag
    rpm = 0.0
    while True:
        pct = int(r("pwm1")) / 2.55 if r("pwm1_enable") == "1" else 45
        tgt = 0 if pct < 15 or fake["stuck"] else 2348 + (pct - 23.5) * 48.7
        rpm += (tgt - rpm) * 0.3
        w(fan + "/fan1_input", int(max(0, rpm)))
        time.sleep(0.2)
threading.Thread(target=fan_sim, daemon=True).start()
ok = lambda c, msg: print(("PASS " if c else "FAIL ") + msg)

# migration of a v0.4 flat settings file
sp = root + "/settings.json"
json.dump({"mode": "manual_junction", "fixed": 33, "curves": {"manual_edge": {"60": 77}}, "early_boot": True}, open(sp, "w"))

async def main():
    c = C.FanController(sp)
    ok(c.settings["default"]["mode"] == "manual_junction" and c.settings["default"]["fixed"] == 33
       and c.settings["default"]["curves"]["manual_edge"][60] == 77 and c.settings["early_boot"], "migrate flat v0.4 settings")
    task = asyncio.get_event_loop().create_task(c.run())
    await asyncio.sleep(1.5)
    ok(r("pwm1_enable") == "1" and H.heartbeat_age() is not None and H.heartbeat_age() < 2, "control + heartbeat")

    # --- responses (junction curve, tctl 60 -> default 55%)
    for resp in ("linear", "instant"):
        c.set_response(resp); await asyncio.sleep(1.0)
        s = c.status(); ok(abs(s["v_curr"] - 55) < 1, f"{resp}: 60C -> {s['v_curr']}% (want 55)")
    c.set_response("instant"); w(k10 + "/temp1_input", 67500); await asyncio.sleep(1.0)
    s = c.status(); ok(abs(s["v_curr"] - 65) < 1, f"instant interp 67.5C -> {s['v_curr']}% (want 65)")
    w(k10 + "/temp1_input", 66500); await asyncio.sleep(1.0)
    ok(abs(c.status()["v_curr"] - 65) < 1, "instant hysteresis: 66.5C keeps 65%")
    w(k10 + "/temp1_input", 64000); await asyncio.sleep(1.0)
    ok(c.status()["v_curr"] < 60, f"instant drop after 3.5C -> {c.status()['v_curr']}%")
    c.set_response("linear"); await asyncio.sleep(0.5); w(k10 + "/temp1_input", 80000)
    await asyncio.sleep(2.0); v = c.status()["v_curr"]
    ok(55 < v < 85, f"linear ramps gradually (2s after jump to 80C: {v}%)")

    # --- presets
    c.apply_preset("manual_junction", "quiet")
    ok(c.cfg["curves"]["manual_junction"][60] == 40, "quiet preset applied")

    # --- failsafe
    w(k10 + "/temp1_input", 96000); await asyncio.sleep(1.5)
    ok(r("pwm1") == "255" and c.status()["failsafe_active"], "failsafe 96C -> pwm 255")
    w(k10 + "/temp1_input", 92000); await asyncio.sleep(1.5)
    ok(c.status()["failsafe_active"], "failsafe holds at 92C (hysteresis)")
    w(k10 + "/temp1_input", 89000); await asyncio.sleep(1.5)
    ok(not c.status()["failsafe_active"] and int(r("pwm1")) < 255, f"failsafe cleared at 89C (pwm {r('pwm1')})")

    # --- RPM mode
    c.set_mode("rpm"); c.set_rpm(3500); await asyncio.sleep(10)
    rpm = int(r("fan1_input")); ok(abs(rpm - 3500) < 300, f"rpm mode converges: {rpm} (want ~3500)")
    c.set_rpm(5000); await asyncio.sleep(10)
    rpm = int(r("fan1_input")); ok(abs(rpm - 5000) < 300, f"rpm mode step: {rpm} (want ~5000)")

    # --- stall
    c.set_mode("fixed"); c.set_fixed(60); fake["stuck"] = True; await asyncio.sleep(8)
    s = c.status(); ok(s["stalled"] and r("pwm1_enable") == "2" and s["last_error"], "stall -> EC + error")
    fake["stuck"] = False; c.clear_stall(); await asyncio.sleep(1.5)
    ok(not c.status()["stalled"] and r("pwm1_enable") == "1", "clear_stall resumes control")

    # --- AC profile
    c.set_ac_profile(True); c.settings["ac"]["fixed"] = 80  # edit AC copy directly
    w(root + "/ps/ADP1/online", 1); await asyncio.sleep(1.5)
    st = c.get_settings(); ok(st["scope"] == "ac" and r("pwm1") == str(round(0.8 * 255)), f"AC -> ac profile (pwm {r('pwm1')})")
    w(root + "/ps/ADP1/online", 0); await asyncio.sleep(1.5)
    ok(c.get_settings()["scope"] == "default" and r("pwm1") == str(round(0.6 * 255)), "battery -> default profile")

    # --- game profile
    c.set_game(1245620, "ELDEN RING"); c.set_game_profile(True); c.set_fixed(30); await asyncio.sleep(1.2)
    st = c.get_settings(); ok(st["scope"] == "game" and r("pwm1") == str(round(0.3 * 255)), "game profile active, edits go to game")
    ok(c.settings["default"]["fixed"] == 60, "default untouched by game edit")
    c.set_game(0); await asyncio.sleep(1.2)
    ok(c.get_settings()["scope"] == "default" and r("pwm1") == str(round(0.6 * 255)), "game exit -> default")
    c.set_game(1245620, "ELDEN RING"); await asyncio.sleep(1.2)
    ok(c.get_settings()["scope"] == "game", "game relaunch -> game profile again")
    ok([g["name"] for g in c.get_settings()["game_profiles"]] == ["ELDEN RING"], "game profile list")
    c.set_game(0)

    # --- HHD conflict detection
    c.hhd = True; w(root + "/state.yml", "tdp:\n  unified:\n    fan:\n      mode: disabled\n")
    H.hhd_running = lambda: True; await asyncio.sleep(1.2)
    ok(not c.status()["hhd_conflict"], "HHD running, fan disabled -> no conflict")
    w(root + "/state.yml", "tdp:\n  unified:\n    fan:\n      mode: manual_edge\n"); await asyncio.sleep(1.2)
    ok(c.status()["hhd_conflict"], "HHD fan curve enabled -> conflict")

    # --- history
    h = c.get_history(); ok(len(h) > 20 and {"t", "edge", "tctl", "pct", "rpm"} <= set(h[-1]), f"history samples: {len(h)}")

    # --- save/reload roundtrip
    c._save_now(); c2 = C.FanController(sp)
    ok(c2.settings["games"]["1245620"]["config"]["fixed"] == 30 and c2.settings["ac"]["fixed"] == 80, "settings roundtrip")

    # --- watchdog: simulate crash (task killed without release)
    task.cancel()
    try: await task
    except asyncio.CancelledError: pass
    ok(not E.watchdog_check(), "watchdog idle while heartbeat fresh")
    E.WD_TIMEOUT = 1.0; await asyncio.sleep(1.5)
    ok(E.watchdog_check() and r("pwm1_enable") == "2", "watchdog: stale heartbeat -> EC")
    # disabled mode clears heartbeat
    c3 = C.FanController(sp); c3.set_game(0); c3.settings["default"]["mode"] = "disabled"; c3._step()
    ok(H.heartbeat_age() is None, "disabled mode: no heartbeat")

asyncio.run(main())
