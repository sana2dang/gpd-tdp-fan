"""Tests for the controller hotkey (evdev combo -> TDP +/-)."""
import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
ROOT = _os.path.dirname(HERE)
import asyncio
import os
import struct
import sys
import tempfile

sys.path.insert(0, _os.path.join(ROOT, "py_modules"))
from gpd_tdp_fan import hotkey as hk  # noqa: E402
from gpd_tdp_fan import controller as ctl  # noqa: E402

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
    else:
        failed += 1
        print("FAIL:", name)


# ---- device discovery (layout from the user's GPD Win Mini 2025 on SteamOS) ----
PROC = """I: Bus=0019 Vendor=0000 Product=0001 Version=0000
N: Name="Power Button"
S: Sysfs=/devices/LNXSYSTM:00/LNXPWRBN:00/input/input0
H: Handlers=kbd event0

I: Bus=0003 Vendor=045e Product=028e Version=0101
N: Name="Microsoft X-Box 360 pad"
S: Sysfs=/devices/pci0000:00/0000:00:08.1/0000:c4:00.4/usb3/3-3/3-3:1.0/input/input20
H: Handlers=event20 js0

I: Bus=0003 Vendor=28de Product=11ff Version=0001
N: Name="steamos-manager"
S: Sysfs=/devices/virtual/input/input21
H: Handlers=kbd event21

I: Bus=0003 Vendor=045e Product=028e Version=0001
N: Name="Microsoft X-Box 360 pad 0"
S: Sysfs=/devices/virtual/input/input22
H: Handlers=event22 js1

I: Bus=0003 Vendor=0001 Product=0001 Version=0001
N: Name="  Keyboard for Windows"
S: Sysfs=/devices/pci0000:00/usb1/1-1/input/input19
H: Handlers=sysrq kbd leds event19
"""
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "devices")
    with open(p, "w") as f:
        f.write(PROC)
    pads = hk.find_gamepads(p, d)
    check("only physical pad", pads == [("Microsoft X-Box 360 pad", "/dev/input/event20")])
    # no Sysfs line: fall back to /sys/class/input/eventN/device
    with open(p, "w") as f:
        f.write('N: Name="Pad"\nH: Handlers=event5 js0\n\nN: Name="Virt"\nH: Handlers=event6 js1\n')
    os.makedirs(os.path.join(d, "sys/devices/virtual/input/input6"))
    os.makedirs(os.path.join(d, "real/input5"))
    os.makedirs(os.path.join(d, "event5"))
    os.symlink(os.path.join(d, "real/input5"), os.path.join(d, "event5", "device"))
    os.makedirs(os.path.join(d, "event6"))
    os.symlink(os.path.join(d, "sys/devices/virtual/input/input6"), os.path.join(d, "event6", "device"))
    check("sysfs fallback", hk.find_gamepads(p, d) == [("Pad", "/dev/input/event5")])
check("missing proc", hk.find_gamepads("/nonexistent") == [])

# ---- combo logic ----
steps = []
cfg = {"en": True, "mods": ["L2", "R2"], "inc": "LEFT", "dec": "RIGHT"}
L = hk.HotkeyListener(lambda: (cfg["en"], cfg["mods"], cfg["inc"], cfg["dec"]), steps.append, find=lambda: [])
st = hk.PadState({hk.ABS_Z: 255, hk.ABS_RZ: 255})
A = hk.EV_ABS
K = hk.EV_KEY

