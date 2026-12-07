"""Controller button combo -> TDP +/- (reads evdev directly, no extra libraries).

The physical gamepad (xpad "Microsoft X-Box 360 pad" on the GPD Win Mini) is read without
grabbing it, so Steam and the game still see the buttons. Virtual pads (Steam Input's
"... pad 0", uinput devices) are skipped so every press is counted once.

xpad reports L2/R2 as analog axes (ABS_Z / ABS_RZ) and the D-pad as a hat (ABS_HAT0X/Y),
so both are handled as axes; regular buttons come in as EV_KEY.
"""
import asyncio
import fcntl
import logging
import os
import struct
import time

logger = logging.getLogger("gpd_tdp_fan")

EV_KEY, EV_ABS = 0x01, 0x03
ABS_Z, ABS_RZ, ABS_HAT0X, ABS_HAT0Y = 0x02, 0x05, 0x10, 0x11
BTN_TL, BTN_TR, BTN_TL2, BTN_TR2 = 0x136, 0x137, 0x138, 0x139
BTN_SELECT, BTN_START, BTN_THUMBL, BTN_THUMBR = 0x13A, 0x13B, 0x13D, 0x13E
BTN_DPAD_UP, BTN_DPAD_DOWN, BTN_DPAD_LEFT, BTN_DPAD_RIGHT = 0x220, 0x221, 0x222, 0x223

EVENT = struct.Struct("llHHi")      # struct input_event on 64-bit
ABSINFO = struct.Struct("6i")       # value, min, max, fuzz, flat, resolution


def _eviocgabs(axis: int) -> int:
    # _IOR('E', 0x40 + axis, struct input_absinfo)
    return (2 << 30) | (ABSINFO.size << 16) | (ord("E") << 8) | (0x40 + axis)


BTN_SOUTH, BTN_EAST, BTN_X, BTN_Y = 0x130, 0x131, 0x133, 0x134

# evdev code -> button name (Xbox labels)
KEY_NAMES = {
    BTN_SOUTH: "A", BTN_EAST: "B", BTN_X: "X", BTN_Y: "Y",
    BTN_TL: "L1", BTN_TR: "R1", BTN_TL2: "L2", BTN_TR2: "R2",
    BTN_SELECT: "VIEW", BTN_START: "MENU", BTN_THUMBL: "L3", BTN_THUMBR: "R3",
    BTN_DPAD_UP: "UP", BTN_DPAD_DOWN: "DOWN", BTN_DPAD_LEFT: "LEFT", BTN_DPAD_RIGHT: "RIGHT",
}
BUTTONS = ("L1", "R1", "L2", "R2", "L3", "R3", "VIEW", "MENU", "A", "B", "X", "Y",
           "UP", "DOWN", "LEFT", "RIGHT")
ORDER = {b: i for i, b in enumerate(BUTTONS)}

DEFAULT_MODS = ["L2", "R2"]
DEFAULT_INC = "RIGHT"
DEFAULT_DEC = "LEFT"
MAX_MODS = 3

CAPTURE_HOLD = 2.0     # hold the same buttons this long to accept
CAPTURE_TIMEOUT = 20.0


def sort_buttons(names) -> list:
    return sorted({n for n in names if n in ORDER}, key=ORDER.get)


def validate(mods, inc, dec):
    """Return an error string, or None if the combo is usable."""
    mods = list(mods or [])
    if not mods:
        return "누르고 있을 버튼이 하나 이상 필요합니다"
    if len(mods) > MAX_MODS:
        return f"누르고 있을 버튼은 {MAX_MODS}개까지입니다"
    if any(m not in ORDER for m in mods) or inc not in ORDER or dec not in ORDER:
        return "알 수 없는 버튼입니다"
    if inc == dec:
        return "+ 버튼과 − 버튼이 같습니다"
    if inc in mods or dec in mods:
        return "+/− 버튼은 누르고 있을 버튼과 달라야 합니다"
    return None


RESCAN_T = 10.0
RESCAN_FAST_T = 2.0   # while no pad is open (boot, resume): look again sooner
REPEAT_DELAY = 0.45   # hold the direction: repeat after this ...
REPEAT_T = 0.2        # ... every this many seconds


