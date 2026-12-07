"""Tests for the performance-overlay feature (presets.conf management + status text)."""
import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
ROOT = _os.path.dirname(HERE)
import os
import sys
import tempfile

sys.path.insert(0, _os.path.join(ROOT, "py_modules"))
from gpd_tdp_fan import overlay as ov  # noqa: E402

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
    else:
        failed += 1
        print("FAIL:", name)


def read(p):
    with open(p) as f:
        return f.read()


# ---- text ----
check("tdp off", ov.tdp_text(False, None, None) == "auto")
check("tdp ok", ov.tdp_text(True, 15, None) == "15W")
check("tdp err", ov.tdp_text(True, None, "x") == "ERR")
check("fan manual", ov.fan_text(True, True, 44.6) == "45%")
check("fan ec", ov.fan_text(True, False, None) == "auto")
check("fan none", ov.fan_text(False, False, None) == "-")
check("fan failsafe", ov.fan_text(True, True, 50, True) == "100%!")
ALL = {"tdp": "15W", "soc": "14.2W", "fan": "45%", "temp": "72\u00b0C", "time": "21:05", "bat": "83%", "rem": "2:35", "pwr": "14.2W", "net": "WIFI"}
check("line canonical", ov.line_text(ALL, ov.ITEM_KEYS)
      == "TDP  15W  SoC 14.2W  FAN  45%  TEMP 72\u00b0C  21:05  BAT   83%  LEFT  2:35  PWR 14.2W  WIFI")
check("line user order", ov.line_text(ALL, ["temp", "tdp", "bat", "fan"]) == "TEMP 72\u00b0C  TDP  15W  BAT   83%  FAN  45%")
check("dedupe/invalid", ov.line_text(ALL, ["fan", "fan", "bogus", "tdp"]) == "FAN  45%  TDP  15W")
check("normalize order", ov.normalize_order(["bat", "x", "tdp"]) == ["bat", "tdp", "soc", "fan", "temp", "time", "rem", "pwr", "net"])
check("normalize bad", ov.normalize_order("nope") == list(ov.ITEM_KEYS))
L3o = ov.level_lines(3, ["temp", "tdp"])
check("lv3 follows order", [l for l in L3o if l.startswith("custom_text")] == ["custom_text=TEMP", "custom_text=TDP"])
check("no position lines", not any(l.startswith("position") for lv in (1, 2, 3) for l in ov.level_lines(lv, ov.ITEM_KEYS)))
check("rem text", ov.rem_text(2.58) == "2:35" and ov.rem_text("ac") == "AC" and ov.rem_text(None) == "-"
      and ov.rem_text(500) == "99:59" and ov.rem_text(0.04) == "0:02" and ov.rem_text(float("nan")) == "-")
L1, L2, L3 = (ov.level_lines(i, ov.ITEM_KEYS) for i in (1, 2, 3))
check("ascii only", all(ord(c) < 128 for c in "".join(L1 + L2 + L3)))
check("lv1 not fps_only", "horizontal" in L1 and not any("fps_only" in l for l in L1))
check("lv1/2 use line", "exec=cat /run/gpd-tdp-fan/ov-line" in L1 and "exec=cat /run/gpd-tdp-fan/ov-line" in L2)
check("lv3 rows per item", sum(l.startswith("exec=") for l in L3) == 9 and "custom_text=TIME" in L3 and "custom_text=LEFT" in L3
      and "custom_text=PWR" in L3 and "custom_text=NET" in L3)
check("lv3 default items", sum(l.startswith("exec=") for l in ov.level_lines(3, [])) == 2)
import itertools
SAMPLES = {"tdp": ["4W", "15W", "40W", "auto", "ERR"], "soc": ["-", "3.1W", "14.2W", "45.0W"],
           "fan": ["-", "0%", "45%", "100%", "auto"], "temp": ["-", "9\u00b0C", "72\u00b0C"],
           "time": ["09:05", "21:59"], "bat": ["-", "5%", "83%", "100%", "100%+", "7%+"],
           "rem": ["-", "AC", "0:05", "3:45", "99:59"], "pwr": ["AC", "3.1W", "14.2W", "99.9W"],
           "net": ["WIFI", "LAN"]}
