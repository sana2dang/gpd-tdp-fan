import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
ROOT = _os.path.dirname(HERE)
import asyncio, os, sys, tempfile, json, logging, stat, time
root = tempfile.mkdtemp(); hwroot = root + "/hwmon"; os.makedirs(hwroot)
sys.path.insert(0, _os.path.join(ROOT, "py_modules"))
from gpd_tdp_fan import hw as H, controller as C, tdp as T, smu as S
sys.path.insert(0, HERE); import importlib.util as _u
_spec = _u.spec_from_file_location("fs", _os.path.join(HERE, "fake_smu.py")); FS = _u.module_from_spec(_spec); _spec.loader.exec_module(FS)
H.HWMON_DIR = hwroot; T.HWMON_DIR = hwroot; H.POWER_DIR = root + "/ps"; T.POWER_DIR = root + "/ps"; H.HEARTBEAT = root + "/hb"
H.HHD_STATE_FILES = []; H.HHD_STATE_GLOBS = []
os.makedirs(root + "/cpufreq/policy0"); os.makedirs(root + "/cpufreq/policy1")
for p in ("policy0", "policy1"): open(f"{root}/cpufreq/{p}/boost", "w").write("1")
T.POLICY_GLOB = root + "/cpufreq/policy*/boost"; T.LEGACY_BOOST = root + "/nope"
C.TDP_REAPPLY_T = 1.0; C.HISTORY_T = 0.2; C.AC_POLL_T = 0.1
logging.basicConfig(level=logging.WARNING, format="  log: %(message)s")
ok = lambda c, msg: print(("PASS " if c else "FAIL ") + msg)
def mk(i, name, files, cpus=False):
    p = f"{hwroot}/hwmon{i}"; os.makedirs(p)
    for k, v in {"name": name, **files}.items(): open(f"{p}/{k}", "w").write(v)
    if cpus: os.makedirs(f"{p}/device"); open(f"{p}/device/local_cpus","w").write("ff")
    return p
home = root + "/home"; runtime = root + "/runtime"
sd = home + "/homebrew/plugins/SimpleDeckyTDP/bin"; os.makedirs(sd)
calls = root + "/calls.log"; mode = root + "/mode"
open(mode, "w").write("ok")
open(sd + "/ryzenadj", "w").write(f"""#!/bin/sh
echo "$@" >> {calls}
echo "no compatible ryzen_smu kernel module found, fallback to /dev/mem"
if [ "$(cat {mode})" = ok ]; then
  shift; echo "Successfully set stapm_limit to $1"; exit 0
else
  echo "Unable to set stapm_limit"; exit 1
fi
""")
os.chmod(sd + "/ryzenadj", 0o755); open(sd + "/LICENSE-ryzenadj", "w").write("LGPL")
os.makedirs(root + "/ps/BAT0"); open(root+"/ps/BAT0/status","w").write("Discharging"); open(root+"/ps/BAT0/power_now","w").write("12500000")
def ncalls(): return len(open(calls).read().splitlines()) if os.path.exists(calls) else 0
def last(): return open(calls).read().splitlines()[-1]

