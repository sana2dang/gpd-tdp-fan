import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
ROOT = _os.path.dirname(HERE)
import os, sys, tempfile, asyncio, json, logging
root = tempfile.mkdtemp()
sys.path.insert(0, _os.path.join(ROOT, "py_modules"))
from gpd_tdp_fan import perf as P, controller as C, hw as H, tdp as T
ok = lambda c, m: print(("PASS " if c else "FAIL ") + m)
cpu = root + "/cpu"; P.CPU_DIR = cpu; P.SMT_PATH = cpu + "/smt/control"
for i in range(4):
    d = f"{cpu}/cpu{i}/cpufreq"; os.makedirs(d)
    open(d + "/scaling_governor", "w").write("powersave")
    open(d + "/scaling_available_governors", "w").write("performance powersave")
    open(d + "/energy_performance_preference", "w").write("balance_performance")
    open(d + "/energy_performance_available_preferences", "w").write("default performance balance_performance balance_power power")
os.makedirs(cpu + "/smt"); open(P.SMT_PATH, "w").write("on")
dev = root + "/drm/card1/device"; os.makedirs(dev); P.DRM_GLOB = root + "/drm/card*/device"
open(dev + "/power_dpm_force_performance_level", "w").write("auto")
OD = "OD_SCLK:\n0: 800Mhz\n1: 2700Mhz\nOD_RANGE:\nSCLK:     800Mhz       2700Mhz\n"
open(dev + "/pp_od_clk_voltage", "w").write(OD)
open(dev + "/pp_dpm_sclk", "w").write("0: 800Mhz\n1: 1600Mhz *\n2: 2700Mhz\n")
od_writes = []; real_write = P._write
def fake_write(p, v):
    if p.endswith("pp_od_clk_voltage"): od_writes.append(v); return True
    return real_write(p, v)
P._write = fake_write
r = lambda p: open(p).read().strip()
g = lambda i=0: r(f"{cpu}/cpu{i}/cpufreq/scaling_governor"); e = lambda i=0: r(f"{cpu}/cpu{i}/cpufreq/energy_performance_preference")
lvl = lambda: r(dev + "/power_dpm_force_performance_level")

ok(P.cpu_profiles_available() == ["power", "balance_power", "balance_performance", "performance"], f"profiles with EPP: {P.cpu_profiles_available()}")
ok(P.smt_supported() and P.gpu_supported() and P.gpu_od_range() == (800, 2700) and P.gpu_clock() == 1600, "caps: smt, gpu, OD range 800-2700, clock 1600")
a = P.PerfApplier()
ok(a.apply({"cpu": "power"}) == [] and all(e(i) == "power" and g(i) == "powersave" for i in range(4)), "CPU profile power -> EPP power on all cores")
a.apply({"cpu": "performance"}); ok(g() == "performance", "performance -> governor performance")
a.apply({"cpu": "keep"}); ok(g() == "powersave" and e() == "balance_performance", "keep -> original governor+EPP restored")
a.apply({"smt": "off"}); ok(r(P.SMT_PATH) == "off", "SMT off")
a.apply({"smt": "keep"}); ok(r(P.SMT_PATH) == "on", "SMT keep -> restored on")
a.apply({"gpu": "low"}); ok(lvl() == "low", "GPU low")
a.apply({"gpu": "fixed", "gpu_fixed": 1200}); ok(lvl() == "manual" and od_writes[-3:] == ["s 0 1200", "s 1 1200", "c"], f"GPU fixed 1200: {od_writes[-3:]}")
n = len(od_writes); a.apply({"gpu": "fixed", "gpu_fixed": 1200}); ok(len(od_writes) == n, "unchanged fixed -> no rewrite")
open(dev + "/power_dpm_force_performance_level", "w").write("auto")   # e.g. reset after resume
a.apply({"gpu": "fixed", "gpu_fixed": 1200}); ok(lvl() == "manual" and len(od_writes) == n + 3, "level reset externally -> re-applied")
a.apply({"gpu": "range", "gpu_min": 3000, "gpu_max": 500}); ok(od_writes[-3:] == ["s 0 800", "s 1 2700", "c"], f"range clamped/swapped: {od_writes[-3:]}")
a.apply({"gpu": "keep"}); ok(lvl() == "auto", "GPU keep -> auto restored")
# untouched keep never writes
b = P.PerfApplier(); open(dev + "/power_dpm_force_performance_level", "w").write("high")
b.apply({"cpu": "keep", "smt": "keep", "gpu": "keep"}); ok(lvl() == "high" and g() == "powersave", "fresh 'keep' touches nothing")
# no OD support
os.rename(dev + "/pp_od_clk_voltage", dev + "/x"); ok("OD" in "".join(P.PerfApplier().apply({"gpu": "fixed", "gpu_fixed": 1000})), "no OD -> clear error")
os.rename(dev + "/x", dev + "/pp_od_clk_voltage")
# no EPP driver
for i in range(4): os.remove(f"{cpu}/cpu{i}/cpufreq/energy_performance_available_preferences")
ok(P.cpu_profiles_available() == ["balance_power", "performance"], f"profiles without EPP: {P.cpu_profiles_available()}")
for i in range(4): open(f"{cpu}/cpu{i}/cpufreq/energy_performance_available_preferences", "w").write("default performance balance_performance balance_power power")