for icons in (False, True):
    lens = set()
    for combo in itertools.product(*SAMPLES.values()):
        lens.add(len(ov.line_text(dict(zip(SAMPLES, combo)), ov.ITEM_KEYS, icons)))
    check(f"fixed width icons={icons} {sorted(lens)}", len(lens) == 1)
check("default line", ov.line_text(ALL, ["tdp", "fan"]) == "TDP  15W  FAN  45%")
ic = ov.line_text(ALL, ov.ITEM_KEYS, icons=True)
check("icons shorter", len(ic) < len(ov.line_text(ALL, ov.ITEM_KEYS)) * 0.7)
check("icons in FK range", all(0xF000 <= ord(c) <= 0xF35F for c in ic if ord(c) > 0xFF))
check("icon temp no C", "\uf2c972\u00b0" in ic and "\u00b0C" not in ic)
check("bat icon full", ov._bat_icon("100%") == ("\uf240", "100%") and ov._bat_icon("5%")[0] == "\uf244")
check("bat icon charging", ov._bat_icon("40%+") == (ov.ICON_PLUG, "40%"))
check("bat icon unknown", ov._bat_icon("-")[1] == "-")
check("pwr text", ov.pwr_text(14.24) == "14.2W" and ov.pwr_text(None) == "AC" and ov.pwr_text(250) == "99.9W")
check("net text", ov.net_text("wifi") == "WIFI" and ov.net_text("eth") == "LAN" and ov.net_text(None) == "")
for icons in (False, True):
    on = ov.line_text({**ALL, "net": "LAN"}, ["tdp", "net", "fan"], icons)
    off = ov.line_text({**ALL, "net": ""}, ["tdp", "net", "fan"], icons)
    check(f"net hidden when offline icons={icons}", off == ov.line_text(ALL, ["tdp", "fan"], icons) and len(on) > len(off))
    check(f"net only, offline -> empty icons={icons}", ov.line_text({"net": ""}, ["net"], icons) == "")
check("net icons", ov.line_text(ALL, ["net"], True) == "\uf1eb" and ov.line_text({"net": "LAN"}, ["net"], True) == "\uf0e8")
check("pwr icon", ov.line_text(ALL, ["pwr"], True) == "\uf0e414.2W")
check("soc text", ov.soc_text(14.24) == "14.2W" and ov.soc_text(None) == "-")
check("temp text", ov.temp_text(71.6) == "72\u00b0C")
check("time text", len(ov.time_text()) == 5 and ov.time_text()[2] == ":")
check("bat text", ov.bat_text(83, False) == "83%" and ov.bat_text(83, True) == "83%+" and ov.bat_text(None, False) == "-")
with tempfile.TemporaryDirectory() as d:
    os.makedirs(os.path.join(d, "AC")); os.makedirs(os.path.join(d, "BAT0"))
    open(os.path.join(d, "AC", "type"), "w").write("Mains\n")
    open(os.path.join(d, "BAT0", "type"), "w").write("Battery\n")
    open(os.path.join(d, "BAT0", "capacity"), "w").write("77\n")
    open(os.path.join(d, "BAT0", "status"), "w").write("Discharging\n")
    check("read battery", ov.read_battery(d) == (77, False))
    open(os.path.join(d, "BAT0", "status"), "w").write("Charging\n")
    check("read battery charging", ov.read_battery(d) == (77, True))
    check("no battery", ov.read_battery(os.path.join(d, "x")) == (None, False))
    open(os.path.join(d, "BAT0", "charge_now"), "w").write("3000000\n")      # 3 Ah
    open(os.path.join(d, "BAT0", "voltage_now"), "w").write("15400000\n")    # 15.4 V
    check("energy from charge", abs(ov.read_battery_energy(d) - 46.2) < 1e-6)
    open(os.path.join(d, "BAT0", "energy_now"), "w").write("40000000\n")     # 40 Wh
    check("energy_now", ov.read_battery_energy(d) == 40.0)


def mk_if(root, name, typ="1", oper="up", carrier="1", wireless=False, device=True):
    d = os.path.join(root, name)
    os.makedirs(d)
    for f, v in (("type", typ), ("operstate", oper), ("carrier", carrier)):
        open(os.path.join(d, f), "w").write(v + "\n")
    if device:
        os.makedirs(os.path.join(d, "device"))
    if wireless:
        os.makedirs(os.path.join(d, "wireless"))