L.handle(st, A, hk.ABS_HAT0X, -1, now=0)
L.handle(st, A, hk.ABS_HAT0X, 0, now=0)
check("no mods -> nothing", steps == [])
L.handle(st, A, hk.ABS_Z, 255, now=0)
L.handle(st, A, hk.ABS_HAT0X, -1, now=0)
L.handle(st, A, hk.ABS_HAT0X, 0, now=0)
check("only L2 -> nothing", steps == [])
L.handle(st, A, hk.ABS_RZ, 200, now=0)
L.handle(st, A, hk.ABS_HAT0X, -1, now=0)
check("L2+R2+left -> +1", steps == [1])
L.handle(st, A, hk.ABS_HAT0X, -1, now=0.1)   # still held, no new press
check("no double", steps == [1])
L.handle(st, A, hk.ABS_HAT0X, 1, now=0.2)    # rocked to right
check("right -> -1", steps == [1, -1])
# repeat while held
L.tick_repeat(now=0.3)
check("no repeat before delay", steps == [1, -1])
L.tick_repeat(now=0.2 + hk.REPEAT_DELAY + 0.01)
check("repeat after delay", steps == [1, -1, -1])
L.tick_repeat(now=0.2 + hk.REPEAT_DELAY + 0.01 + hk.REPEAT_T + 0.01)
check("repeat continues", steps == [1, -1, -1, -1])
L.handle(st, A, hk.ABS_HAT0X, 0, now=2)
L.tick_repeat(now=5)
check("release stops repeat", steps == [1, -1, -1, -1])
# trigger hysteresis: 50% keeps it pressed, 30% releases
L.handle(st, A, hk.ABS_Z, 128, now=3)
check("hysteresis hold", "L2" in st.held)
L.handle(st, A, hk.ABS_Z, 80, now=3)
check("released", "L2" not in st.held)
# releasing a modifier while holding the direction stops the repeat
L.handle(st, A, hk.ABS_Z, 255, now=4)
L.handle(st, A, hk.ABS_HAT0X, -1, now=4)
n = len(steps)
L.handle(st, A, hk.ABS_RZ, 0, now=4.1)
L.tick_repeat(now=10)
check("mod release stops repeat", len(steps) == n)
L.handle(st, A, hk.ABS_HAT0X, 0, now=10)
L.handle(st, A, hk.ABS_Z, 0, now=10)

# other combos
steps.clear()
cfg.update(mods=["L1", "R1"], inc="UP", dec="DOWN")
L.handle(st, K, hk.BTN_TL, 1)
L.handle(st, K, hk.BTN_TR, 1)
L.handle(st, A, hk.ABS_HAT0Y, -1)
L.handle(st, A, hk.ABS_HAT0Y, 0)
L.handle(st, A, hk.ABS_HAT0Y, 1)
L.handle(st, A, hk.ABS_HAT0Y, 0)
check("L1+R1 up/down", steps == [1, -1])
L.handle(st, K, hk.BTN_TL, 0)
L.handle(st, K, hk.BTN_TR, 0)
steps.clear()
cfg.update(mods=["VIEW"], inc="RIGHT", dec="LEFT")
L.handle(st, K, hk.BTN_SELECT, 1)
L.handle(st, K, hk.BTN_DPAD_RIGHT, 1)    # pads that report the D-pad as buttons
L.handle(st, K, hk.BTN_DPAD_RIGHT, 0)
check("view + dpad button", steps == [1])
cfg["en"] = False
L.handle(st, K, hk.BTN_DPAD_LEFT, 1)
check("disabled", steps == [1])
L.handle(st, K, hk.BTN_DPAD_LEFT, 0)
L.handle(st, K, hk.BTN_SELECT, 0)
check("buttons known", set(hk.BUTTONS) == set(hk.KEY_NAMES.values()))
# face buttons as + / -
steps.clear()
cfg.update(en=True, mods=["L1"], inc="Y", dec="A")
L.handle(st, K, hk.BTN_TL, 1)
L.handle(st, K, hk.BTN_Y, 1); L.handle(st, K, hk.BTN_Y, 0)
L.handle(st, K, hk.BTN_SOUTH, 1); L.handle(st, K, hk.BTN_SOUTH, 0)
L.handle(st, K, hk.BTN_TL, 0)
check("face buttons", steps == [1, -1])
# invalid combo never fires
steps.clear()
cfg.update(mods=["L1"], inc="L1", dec="A")
L.handle(st, K, hk.BTN_TL, 1); L.handle(st, K, hk.BTN_SOUTH, 1); L.handle(st, K, hk.BTN_SOUTH, 0); L.handle(st, K, hk.BTN_TL, 0)
check("invalid combo ignored", steps == [])

# validate
check("valid default", hk.validate(hk.DEFAULT_MODS, hk.DEFAULT_INC, hk.DEFAULT_DEC) is None)
check("default dir", hk.DEFAULT_INC == "RIGHT" and hk.DEFAULT_DEC == "LEFT")
check("no mods", hk.validate([], "RIGHT", "LEFT") is not None)
check("same inc dec", hk.validate(["L2"], "A", "A") is not None)
check("inc in mods", hk.validate(["L2", "A"], "A", "B") is not None)
check("too many", hk.validate(["L1", "R1", "L2", "R2"], "A", "B") is not None)
check("unknown", hk.validate(["L9"], "A", "B") is not None)
check("sort", hk.sort_buttons(["R2", "L2", "R2", "zz"]) == ["L2", "R2"])