# controller integration: per-profile perf, restore on unload
hw = root + "/hwmon"; os.makedirs(hw); H.HWMON_DIR = hw; T.HWMON_DIR = hw; H.HEARTBEAT = root + "/hb"; H.POWER_DIR = root + "/ps"; T.POWER_DIR = root + "/ps"
H.HHD_STATE_FILES = []; H.HHD_STATE_GLOBS = []
sp = root + "/s.json"; json.dump({"default": {"mode": "disabled"}}, open(sp, "w"))
open(dev + "/power_dpm_force_performance_level", "w").write("auto")
async def ctl():
    c = C.FanController(sp, manage_tdp=True, runtime_dir=root + "/rt", home=root + "/home")
    st = c.status()["perf"]; ok(st["gpu_range"] == (800, 2700) and st["gpu_clock"] == 1600 and "power" in st["cpu_profiles"], "status exposes perf caps + GPU clock")
    task = asyncio.get_event_loop().create_task(c.run()); await asyncio.sleep(0.3)
    ok(g() == "powersave" and e() == "balance_performance" and lvl() == "auto", "defaults (keep) change nothing")
    c.set_perf("cpu", "balance_power"); c.set_perf("gpu", "fixed"); await asyncio.sleep(0.3)
    ok(e() == "balance_power" and lvl() == "manual" and c.cfg["perf"]["gpu_fixed"] == 1750, f"set via controller (fixed defaults to mid {c.cfg['perf']['gpu_fixed']})")
    c.set_game(730, "CS2"); c.set_game_profile(True); c.set_perf("cpu", "performance"); c.set_perf("gpu", "high"); await asyncio.sleep(0.3)
    ok(g() == "performance" and lvl() == "high", "game profile perf applied")
    c.set_game(0); await asyncio.sleep(0.3)
    ok(g() == "powersave" and e() == "balance_power" and lvl() == "manual", "back to default profile perf")
    task.cancel()
    try: await task
    except asyncio.CancelledError: pass
    c.restore_perf(); ok(g() == "powersave" and e() == "balance_performance" and lvl() == "auto", "unload -> everything restored")
    s = C._sanitize_settings(json.load(open(sp)) if os.path.getsize(sp) else {})
    c._save_now(); s = C._sanitize_settings(json.load(open(sp))); ok(s["games"]["730"]["config"]["perf"]["cpu"] == "performance", "perf saved per profile")
asyncio.run(ctl())