def mk_route(path, *ifaces):
    with open(path, "w") as f:
        f.write("Iface\tDestination\tGateway\tFlags\n")
        for n in ifaces:
            f.write(f"{n}\t00000000\t0101A8C0\t0003\n{n}\t0001A8C0\t00000000\t0001\n")


with tempfile.TemporaryDirectory() as d:
    net, route = os.path.join(d, "net"), os.path.join(d, "route")
    os.makedirs(net)
    mk_if(net, "lo", typ="772", device=False)
    mk_if(net, "docker0", device=False)                          # virtual: ignored
    mk_if(net, "wlan0", oper="dormant", wireless=True)
    mk_route(route)
    check("net none", ov.read_network(net, route) is None)
    check("net no sysfs", ov.read_network(os.path.join(d, "x"), route) is None)
    open(os.path.join(net, "wlan0", "operstate"), "w").write("up\n")
    check("net wifi", ov.read_network(net, route) == "wifi")
    mk_if(net, "enp1s0", oper="down", carrier="0")
    check("eth unplugged", ov.read_network(net, route) == "wifi")
    open(os.path.join(net, "enp1s0", "operstate"), "w").write("up\n")
    open(os.path.join(net, "enp1s0", "carrier"), "w").write("1\n")
    check("eth before wifi", ov.read_network(net, route) == "eth")
    mk_route(route, "wlan0")
    check("default route wins", ov.read_network(net, route) == "wifi")
    mk_route(route, "tun0")
    check("route via vpn -> eth first", ov.read_network(net, route) == "eth")

# ---- presets.conf ----
with tempfile.TemporaryDirectory() as home:
    path = ov.presets_path(home)
    # fresh install creates dir + file with level 3
    r = ov.sync(home, [3])
    check("fresh ok", r["ok"] and r["applied"] == [3])
    t = read(path)
    check("has header", "[preset 3]" in t and "legacy_layout=0" in t)
    check("has exec", "exec=cat /run/gpd-tdp-fan/ov-tdp" in t and "exec=cat /run/gpd-tdp-fan/ov-fan" in t)
    check("large font default", "no_small_font=1" in t)
    ov.sync(home, [3], large=False)
    check("small font", "no_small_font" not in read(path))
    ov.sync(home, [3])
    check("installed_levels", ov.installed_levels(home) == [3])
    # idempotent
    m = os.path.getmtime(path)
    r = ov.sync(home, [3])
    check("idempotent", read(path) == t)
    # add level 2
    ov.sync(home, [2, 3])
    t2 = read(path)
    check("two levels", t2.count("[preset") == 2 and "inherit" in t2)
    check("installed 2,3", ov.installed_levels(home) == [2, 3])
    # remove -> file deleted (only ours)
    ov.sync(home, [])
    check("removed file", not os.path.exists(path))

    # user's own file is preserved, their level is not overwritten
    os.makedirs(os.path.dirname(path), exist_ok=True)
    user = "[preset 4]\nfull\nfont_size=20\n\n[preset 3]\nfps\n"
    with open(path, "w") as f:
        f.write(user)
    r = ov.sync(home, [2, 3])
    t = read(path)
    check("user skipped 3", r["skipped"] == [3] and r["applied"] == [2])
    check("user content kept", "font_size=20" in t and "[preset 3]\nfps" in t)
    ov.sync(home, [])
    check("user restored exactly", read(path).strip() == user.strip())

    # the manual test preset from the guide is replaced
    with open(path, "w") as f:
        f.write("[preset 3]\nlegacy_layout=0\nfps\ncustom_text=GPD\nexec=cat /tmp/gtf-test.txt\n")
    r = ov.sync(home, [3])
    t = read(path)
    check("test preset replaced", r["applied"] == [3] and "gtf-test" not in t and t.count("[preset 3]") == 1)
    ov.sync(home, [])
    check("test preset gone", not os.path.exists(path))

    # user file with test section + another section: only the test section is dropped
    with open(path, "w") as f:
        f.write("[preset 1]\nfps_only\n\n[preset 3]\nexec=cat /tmp/gtf-test.txt\n")
    ov.sync(home, [3])
    t = read(path)
    check("other kept", "[preset 1]\nfps_only" in t and "gtf-test" not in t)
    ov.sync(home, [])
    check("other only", read(path).strip() == "[preset 1]\nfps_only")

    # status writer
    rd = os.path.join(home, "run")
    w = ov.StatusWriter(rd)
    w.update({"tdp": "15W", "fan": "45%"}, ["tdp", "fan"])
    check("status tdp", read(os.path.join(rd, "ov-tdp")) == "15W\n")
    check("status fan", read(os.path.join(rd, "ov-fan")) == "45%\n")
    check("status line", read(os.path.join(rd, "ov-line")) == "TDP  15W  FAN  45%\n")
    w.update(ALL, ov.ITEM_KEYS)
    check("utf8 degree", read(os.path.join(rd, "ov-temp")) == "72\u00b0C\n")
    w.update({"tdp": "15W", "fan": "45%"}, ["tdp", "fan"])
    check("status perm", oct(os.stat(os.path.join(rd, "ov-fan")).st_mode & 0o777) == "0o644")
    m = os.stat(os.path.join(rd, "ov-tdp")).st_mtime_ns
    w.update({"tdp": "15W", "fan": "46%"}, ["tdp", "fan"])
    check("no rewrite unchanged", os.stat(os.path.join(rd, "ov-tdp")).st_mtime_ns == m)
    w.clear()
    check("cleared", not os.path.exists(os.path.join(rd, "ov-tdp")))