# ---- capture ----
C = hk.HotkeyListener(lambda: (True, ["L2", "R2"], "RIGHT", "LEFT"), steps.append, find=lambda: [])
cs = hk.PadState({hk.ABS_Z: 255, hk.ABS_RZ: 255})
C.devices["/dev/input/event20"] = (None, "pad", cs)
check("poll idle", C.capture_poll() == {"active": False})
C.capture_start("mods", now=0)
r = C.capture_poll(now=0.1)
check("nothing held", r["held"] == [] and r["progress"] == 0 and r["result"] is None)
steps.clear()
C.handle(cs, A, hk.ABS_Z, 255, now=0.2)
C.handle(cs, A, hk.ABS_RZ, 255, now=0.2)
C.handle(cs, A, hk.ABS_HAT0X, 1, now=0.2)   # would be a combo, but capturing
check("no step during capture", steps == [])
C.handle(cs, A, hk.ABS_HAT0X, 0, now=0.25)
r = C.capture_poll(now=0.3)
check("preview", r["held"] == ["L2", "R2"] and r["progress"] == 0)
r = C.capture_poll(now=1.3)
check("half", 0.45 <= r["progress"] <= 0.55 and r["result"] is None)
C.handle(cs, A, hk.ABS_RZ, 0, now=1.4)       # changed -> restart
r = C.capture_poll(now=1.5)
check("restart on change", r["held"] == ["L2"] and r["progress"] == 0)
C.handle(cs, A, hk.ABS_RZ, 255, now=1.6)
C.capture_poll(now=1.7)
r = C.capture_poll(now=3.8)
check("accepted", r["result"] == ["L2", "R2"] and r["progress"] == 1.0)
C.handle(cs, A, hk.ABS_Z, 0, now=4); C.handle(cs, A, hk.ABS_RZ, 0, now=4)
r = C.capture_poll(now=5)
check("result kept after release", r["result"] == ["L2", "R2"])
C.capture_stop()
check("stopped", C.capture_poll() == {"active": False})
# single-button kinds
C.capture_start("inc", now=10)
C.handle(cs, K, hk.BTN_TL, 1, now=10)
C.handle(cs, K, hk.BTN_TR, 1, now=10)
C.capture_poll(now=10.1)
r = C.capture_poll(now=13)
check("two buttons rejected", r["hint"] and r["progress"] == 0 and r["result"] is None)
C.handle(cs, K, hk.BTN_TL, 0, now=13)
C.capture_poll(now=13.1)
r = C.capture_poll(now=15.2)
check("single accepted", r["result"] == ["R1"])
C.handle(cs, K, hk.BTN_TR, 0, now=16)
C.capture_start("dec", now=20)
r = C.capture_poll(now=20 + hk.CAPTURE_TIMEOUT + 1)
check("timeout", r["timeout"] and r["result"] is None)
C.capture_stop()
steps.clear()
C.handle(cs, A, hk.ABS_Z, 255); C.handle(cs, A, hk.ABS_RZ, 255); C.handle(cs, A, hk.ABS_HAT0X, 1)
check("works again after capture", steps == [-1] or steps == [1])
C.handle(cs, A, hk.ABS_HAT0X, 0); C.handle(cs, A, hk.ABS_Z, 0); C.handle(cs, A, hk.ABS_RZ, 0)