async def main():
    # --- no fan at all: TDP-only loop must still work
    gpu = mk(1, "amdgpu", {"temp1_input": "50000", "power1_input": "9300000"}, cpus=True)
    sp = root + "/s.json"
    json.dump({"default": {"mode": "disabled", "tdp": {"enabled": True, "watts": 10}}}, open(sp, "w"))
    c = C.FanController(sp, manage_tdp=True, runtime_dir=runtime, home=home)
    c.smu = S.Smu("CEZANNE", pci_factory=FS.FakeSmu())   # force the ryzenadj fallback path in this test
    ok(not os.path.exists(runtime + "/bin/ryzenadj"), "no longer copies SimpleDeckyTDP's ryzenadj")
    ok(c.ryzenadj and c.ryzenadj.endswith("SimpleDeckyTDP/bin/ryzenadj"), "finds ryzenadj as fallback")
    ok(c.info is None, "no fan hwmon in this test phase")
    task = asyncio.get_event_loop().create_task(c.run()); await asyncio.sleep(0.6)
    ok(ncalls() == 1 and "--stapm-limit 10000 --fast-limit 10000 --slow-limit 10000 --tctl-temp 95" in last(), "TDP-only loop applies 10W")
    st = c.status()["tdp"]
    ok(st["applied"] == 10 and st["error"] is None and st["soc_w"] == 9.3 and st["bat_w"] == 12.5, f"status: applied/soc/bat {st['applied']} {st['soc_w']} {st['bat_w']}")
    ok(st["sdtdp_conflict"], "SimpleDeckyTDP installed + TDP on -> conflict flag")
    task.cancel()
    try: await task
    except asyncio.CancelledError: pass

    # --- with fan
    fan = mk(0, "gpdfan", {"pwm1": "0", "pwm1_enable": "2", "fan1_input": "3000"})
    mk(2, "k10temp", {"temp1_input": "60000"}, cpus=True)
    c = C.FanController(sp, manage_tdp=True, runtime_dir=runtime, home=home)
    c.smu = S.Smu("CEZANNE", pci_factory=FS.FakeSmu())
    c.settings["tdp_interval"] = 1.0   # test speed (UI minimum is 3s)
    task = asyncio.get_event_loop().create_task(c.run()); await asyncio.sleep(0.5)
    n0 = ncalls()
    c.set_tdp("watts", 18); await asyncio.sleep(0.4)
    ok(ncalls() == n0 + 1 and "--stapm-limit 18000" in last(), "change watts -> applied immediately")
    await asyncio.sleep(2.3)
    ok(ncalls() >= n0 + 2, f"periodic reapply ({ncalls()-n0-1} reapplies in ~2.3s at 1s period, disabled-mode loop 2s)")
    c.set_tdp("watts", 99); ok(c.cfg["tdp"]["watts"] == 30, "watts clamped to tdp_max 30")
    c.set_tdp("watts", 18)
    # cpu boost
    c.set_tdp("cpu_boost", False); await asyncio.sleep(0.4)
    ok(open(root + "/cpufreq/policy0/boost").read() == "0" and open(root + "/cpufreq/policy1/boost").read() == "0", "cpu boost off written to all policies")
    ok(c.status()["tdp"]["cpu_boost"] is False, "status reads cpu boost")
    c.set_tdp("cpu_boost", True); await asyncio.sleep(0.4)
    # resume detection
    n1 = ncalls(); c._last_tdp = time.monotonic(); c._clock_offset -= 60; c._wake.set(); await asyncio.sleep(0.3)
    ok(ncalls() == n1 + 1, "resume (clock jump) -> immediate reapply")
    # failure
    open(mode, "w").write("fail"); c.set_tdp("watts", 12); await asyncio.sleep(0.4)
    st = c.status()["tdp"]; ok(st["applied"] is None and "Unable to set" in (st["error"] or ""), f"failure reported: {st['error']}")
    ok(open(fan + "/pwm1_enable").read() in ("2",) , "fan untouched by TDP error (mode disabled -> EC)")
    nf = ncalls(); c._wake.set(); await asyncio.sleep(0.3); c._wake.set(); await asyncio.sleep(0.3)
    ok(ncalls() == nf, "failed attempt is not retried on every loop")
    open(mode, "w").write("ok"); await asyncio.sleep(2.6)
    ok(c.status()["tdp"]["applied"] == 12 and c.status()["tdp"]["error"] is None, "recovers on next reapply")
    # per-game TDP
    c.set_game(570, "Dota 2"); c.set_game_profile(True); c.set_tdp("watts", 25); await asyncio.sleep(0.4)
    ok("--stapm-limit 25000" in last() and c.settings["default"]["tdp"]["watts"] == 12, "game profile has own TDP, default untouched")
    c.set_game(0); await asyncio.sleep(0.4)
    ok("--stapm-limit 12000" in last(), "game exit -> default TDP re-applied")
    # disable TDP -> no further calls
    c.set_tdp("enabled", False); n2 = ncalls(); await asyncio.sleep(2.5)
    ok(ncalls() == n2 and c.status()["tdp"]["applied"] is None, "TDP off -> ryzenadj no longer called")
    # history has soc
    h = c.get_history(); ok(h and h[-1].get("soc") == 9.3, "history carries SoC power")
    # built-in SMU path: ryzenadj must not be spawned
    fake = FS.FakeSmu(); c.smu = S.Smu("HAWKPOINT", pci_factory=fake)
    c.set_tdp("enabled", True); c.set_tdp("watts", 9); nb = ncalls(); await asyncio.sleep(0.4)
    st = c.status()["tdp"]
    ok(ncalls() == nb and ("mp1", 0x14, 9000) in fake.log and st["method"] == "builtin" and st["applied"] == 9, f"built-in SMU used, no ryzenadj process (method={st['method']})")
    c.set_tdp("enabled", False)
    # settings roundtrip
    c._save_now(); c2 = C.FanController(sp, manage_tdp=False)
    ok(c2.settings["games"]["570"]["config"]["tdp"]["watts"] == 25 and c2.settings["default"]["tdp"]["enabled"] is False, "TDP settings roundtrip")
    ok(c2.status()["tdp"]["managed"] is False and c2.ryzenadj is None, "boot-service controller does not manage TDP")
    task.cancel()
    try: await task
    except asyncio.CancelledError: pass

    # migration: old flat / v0.5 settings get default tdp block
    s = C._sanitize_settings({"default": {"mode": "fixed", "fixed": 40}})
    ok(s["default"]["tdp"] == {"enabled": False, "watts": 15, "cpu_boost": True} and s["tdp_max"] == 30, "v0.5 settings -> TDP off by default")
asyncio.run(main())