# ---- mangoapp live reload ----
with tempfile.TemporaryDirectory() as d:
    proc = os.path.join(d, "proc")
    cfgf = os.path.join(d, "mangohud.ABC123")
    with open(cfgf, "w") as f:
        f.write("preset=1\nno_display\n")
    for pid, comm, env in (("100", "mangoapp", b"HOME=/home/deck\0MANGOHUD_CONFIGFILE=" + cfgf.encode() + b"\0"),
                           ("200", "steam", b"MANGOHUD_CONFIGFILE=/nope\0"),
                           ("abc", "mangoapp", b"")):
        os.makedirs(os.path.join(proc, pid))
        with open(os.path.join(proc, pid, "comm"), "w") as f:
            f.write(comm + "\n")
        with open(os.path.join(proc, pid, "environ"), "wb") as f:
            f.write(env)
    check("find mangoapp cfg", ov._mangoapp_configs(proc) == [cfgf])
    before = os.stat(cfgf).st_mtime_ns
    import time as _t
    _t.sleep(0.01)
    check("poke count", ov.poke_mangoapp(proc) == 1)
    check("content unchanged", read(cfgf) == "preset=1\nno_display\n")
    check("mtime bumped (IN_MODIFY)", os.stat(cfgf).st_mtime_ns > before)
    check("no proc", ov.poke_mangoapp(os.path.join(d, "none")) == 0)

# ---- controller integration ----
import asyncio  # noqa: E402
import types  # noqa: E402

sys.path.insert(0, HERE)
from gpd_tdp_fan import controller as ctl  # noqa: E402