# ---- full loop with a FIFO standing in for /dev/input/eventN ----
with tempfile.TemporaryDirectory() as d:
    fifo = os.path.join(d, "event20")
    os.mkfifo(fifo)
    got = []
    cfg2 = {"en": True}
    L2 = hk.HotkeyListener(lambda: (cfg2["en"], ["L2", "R2"], "LEFT", "RIGHT"), got.append,
                           find=lambda: [("pad", fifo)])

    def ev(t, c, v):
        return struct.pack("llHHi", 0, 0, t, c, v)

    async def main():
        keep = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)   # lets the writer open first
        w = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
        task = asyncio.get_event_loop().create_task(L2.run())
        await asyncio.sleep(0.1)
        check("device opened", L2.device_names == ["pad (event20)"])
        os.write(w, ev(A, hk.ABS_Z, 255) + ev(A, hk.ABS_RZ, 255) + ev(A, hk.ABS_HAT0X, -1))
        await asyncio.sleep(0.1)
        check("loop step", got == [1])
        await asyncio.sleep(hk.REPEAT_DELAY + 0.15)
        check("loop repeat", len(got) >= 2 and all(g == 1 for g in got))
        os.write(w, ev(A, hk.ABS_HAT0X, 0))
        await asyncio.sleep(0.1)
        n = len(got)
        await asyncio.sleep(0.5)
        check("loop repeat stops", len(got) == n)
        os.close(w)   # writer gone -> EOF -> treated as unplugged
        await asyncio.sleep(0.1)
        check("eof closes device", L2.devices == {})
        # the pad comes back (suspend/resume): the kernel hands out the same fd number again,
        # which must still be watched (it used to stay in the old 'watched' set -> dead hotkey)
        old_fd = None
        w2 = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
        await asyncio.sleep(hk.RESCAN_FAST_T + 0.3)
        check("reopened after loss", L2.device_names == ["pad (event20)"])
        old_fd = next(iter(L2.devices.values()))[0]
        check("fd watched again", old_fd in L2._watched)
        got.clear()
        os.write(w2, ev(A, hk.ABS_Z, 255) + ev(A, hk.ABS_RZ, 255) + ev(A, hk.ABS_HAT0X, -1) + ev(A, hk.ABS_HAT0X, 0))
        await asyncio.sleep(0.1)
        check("combo works after reopen", got == [1])
        os.close(w2)
        await asyncio.sleep(0.1)
        os.close(keep)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        check("closed", L2.devices == {})

    asyncio.run(main())

# ---- controller tdp_step ----
with tempfile.TemporaryDirectory() as d:
    async def main2():
        fc = ctl.FanController(os.path.join(d, "s.json"), manage_tdp=False, home=d)
        check("hotkey default on", fc.settings["hotkey"] and fc.settings["hotkey_mods"] == ["L2", "R2"]
              and fc.settings["hotkey_inc"] == "RIGHT" and fc.settings["hotkey_dec"] == "LEFT")
        w0 = fc.cfg["tdp"]["watts"]
        check("tdp off initially", fc.cfg["tdp"]["enabled"] is False)
        r = fc.tdp_step(1)
        check("step enables + adds", fc.cfg["tdp"]["enabled"] and r["watts"] == w0 + 1)
        for _ in range(100):
            r = fc.tdp_step(1)
        check("clamped max", r["watts"] == fc.settings["tdp_max"] and r["at_limit"])
        for _ in range(100):
            r = fc.tdp_step(-1)
        check("clamped min", r["watts"] == ctl.TDP_MIN)
        fc.set_ac_profile(True) if hasattr(fc, "set_ac_profile") else None
        fc.ac = True
        r = fc.tdp_step(1)
        check("goes to active profile", r["scope"] == "ac")
        fc.set_hotkey(["R2", "L1"], "Y", "A")
        check("set_hotkey sorted", fc.settings["hotkey_mods"] == ["L1", "R2"])
        try:
            fc.set_hotkey(["L1"], "L1", "A")
            check("bad combo rejected", False)
        except ValueError as e:
            check("bad combo rejected", "달라야" in str(e))
        check("bad combo not saved", fc.settings["hotkey_inc"] == "Y")
        check("in options", fc.get_settings()["options"]["hotkey_mods"] == ["L1", "R2"])
        fc2 = ctl.FanController(os.path.join(d, "s.json"), manage_tdp=False, home=d)
        check("combo persisted", fc2.settings["hotkey_mods"] == ["L1", "R2"] and fc2.settings["hotkey_dec"] == "A")
        fc2.reset_hotkey()
        check("reset", fc2.settings["hotkey_mods"] == ["L2", "R2"] and fc2.settings["hotkey_inc"] == "RIGHT")
        # 0.8.1 settings (old keys) -> new defaults
        import json
        with open(os.path.join(d, "old.json"), "w") as f:
            json.dump({"hotkey": True, "hotkey_mod": "l2r2", "hotkey_dir": "left_right",
                       "hotkey_mods": ["L2"], "hotkey_inc": "L2", "hotkey_dec": "LEFT"}, f)
        fc3 = ctl.FanController(os.path.join(d, "old.json"), manage_tdp=False, home=d)
        check("invalid saved combo -> default", fc3.settings["hotkey_inc"] == "RIGHT")
    asyncio.run(main2())

print(f"hotkey: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