def find_gamepads(proc_path: str = "/proc/bus/input/devices", sys_root: str = "/sys/class/input") -> list:
    """Return [(name, '/dev/input/eventN')] for physical gamepads."""
    try:
        with open(proc_path) as f:
            text = f.read()
    except OSError:
        return []
    out = []
    for block in text.strip().split("\n\n"):
        name, handlers, sysfs = "", [], ""
        for line in block.splitlines():
            if line.startswith("N: Name="):
                name = line[8:].strip().strip('"').strip()
            elif line.startswith("H: Handlers="):
                handlers = line[12:].split()
            elif line.startswith("S: Sysfs="):
                sysfs = line[9:].strip()
        ev = next((h for h in handlers if h.startswith("event")), None)
        if not ev or not any(h.startswith("js") for h in handlers):
            continue
        if "/virtual/" in sysfs:
            continue
        if not sysfs:
            try:
                if "/virtual/" in os.path.realpath(os.path.join(sys_root, ev, "device")):
                    continue
            except OSError:
                pass
        out.append((name, "/dev/input/" + ev))
    return out


class PadState:
    """Tracks the buttons of one gamepad and reports combo presses."""

    def __init__(self, trig_max: dict):
        self.held = set()
        self.trig_max = trig_max  # axis -> max value

    def feed(self, etype: int, code: int, value: int) -> list:
        """Update state; return names that were just pressed."""
        pressed = []

        def set_btn(nm, on):
            if on and nm not in self.held:
                self.held.add(nm)
                pressed.append(nm)
            elif not on:
                self.held.discard(nm)

        if etype == EV_KEY and code in KEY_NAMES:
            set_btn(KEY_NAMES[code], value != 0)
        elif etype == EV_ABS:
            if code in (ABS_Z, ABS_RZ):
                mx = self.trig_max.get(code) or 255
                # press above 60 %, release below 40 % (hysteresis)
                nm = "L2" if code == ABS_Z else "R2"
                if value >= mx * 0.6:
                    set_btn(nm, True)
                elif value <= mx * 0.4:
                    set_btn(nm, False)
            elif code == ABS_HAT0X:
                set_btn("LEFT", value < 0)
                set_btn("RIGHT", value > 0)
            elif code == ABS_HAT0Y:
                set_btn("UP", value < 0)
                set_btn("DOWN", value > 0)
        return pressed