with tempfile.TemporaryDirectory() as d:
    home = os.path.join(d, "home")
    os.makedirs(home)
    writes = {}

    class W(ov.StatusWriter):
        def update(self, values, items, icons=False):
            writes.clear()
            writes.update(values)
            writes["_items"] = list(items)

        def clear(self):
            writes.clear()

    orig = ov.StatusWriter
    ov.StatusWriter = W

    async def main():
        fc = ctl.FanController(os.path.join(d, "s.json"), manage_tdp=False, home=home)
        check("overlay default off", fc.settings["overlay"] is False and fc.status()["overlay"]["enabled"] is False)
        fc.set_option("overlay", True)
        check("presets written 1,2", ov.installed_levels(home) == [1, 2])
        check("status levels", fc.status()["overlay"]["levels"] == [1, 2])
        fc.tdp_applied = 15
        fc._overlay_tick()
        check("tick wrote", writes.get("tdp") == "auto" and writes.get("fan") == "-" and writes["_items"] == ["tdp", "fan"])
        for k in ("ov_soc", "ov_temp", "ov_time", "ov_bat", "ov_rem", "ov_pwr", "ov_net"):
            fc.set_option(k, True)
        fc.soc_w = 12.34
        fc.last_temps = (55.0, 71.0)
        fc._overlay_tick()
        check("all items", writes["_items"] == list(ov.ITEM_KEYS) and writes["soc"] == "12.3W" and writes["temp"] == "71\u00b0C")
        check("new items written", "pwr" in writes and "net" in writes)
        check("net in status", "net" in fc.status()["overlay"])
        for k in ("ov_tdp", "ov_fan", "ov_soc", "ov_temp", "ov_time", "ov_bat", "ov_rem", "ov_pwr", "ov_net"):
            fc.set_option(k, False)
        fc._overlay_tick()
        check("none -> default items", writes["_items"] == ["tdp", "fan"])
        fc.set_option("ov_tdp", True); fc.set_option("ov_fan", True)
        check("toast option", fc.settings["hotkey_toast_ds"] == 10)
        check("icons default", fc.settings["overlay_icons"] is True)
        # remaining time: energy / smoothed discharge power
        powers = iter([10.0, 10.0, 20.0])
        ctl.tdp.read_battery_power = lambda: next(powers)
        ov.read_battery_energy = lambda ps_root=None: 30.0
        h1 = fc._remaining_hours(now=100.0)
        check("rem first", abs(h1 - 3.0) < 1e-9)
        fc._remaining_hours(now=101.0)
        h3 = fc._remaining_hours(now=131.0)          # power jumped to 20 W, 30 s later
        check("rem smoothed", 1.5 < h3 < 3.0)
        ctl.tdp.read_battery_power = lambda: None
        check("rem charging", fc._remaining_hours(now=140.0) == "ac" and fc._rem_ema is None)
        # display order
        fc.set_option("ov_rem", False)
        fc.set_option("ov_bat", True); fc.set_option("ov_temp", True)
        fc.set_overlay_order(["bat", "temp", "tdp"])
        check("order saved", fc.settings["ov_order"][:3] == ["bat", "temp", "tdp"] and len(fc.settings["ov_order"]) == 9)
        check("items follow order", fc.overlay_items() == ["bat", "temp", "tdp", "fan"])
        fc._overlay_tick()
        check("tick uses order", writes["_items"][:3] == ["bat", "temp", "tdp"])
        check("order in options", fc.get_settings()["options"]["ov_order"][0] == "bat")
        fc3 = ctl.FanController(os.path.join(d, "s.json"), manage_tdp=False, home=home)
        check("order persisted", fc3.settings["ov_order"][:3] == ["bat", "temp", "tdp"])
        check("position setting gone", "overlay_position" not in fc3.settings)
        # settings from an older version (7 items) get the new items appended, switched off
        import json
        with open(os.path.join(d, "old.json"), "w") as f:
            json.dump({"overlay": True, "ov_order": ["rem", "tdp", "soc", "fan", "temp", "time", "bat"]}, f)
        fo = ctl.FanController(os.path.join(d, "old.json"), manage_tdp=False, home=home)
        check("old order extended", fo.settings["ov_order"] == ["rem", "tdp", "soc", "fan", "temp", "time", "bat", "pwr", "net"])
        check("new items off", fo.settings["ov_pwr"] is False and fo.settings["ov_net"] is False)
        fc._overlay_tick()
        fc.set_option("hotkey_toast_ds", 99)
        check("toast clamp", fc.settings["hotkey_toast_ds"] == 30)
        fc.set_option("overlay_lv3", True)
        fc.set_option("overlay_lv1", False)
        check("lv 2,3", ov.installed_levels(home) == [2, 3])
        fc.set_option("overlay", False)
        check("off removes", ov.installed_levels(home) == [] and not writes)
        check("in options", "overlay" in fc.get_settings()["options"])
        # persisted
        fc.set_option("overlay", True)
        fc2 = ctl.FanController(os.path.join(d, "s.json"), manage_tdp=False, home=home)
        check("persist", fc2.settings["overlay"] is True and fc2.settings["overlay_lv3"] is True and fc2.settings["overlay_lv1"] is False)
        fc2.overlay_remove()
        check("remove", not os.path.exists(ov.presets_path(home)))

    asyncio.run(main())
    ov.StatusWriter = orig

print(f"overlay: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