class HotkeyListener:
    """Async listener. `get_cfg()` -> (enabled, mods list, inc name, dec name); `on_step(delta)`."""

    def __init__(self, get_cfg, on_step, find=find_gamepads):
        self.get_cfg = get_cfg
        self.on_step = on_step
        self.find = find
        self.devices = {}      # path -> (fd, name, PadState)
        self.error = None
        self._repeat = None    # (direction name, delta, next time, state)
        self._wake = None
        self._loop = None
        self._watched = set()  # fds registered with loop.add_reader
        self._lost = False     # a pad disappeared: rescan soon
        self.capture = None    # {"kind", "start", "since", "held", "result"}

    @property
    def device_names(self) -> list:
        return [f"{n} ({os.path.basename(p)})" for p, (_, n, _) in self.devices.items()]

    def _open(self, name, path):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError as e:
            self.error = f"{path}: {e.strerror}"
            return
        trig = {}
        for ax in (ABS_Z, ABS_RZ):
            try:
                buf = fcntl.ioctl(fd, _eviocgabs(ax), bytes(ABSINFO.size))
                trig[ax] = ABSINFO.unpack(buf)[2]
            except OSError:
                pass
        self.devices[path] = (fd, name, PadState(trig))
        logger.info("Hotkey: listening on %s (%s)", name, path)
        self.error = None

    def _close(self, path):
        fd, name, _ = self.devices.pop(path, (None, None, None))
        if fd is not None:
            # Unregister before closing: the kernel reuses fd numbers, and a re-opened pad
            # (e.g. after suspend/resume) that got the same number must be watched again.
            if fd in self._watched:
                self._watched.discard(fd)
                try:
                    self._loop.remove_reader(fd)
                except Exception:
                    pass
            try:
                os.close(fd)
            except OSError:
                pass

    def close(self):
        for p in list(self.devices):
            self._close(p)

    def rescan(self):
        found = dict((p, n) for n, p in self.find())
        for p in list(self.devices):
            if p not in found:
                self._close(p)
        for p, n in found.items():
            if p not in self.devices:
                self._open(n, p)

    def _combo(self):
        enabled, mods, inc, dec = self.get_cfg()
        if not enabled or self.capture or validate(mods, inc, dec):
            return None
        return tuple(mods), (inc, dec)

    # ---- key capture (settings popup) ----
    def held_now(self) -> list:
        held = set()
        for _, _, st in self.devices.values():
            held |= st.held
        return sort_buttons(held)

    def capture_start(self, kind: str, now=None):
        now = time.monotonic() if now is None else now
        self.capture = {"kind": kind, "start": now, "since": now, "held": [], "result": None}
        self._repeat = None
        if self._wake:
            self._wake.set()

    def capture_stop(self):
        self.capture = None

    def capture_poll(self, now=None) -> dict:
        """Progress of the running capture; the result is kept once accepted."""
        now = time.monotonic() if now is None else now
        c = self.capture
        if not c:
            return {"active": False}
        if c["result"] is None:
            held = self.held_now()
            if held != c["held"]:
                c["held"], c["since"] = held, now
            single = c["kind"] != "mods"
            ok = bool(held) and (len(held) == 1 if single else len(held) <= MAX_MODS)
            hint = None
            if held and not ok:
                hint = "버튼 하나만 누르세요" if single else f"{MAX_MODS}개까지 누를 수 있습니다"
            progress = min(1.0, (now - c["since"]) / CAPTURE_HOLD) if ok else 0.0
            if ok and progress >= 1.0:
                c["result"] = held
            timed_out = c["result"] is None and now - c["start"] > CAPTURE_TIMEOUT
            return {"active": True, "kind": c["kind"], "held": held, "progress": round(progress, 2),
                    "hint": hint, "result": c["result"], "timeout": timed_out,
                    "devices": len(self.devices)}
        return {"active": True, "kind": c["kind"], "held": self.held_now(), "progress": 1.0,
                "hint": None, "result": c["result"], "timeout": False, "devices": len(self.devices)}

    def handle(self, state: PadState, etype, code, value, now=None):
        """Feed one event; fire on_step on a combo press."""
        now = time.monotonic() if now is None else now
        pressed = state.feed(etype, code, value)
        combo = self._combo()
        if not combo:
            self._repeat = None
            return
        mods, (inc, dec) = combo
        mods_held = all(m in state.held for m in mods)
        for nm in pressed:
            if nm in (inc, dec) and mods_held:
                delta = 1 if nm == inc else -1
                self.on_step(delta)
                self._repeat = (nm, delta, now + REPEAT_DELAY, state)
                if self._wake:
                    self._wake.set()
        if self._repeat and (self._repeat[3] is state) and (
                self._repeat[0] not in state.held or not mods_held):
            self._repeat = None

    def tick_repeat(self, now=None):
        now = time.monotonic() if now is None else now
        if self._repeat and now >= self._repeat[2]:
            nm, delta, _, st = self._repeat
            self.on_step(delta)
            self._repeat = (nm, delta, now + REPEAT_T, st)

    def _read(self, path):
        fd, _, state = self.devices.get(path, (None, None, None))
        if fd is None:
            return
        try:
            data = os.read(fd, EVENT.size * 64)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            # device gone (unplugged, suspend/resume) - rescan soon
            logger.info("Hotkey: %s disappeared, looking for it again", path)
            self._close(path)
            self._lost = True
            if self._wake:
                self._wake.set()
            return
        for off in range(0, len(data) - EVENT.size + 1, EVENT.size):
            _, _, etype, code, value = EVENT.unpack_from(data, off)
            self.handle(state, etype, code, value)

    async def run(self):
        loop = self._loop = asyncio.get_event_loop()
        self._wake = asyncio.Event()
        try:
            while True:
                enabled = self.get_cfg()[0] or self.capture is not None
                self._lost = False
                if enabled:
                    self.rescan()
                    for p, (fd, _, _) in self.devices.items():
                        if fd not in self._watched:
                            loop.add_reader(fd, self._read, p)
                            self._watched.add(fd)
                else:
                    self.close()
                # short sleeps only while a direction is held (auto-repeat)
                end = time.monotonic() + (RESCAN_T if self.devices or not enabled else RESCAN_FAST_T)
                while time.monotonic() < end:
                    if self._lost:
                        # the pad usually comes back under a new node within a second
                        end = min(end, time.monotonic() + RESCAN_FAST_T)
                        self._lost = False
                    if self._repeat:
                        self.tick_repeat()
                        await asyncio.sleep(0.05)
                    else:
                        self._wake.clear()
                        try:
                            await asyncio.wait_for(self._wake.wait(), timeout=max(0.05, min(1.0, end - time.monotonic())))
                        except asyncio.TimeoutError:
                            pass
                    if (self.get_cfg()[0] or self.capture is not None) != enabled:
                        break
        finally:
            self.close()
