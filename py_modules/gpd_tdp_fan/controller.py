# Fan control loop.
# "step" response is ported from Handheld Daemon (hhd-dev/hhd)
#   src/adjustor/core/fan/core.py  (calculate_fan_speed / update_fan_speed / fan_worker)
#   src/adjustor/drivers/unified/__init__.py  (DEFAULT_EDGE, modes)
# License: LGPL-2.1-or-later

import asyncio
import collections
import copy
import json
import logging
import os
import math
import time
from typing import Optional

from . import hotkey as hotkey_mod, hw, overlay as overlay_mod, perf, smu as smu_mod, tdp
from .alg import (
    SETPOINT_UPDATE_T,
    UPDATE_T,
    calculate_jerk,
    get_initial_setpoint,
    has_reached_setpoint,
    move_to_setpoint,
    sanitize_fan_values,
    update_setpoint,
)

logger = logging.getLogger("gpd_tdp_fan")

MODES = ["disabled", "manual_edge", "manual_junction", "fixed", "rpm"]
CURVE_MODES = ("manual_edge", "manual_junction")
RESPONSES = ["step", "linear", "instant"]

# HHD default (unified driver). HHD uses DEFAULT_EDGE for both edge and junction.
DEFAULT_CURVE = {40: 45, 45: 45, 50: 45, 55: 45, 60: 55, 65: 60, 70: 70, 80: 85, 90: 100}
TEMPS = sorted(DEFAULT_CURVE)

PRESETS = {
    "quiet": {40: 20, 45: 25, 50: 30, 55: 35, 60: 40, 65: 50, 70: 60, 80: 80, 90: 100},
    "balanced": dict(DEFAULT_CURVE),
    "performance": {40: 40, 45: 45, 50: 50, 55: 55, 60: 65, 65: 75, 70: 85, 80: 100, 90: 100},
}

DEFAULT_CONFIG = {
    "mode": "disabled",
    "curves": {"manual_edge": dict(DEFAULT_CURVE), "manual_junction": dict(DEFAULT_CURVE)},
    "fixed": 50,
    "rpm": 3000,
    "response": "step",
    # TDP (applied by the Decky plugin only, never by the boot services)
    "tdp": {"enabled": False, "watts": 15, "cpu_boost": True},
    # CPU/GPU performance controls ("keep" = never touched / restore original)
    "perf": {"cpu": "keep", "smt": "keep", "gpu": "keep", "gpu_min": 0, "gpu_max": 0, "gpu_fixed": 0},
}

DEFAULT_SETTINGS = {
    "default": DEFAULT_CONFIG,
    "ac": None,          # config used while charging (None = same as default)
    "games": {},         # appid -> {"name": str, "config": config}
    # safety
    "failsafe": True,
    "failsafe_temp": 95,
    "stall_check": True,
    "watchdog": True,
    # boot
    "early_boot": False,
    "boot_pwm": 0,
    "keep_on_shutdown": False,
    "shutdown_pwm": 40,
    # TDP slider range
    "tdp_max": 30,
    "tdp_interval": 15,   # s between TDP re-applies
    # Steam performance overlay rows (mangoapp presets.conf)
    "overlay": False,
    "overlay_lv1": True,
    "overlay_lv2": True,
    "overlay_lv3": False,
    "overlay_large": True,
    "overlay_icons": True,   # short form with icons
    # overlay items
    "ov_tdp": True,
    "ov_soc": False,
    "ov_fan": True,
    "ov_temp": False,
    "ov_time": False,
    "ov_bat": False,
    "ov_rem": False,
    "ov_pwr": False,
    "ov_net": False,
    "ov_order": list(overlay_mod.ITEM_KEYS),   # display order of the overlay items
    # controller combo -> TDP +/-
    "hotkey": True,
    "hotkey_mods": list(hotkey_mod.DEFAULT_MODS),
    "hotkey_inc": hotkey_mod.DEFAULT_INC,
    "hotkey_dec": hotkey_mod.DEFAULT_DEC,
    "hotkey_toast": True,
    "hotkey_toast_ds": 10,   # toast duration, 0.1 s units
    "update_check": True,     # check GitHub releases for a new version
    "debug_log": True,        # detailed (INFO) log lines; off = warnings/errors only
}

OPTION_RANGES = {
    "failsafe_temp": (80, 100),
    "boot_pwm": (0, 100),
    "shutdown_pwm": (30, 100),
    "tdp_max": (15, 40),
    "tdp_interval": (3, 15),
    "hotkey_toast_ds": (3, 30),
}
BOOL_OPTIONS = ("failsafe", "stall_check", "watchdog", "early_boot", "keep_on_shutdown",
                "overlay", "overlay_lv1", "overlay_lv2", "overlay_lv3", "overlay_large", "overlay_icons",
                "hotkey", "hotkey_toast", "update_check", "debug_log")
OVERLAY_ITEM_OPTIONS = tuple("ov_" + k for k in overlay_mod.ITEM_KEYS)
BOOL_OPTIONS = BOOL_OPTIONS + OVERLAY_ITEM_OPTIONS
OVERLAY_OPTIONS = ("overlay", "overlay_lv1", "overlay_lv2", "overlay_lv3", "overlay_large") + OVERLAY_ITEM_OPTIONS
CHOICE_OPTIONS: dict = {}
HOTKEY_KEYS = ("hotkey_mods", "hotkey_inc", "hotkey_dec", "ov_order")


def apply_log_level(settings) -> None:
    """Detailed (INFO) log lines unless the user turned "debug_log" off; then warnings and errors."""
    logger.setLevel(logging.INFO if settings.get("debug_log", True) else logging.WARNING)


REASSERT_T = 2.0        # re-check pwm_enable (e.g. after suspend/resume, or HHD)
ERROR_BACKOFF_T = 5.0
FAILSAFE_HYST = 5.0     # °C below threshold before leaving failsafe
STALL_MIN_PCT = 30      # only check for a stalled fan above this speed
STALL_T = 6.0           # seconds of 0 RPM before declaring a stall
HISTORY_T = 2.0         # seconds between history samples
HISTORY_LEN = 150       # 5 minutes
AC_POLL_T = 2.0
AC_BURST = (0.0, 1.0, 3.0, 8.0, 15.0)  # s after a charger plug/unplug: re-apply TDP (firmware often overrides)
HHD_POLL_T = 60.0
HEARTBEAT_T = 2.0      # watchdog timeout is 10 s
IDLE_T = 2.0           # loop period in "disabled" mode
TDP_MIN = 4             # W
TDP_ABS_MAX = 40        # W, hard ceiling
TDP_REAPPLY_T = 15.0    # s, same as SimpleDeckyTDP's default poll rate
RESUME_JUMP_T = 5.0     # s, wall-vs-monotonic jump that means we resumed from suspend
SOC_AVG_N = 10          # samples for the SoC power average

# Linear response rate limits (% per second)
LIN_UP = 10.0
LIN_DOWN = 4.0
LIN_EMA = 0.25          # temperature smoothing per 0.2 s step
INSTANT_HYST = 2.0      # °C drop needed before lowering the fan in instant mode

# RPM mode: feed-forward measured on GPD Win Mini 2025 (PWM 60 -> 2348, 255 -> 6073 RPM)
RPM_FF_BASE_PCT = 23.5
RPM_FF_BASE_RPM = 2348
RPM_PER_PCT = 48.7
RPM_GAIN = 0.5          # fraction of the feed-forward correction applied per second
RPM_MAX_STEP = 4.0      # %/s


# ---------------- helpers ----------------

def calculate_fan_speed(temp: float, data: Optional[dict], fan_curve: dict, junction: bool):
    if data is None:
        t_target = get_initial_setpoint(temp, fan_curve)
        v_curr = fan_curve[t_target]
        return v_curr, False, {"a": 0, "v": v_curr, "t_target": t_target}

    v_curr = data["v"]
    a_curr = data["a"]
    t_target = update_setpoint(temp, data["t_target"], fan_curve)

    if has_reached_setpoint(v_curr, a_curr, fan_curve[t_target]):
        v_curr = fan_curve[t_target]
        return v_curr, True, {"a": 0, "v": v_curr, "t_target": t_target}

    v_target = fan_curve[t_target]
    jerk_accel, jerk_decel = calculate_jerk(t_target, v_target > v_curr, junction)
    v_new, a_new = move_to_setpoint(v_curr, a_curr, jerk_accel, jerk_decel, v_target)
    v_new, a_new = sanitize_fan_values(v_new, a_new)
    return v_new, False, {"a": a_new, "v": v_new, "t_target": t_target}


def interp_curve(curve: dict, temp: float) -> float:
    """Linear interpolation of a {temp: pct} curve; clamps outside the range."""
    pts = sorted(curve.items())
    if temp <= pts[0][0]:
        return float(pts[0][1])
    for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
        if temp <= t1:
            return v0 + (v1 - v0) * (temp - t0) / (t1 - t0)
    return float(pts[-1][1])


def _clamp_int(v, lo, hi, default):
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


def sanitize_config(raw) -> dict:
    c = copy.deepcopy(DEFAULT_CONFIG)
    if not isinstance(raw, dict):
        return c
    if raw.get("mode") in MODES:
        c["mode"] = raw["mode"]
    if raw.get("response") in RESPONSES:
        c["response"] = raw["response"]
    c["fixed"] = _clamp_int(raw.get("fixed"), 0, 100, c["fixed"])
    c["rpm"] = _clamp_int(raw.get("rpm"), 0, 8000, c["rpm"])
    curves = raw.get("curves") or {}
    for name in CURVE_MODES:
        src = curves.get(name) or {}
        for t in TEMPS:
            v = src.get(str(t), src.get(t))
            if v is not None:
                c["curves"][name][t] = _clamp_int(v, 0, 100, c["curves"][name][t])
    t = raw.get("tdp")
    if isinstance(t, dict):
        c["tdp"]["enabled"] = bool(t.get("enabled", False))
        c["tdp"]["watts"] = _clamp_int(t.get("watts"), TDP_MIN, TDP_ABS_MAX, c["tdp"]["watts"])
        c["tdp"]["cpu_boost"] = bool(t.get("cpu_boost", True))
    pf = raw.get("perf")
    if isinstance(pf, dict):
        if pf.get("cpu") in ("keep",) + tuple(perf.CPU_PROFILES):
            c["perf"]["cpu"] = pf["cpu"]
        if pf.get("smt") in ("keep", "on", "off"):
            c["perf"]["smt"] = pf["smt"]
        if pf.get("gpu") in perf.GPU_MODES:
            c["perf"]["gpu"] = pf["gpu"]
        for k in ("gpu_min", "gpu_max", "gpu_fixed"):
            c["perf"][k] = _clamp_int(pf.get(k), 0, 4000, c["perf"][k])
    return c


def _sanitize_settings(raw) -> dict:
    s = copy.deepcopy(DEFAULT_SETTINGS)
    if not isinstance(raw, dict):
        return s
    # v0.1-0.4 stored a single flat config
    if "default" not in raw and any(k in raw for k in ("mode", "curves", "fixed")):
        s["default"] = sanitize_config(raw)
    else:
        s["default"] = sanitize_config(raw.get("default"))
    s["ac"] = sanitize_config(raw["ac"]) if isinstance(raw.get("ac"), dict) else None
    games = raw.get("games") or {}
    if isinstance(games, dict):
        for appid, g in games.items():
            if isinstance(g, dict) and isinstance(g.get("config"), dict):
                s["games"][str(appid)] = {
                    "name": str(g.get("name") or appid),
                    "config": sanitize_config(g["config"]),
                }
    for k in BOOL_OPTIONS:
        if k in raw:
            s[k] = bool(raw[k])
    for k, (lo, hi) in OPTION_RANGES.items():
        s[k] = _clamp_int(raw.get(k, s[k]), lo, hi, s[k])
    for k, choices in CHOICE_OPTIONS.items():
        if raw.get(k) in choices:
            s[k] = raw[k]
    s["ov_order"] = overlay_mod.normalize_order(raw.get("ov_order"))
    mods, inc, dec = raw.get("hotkey_mods"), raw.get("hotkey_inc"), raw.get("hotkey_dec")
    if isinstance(mods, list) and not hotkey_mod.validate(mods, inc, dec):
        s["hotkey_mods"], s["hotkey_inc"], s["hotkey_dec"] = hotkey_mod.sort_buttons(mods), inc, dec
    return s


def resolve(settings: dict, game: Optional[str], ac: bool):
    """Returns (scope, config) that should be active."""
    if game and game in settings["games"]:
        return "game", settings["games"][game]["config"]
    if ac and settings["ac"] is not None:
        return "ac", settings["ac"]
    return "default", settings["default"]


def _config_out(c: dict) -> dict:
    return {
        "mode": c["mode"],
        "fixed": c["fixed"],
        "rpm": c["rpm"],
        "response": c["response"],
        "tdp": dict(c["tdp"]),
        "perf": dict(c["perf"]),
        "curves": {k: [{"temp": t, "speed": v} for t, v in sorted(cv.items())] for k, cv in c["curves"].items()},
    }


# ---------------- controller ----------------

class FanController:
    def __init__(self, settings_path: str, on_save=None, manage_tdp: bool = False,
                 runtime_dir: str = "", home: str = ""):
        self.settings_path = settings_path
        self.on_save = on_save
        self.manage_tdp = manage_tdp
        self.runtime_dir = runtime_dir
        self.home = home
        self.settings = self._load()
        apply_log_level(self.settings)
        self.info, self.error = hw.get_fan_info()
        if self.info:
            logger.info(
                "Fans: %s | edge: %s | tctl: %s",
                [f.pwm for f in self.info.fans], self.info.edge, self.info.tctl,
            )
        else:
            logger.error(self.error)
        self.is_root = os.geteuid() == 0
        if not self.is_root:
            logger.error("Plugin is not running as root: fan control will fail. plugin.json needs flags ['root'].")

        # context
        self.game: Optional[str] = None
        self.game_name: Optional[str] = None
        self.ac = hw.on_ac()
        self._last_ac_poll = time.monotonic()
        self.hhd = hw.hhd_running()
        self.hhd_mode = hw.hhd_fan_mode() if self.hhd else None
        self._last_hhd_poll = time.monotonic()

        # control state
        self.controlling = False
        self.active_key = None
        self.fan_data: Optional[dict] = None
        self.last_pwm: Optional[int] = None
        self.last_reassert = 0.0
        self.last_t = time.monotonic()
        self.in_setpoint = False
        self.v_curr = 0.0      # 0..1
        self.v_target = 0.0
        self.t_target: Optional[int] = None
        self.temp_ema: Optional[float] = None
        self.inst_ref: Optional[float] = None
        self.rpm_pct: Optional[float] = None
        self.failsafe_active = False
        self.stall_since: Optional[float] = None
        self.stalled = False
        self.last_temps = (None, None)
        self.last_rpm: list = []
        self.history = collections.deque(maxlen=HISTORY_LEN)
        self._last_hist = 0.0
        self._last_beat = 0.0
        self.last_error: Optional[str] = None

        # TDP / power state
        self.ryzenadj: Optional[str] = None
        self.smu = None
        self.tdp_method: Optional[str] = None
        if manage_tdp:
            self.smu = smu_mod.Smu()
            self.ryzenadj = tdp.find_ryzenadj(runtime_dir, home)  # fallback only
            logger.info("TDP: built-in SMU %s (family %s), ryzenadj fallback: %s",
                        "supported" if self.smu.supported else "unsupported",
                        self.smu.family, self.ryzenadj or "none")
        self.sdtdp = tdp.simpledeckytdp_installed(home) if home else False
        self.tdp_applied: Optional[int] = None
        self.tdp_error: Optional[str] = None
        self._tdp_target: Optional[int] = None   # last attempted value (success or not)
        self._last_tdp = -1e9
        self._tdp_burst: list = []
        self._clock_offset = time.time() - time.monotonic()
        self.cpu_boost_applied: Optional[bool] = None
        self.cpu_boost_ok = tdp.cpu_boost_supported()
        self.perf = perf.PerfApplier() if manage_tdp else None
        self.perf_errors: list = []
        self._perf_key = None
        self._last_perf = -1e9
        self.perf_caps = {
            "cpu_profiles": perf.cpu_profiles_available(),
            "smt": perf.smt_supported(),
            "gpu": perf.gpu_supported(),
            "gpu_range": perf.gpu_od_range(),
        } if manage_tdp else {}
        self.soc_hist = collections.deque(maxlen=SOC_AVG_N)
        self.soc_w: Optional[float] = None
        self.bat_w: Optional[float] = None

        self._save_task: Optional[asyncio.Task] = None
        self._wake = asyncio.Event()

        # performance overlay
        self.ov_writer = overlay_mod.StatusWriter()
        self.ov_result: dict = {}
        if self.settings.get("overlay"):
            try:
                self.overlay_sync()
            except Exception as e:
                logger.error("Overlay setup: %s", e)

    # ---------- settings ----------
    def _load(self) -> dict:
        try:
            with open(self.settings_path) as f:
                return _sanitize_settings(json.load(f))
        except FileNotFoundError:
            return copy.deepcopy(DEFAULT_SETTINGS)
        except Exception as e:
            logger.error("Could not read settings, using defaults: %s", e)
            return copy.deepcopy(DEFAULT_SETTINGS)

    def _save_now(self):
        os.makedirs(os.path.dirname(self.settings_path), exist_ok=True)
        tmp = self.settings_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.settings, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self.settings_path)
        if self.on_save:
            try:
                self.on_save(self.settings)
            except Exception as e:
                logger.error("on_save hook failed: %s", e)

    def _schedule_save(self):
        if self._save_task and not self._save_task.done():
            self._save_task.cancel()

        async def later():
            await asyncio.sleep(1.0)
            try:
                self._save_now()
            except Exception as e:
                logger.error("Could not save settings: %s", e)

        self._save_task = asyncio.get_event_loop().create_task(later())

    def _changed(self, reset_state=False):
        if reset_state:
            self._reset_state()
        self._schedule_save()
        self._wake.set()

    def _reset_state(self):
        self.fan_data = None
        self.last_pwm = None
        self.temp_ema = None
        self.inst_ref = None
        self.rpm_pct = None

    @property
    def scope_and_config(self):
        return resolve(self.settings, self.game, self.ac)

    @property
    def cfg(self) -> dict:
        return self.scope_and_config[1]

    def get_settings(self) -> dict:
        scope, cfg = self.scope_and_config
        return {
            "scope": scope,
            "game": {"appid": self.game, "name": self.game_name} if self.game else None,
            "has_game_profile": bool(self.game and self.game in self.settings["games"]),
            "has_ac_profile": self.settings["ac"] is not None,
            "on_ac": self.ac,
            "config": _config_out(cfg),
            "options": {k: self.settings[k] for k in BOOL_OPTIONS + tuple(OPTION_RANGES) + tuple(CHOICE_OPTIONS) + HOTKEY_KEYS},
            "game_profiles": [
                {"appid": a, "name": g["name"]} for a, g in sorted(self.settings["games"].items(), key=lambda x: x[1]["name"])
            ],
        }

    # ---- active-config setters ----
    def set_mode(self, mode: str):
        if mode not in MODES:
            raise ValueError(f"Unknown mode {mode}")
        if mode != self.cfg["mode"]:
            self.cfg["mode"] = mode
            self.stalled = False
            self.stall_since = None
            self._changed(reset_state=True)

    def set_point(self, curve: str, temp: int, speed: int):
        c = self.cfg["curves"][curve]
        temp = int(temp)
        if temp not in c:
            raise ValueError(f"Invalid curve point {temp}")
        c[temp] = _clamp_int(speed, 0, 100, c[temp])
        self._changed()

    def reset_curve(self, curve: str):
        self.cfg["curves"][curve] = dict(DEFAULT_CURVE)
        self._changed()

    def apply_preset(self, curve: str, preset: str):
        if preset not in PRESETS or curve not in CURVE_MODES:
            raise ValueError("Invalid preset")
        self.cfg["curves"][curve] = dict(PRESETS[preset])
        self._changed()

    def set_fixed(self, speed: int):
        self.cfg["fixed"] = _clamp_int(speed, 0, 100, self.cfg["fixed"])
        self._changed()

    def set_rpm(self, rpm: int):
        self.cfg["rpm"] = _clamp_int(rpm, 0, 8000, self.cfg["rpm"])
        self._changed()

    def set_response(self, response: str):
        if response not in RESPONSES:
            raise ValueError("Invalid response")
        if response != self.cfg["response"]:
            self.cfg["response"] = response
            self._changed(reset_state=True)

    def set_tdp(self, key: str, value):
        t = self.cfg["tdp"]
        if key == "enabled":
            t["enabled"] = bool(value)
        elif key == "watts":
            t["watts"] = _clamp_int(value, TDP_MIN, self.settings["tdp_max"], t["watts"])
        elif key == "cpu_boost":
            t["cpu_boost"] = bool(value)
        else:
            raise ValueError(f"Unknown TDP key {key}")
        self._changed()

    def set_hotkey(self, mods, inc, dec):
        """Set the controller combo; raises ValueError with a Korean message if unusable."""
        mods = hotkey_mod.sort_buttons(mods or [])
        err = hotkey_mod.validate(mods, inc, dec)
        if err:
            raise ValueError(err)
        self.settings["hotkey_mods"], self.settings["hotkey_inc"], self.settings["hotkey_dec"] = mods, inc, dec
        self._save_now()

    def reset_hotkey(self):
        self.set_hotkey(hotkey_mod.DEFAULT_MODS, hotkey_mod.DEFAULT_INC, hotkey_mod.DEFAULT_DEC)

    def tdp_step(self, delta: int) -> dict:
        """Controller hotkey: change the active profile's TDP by delta watts (turns TDP control on)."""
        t = self.cfg["tdp"]
        was = t["watts"]
        new = max(TDP_MIN, min(self.settings["tdp_max"], was + int(delta)))
        changed = new != t["watts"] or not t["enabled"]
        t["watts"] = new
        t["enabled"] = True
        if changed:
            self._changed()
        self._overlay_tick()
        return {"watts": new, "scope": self.scope_and_config[0], "changed": changed,
                "at_limit": new in (TDP_MIN, self.settings["tdp_max"])}

    def set_perf(self, key: str, value):
        pf = self.cfg["perf"]
        if key == "cpu" and value in ("keep",) + tuple(perf.CPU_PROFILES):
            pf["cpu"] = value
        elif key == "smt" and value in ("keep", "on", "off"):
            pf["smt"] = value
        elif key == "gpu" and value in perf.GPU_MODES:
            pf["gpu"] = value
            rng = self.perf_caps.get("gpu_range")
            if rng and value in ("range", "fixed") and not pf["gpu_max"]:
                pf["gpu_min"], pf["gpu_max"], pf["gpu_fixed"] = rng[0], rng[1], (rng[0] + rng[1]) // 2
        elif key in ("gpu_min", "gpu_max", "gpu_fixed"):
            pf[key] = _clamp_int(value, 0, 4000, pf[key])
        else:
            raise ValueError(f"Invalid perf setting {key}={value}")
        self._changed()

    def restore_perf(self):
        if self.perf:
            try:
                self.perf.restore_all()
            except Exception as e:
                logger.error("Could not restore CPU/GPU settings: %s", e)

    # ---- global options ----
    def set_option(self, key: str, value):
        if key in BOOL_OPTIONS:
            self.settings[key] = bool(value)
            if key == "debug_log":
                apply_log_level(self.settings)
            if key in OVERLAY_OPTIONS:
                self.overlay_sync()
        elif key in OPTION_RANGES:
            lo, hi = OPTION_RANGES[key]
            self.settings[key] = _clamp_int(value, lo, hi, self.settings[key])
        elif key in CHOICE_OPTIONS:
            if value not in CHOICE_OPTIONS[key]:
                raise ValueError(f"Bad value for {key}: {value}")
            self.settings[key] = value
            if key in OVERLAY_OPTIONS:
                self.overlay_sync()
        else:
            raise ValueError(f"Unknown option {key}")
        self._save_now()
        self._wake.set()

    # ---- profiles ----
    def set_game(self, appid, name: str = ""):
        appid = str(appid) if appid and str(appid) != "0" else None
        if appid != self.game:
            logger.info("Running game: %s (%s)", name or "-", appid or "none")
        self.game = appid
        self.game_name = name or None
        if appid and appid in self.settings["games"] and name:
            self.settings["games"][appid]["name"] = name
        self._wake.set()

    def set_game_profile(self, enabled: bool):
        if not self.game:
            raise ValueError("No game is running")
        if enabled and self.game not in self.settings["games"]:
            # start from whatever is active now
            self.settings["games"][self.game] = {
                "name": self.game_name or self.game,
                "config": copy.deepcopy(self.cfg),
            }
        elif not enabled:
            self.settings["games"].pop(self.game, None)
        self._changed()

    def delete_game_profile(self, appid: str):
        self.settings["games"].pop(str(appid), None)
        self._changed()

    def set_ac_profile(self, enabled: bool):
        if enabled and self.settings["ac"] is None:
            self.settings["ac"] = copy.deepcopy(self.settings["default"])
        elif not enabled:
            self.settings["ac"] = None
        self._changed()

    def clear_stall(self):
        self.stalled = False
        self.stall_since = None
        self.last_error = None
        self._reset_state()
        self._wake.set()

    # ---------- hardware ----------
    def _take_control(self):
        if not self.controlling:
            # Writing pwm_enable=1 makes gpd-fan reset PWM to 255 (full speed).
            # Skip it when already manual (e.g. handed over from the early-boot service).
            if any(hw.read_int(f.enable) != 1 for f in self.info.fans):
                hw.set_manual(self.info, True)
            self.controlling = True
            self.last_pwm = None
            self.last_reassert = time.monotonic()
            logger.info("Fan control: manual (plugin)")

    def release(self):
        if self.info and self.controlling:
            try:
                hw.set_manual(self.info, False)
                logger.info("Fan control: returned to EC (auto)")
            except Exception as e:
                logger.error("Could not restore EC fan control: %s", e)
        self.controlling = False
        self._reset_state()
        self._last_beat = 0.0
        try:
            hw.heartbeat_clear()
        except Exception:
            pass

    def _reassert(self):
        now = time.monotonic()
        if now - self.last_reassert < REASSERT_T:
            return
        self.last_reassert = now
        for fan in self.info.fans:
            if hw.read_int(fan.enable) != 1:
                logger.warning("pwm_enable changed externally (resume/HHD?), re-asserting")
                hw.write(fan.enable, 1)
                self.last_pwm = None

    def _write_pct(self, pct: float):
        pwm = min(255, max(0, int(round(pct / 100 * 255))))
        if pwm != self.last_pwm:
            hw.write_pwm(self.info, pwm)
            self.last_pwm = pwm

    def _read_temps(self):
        edge = tctl = None
        try:
            edge = hw.read_temp(self.info.edge)
        except Exception:
            pass
        if self.info.tctl:
            try:
                tctl = hw.read_temp(self.info.tctl)
            except Exception:
                pass
        self.last_temps = (edge, tctl)
        return edge, tctl

    def _read_rpm(self) -> list:
        self.last_rpm = [hw.read_int(f.rpm) for f in self.info.fans if f.rpm]
        return self.last_rpm

    def _poll_context(self, now: float):
        if now - self._last_ac_poll >= AC_POLL_T:
            self._last_ac_poll = now
            ac = hw.on_ac()
            if ac != self.ac:
                logger.info("Power source changed: %s", "charger" if ac else "battery")
                self._tdp_burst = [now + d for d in AC_BURST]
                self._wake.set()
            self.ac = ac
        if now - self._last_hhd_poll >= HHD_POLL_T:
            self._last_hhd_poll = now
            self.hhd = hw.hhd_running()
            self.hhd_mode = hw.hhd_fan_mode() if self.hhd else None
            if self.home:
                self.sdtdp = tdp.simpledeckytdp_installed(self.home)

    # ---------- control modes ----------
    def _curve_step(self, cfg: dict, temp: float, junction: bool, dt: float) -> float:
        curve = {t: v / 100 for t, v in sorted(cfg["curves"][cfg["mode"]].items())}
        resp = cfg["response"]

        if resp == "step":
            v, self.in_setpoint, self.fan_data = calculate_fan_speed(temp, self.fan_data, curve, junction)
            self.v_curr = v
            self.t_target = self.fan_data["t_target"]
            self.v_target = curve[self.t_target]
            return SETPOINT_UPDATE_T if self.in_setpoint else UPDATE_T

        self.t_target = None
        if resp == "linear":
            self.temp_ema = temp if self.temp_ema is None else self.temp_ema + LIN_EMA * (temp - self.temp_ema)
            target = interp_curve(curve, self.temp_ema)
            if self.fan_data is None:  # first step: jump straight to the target
                self.fan_data = {}
                self.v_curr = target
            else:
                rate = (LIN_UP if target > self.v_curr else LIN_DOWN) / 100 * dt
                self.v_curr += max(-rate, min(rate, target - self.v_curr))
            self.v_target = target
            self.in_setpoint = abs(target - self.v_curr) < 0.005
            return 1.0 if self.in_setpoint else UPDATE_T

        # instant
        target = interp_curve(curve, temp)
        if self.inst_ref is None or target >= self.v_curr or temp <= self.inst_ref - INSTANT_HYST:
            self.v_curr = target
            self.inst_ref = temp
        self.v_target = self.v_curr
        self.in_setpoint = True
        return 1.0

    def _rpm_step(self, cfg: dict, dt: float) -> float:
        target = cfg["rpm"]
        self.t_target = None
        if target <= 0:
            self.rpm_pct = 0.0
        else:
            ff = RPM_FF_BASE_PCT + (target - RPM_FF_BASE_RPM) / RPM_PER_PCT
            rpms = [r for r in self.last_rpm if r is not None]
            if self.rpm_pct is None or not rpms:
                self.rpm_pct = ff
            else:
                err = target - sum(rpms) / len(rpms)
                corr = err / RPM_PER_PCT * RPM_GAIN * dt
                self.rpm_pct += max(-RPM_MAX_STEP * dt, min(RPM_MAX_STEP * dt, corr))
        self.rpm_pct = max(0.0, min(100.0, self.rpm_pct))
        self.v_curr = self.v_target = self.rpm_pct / 100
        rpms = [r for r in self.last_rpm if r is not None]
        self.in_setpoint = bool(rpms) and abs(target - sum(rpms) / len(rpms)) < 150
        return 1.0

    def _check_failsafe(self, edge, tctl) -> bool:
        if not self.settings["failsafe"]:
            self.failsafe_active = False
            return False
        t = tctl if tctl is not None else edge
        if t is None:
            return self.failsafe_active
        limit = self.settings["failsafe_temp"]
        if not self.failsafe_active and t >= limit:
            self.failsafe_active = True
            logger.warning("Failsafe: %.1f°C >= %d°C, forcing 100%%", t, limit)
        elif self.failsafe_active and t <= limit - FAILSAFE_HYST:
            self.failsafe_active = False
            self._reset_state()
            logger.info("Failsafe cleared at %.1f°C", t)
        return self.failsafe_active

    def _check_stall(self, pct: float, now: float):
        if not self.settings["stall_check"]:
            self.stall_since = None
            return
        rpms = [r for r in self.last_rpm if r is not None]
        if pct >= STALL_MIN_PCT and rpms and all(r == 0 for r in rpms):
            if self.stall_since is None:
                self.stall_since = now
            elif now - self.stall_since >= STALL_T:
                self.stalled = True
                self.last_error = (
                    f"팬이 {pct:.0f}%로 동작해야 하는데 {STALL_T:.0f}초 동안 0 RPM입니다. "
                    "EC 자동 제어로 되돌렸습니다."
                )
                logger.error("Fan stall detected (%.0f%%, 0 RPM), returning to EC", pct)
                self.release()
        else:
            self.stall_since = None

    def _sample_history(self, now: float):
        if now - self._last_hist < HISTORY_T:
            return
        self._last_hist = now
        edge, tctl = self.last_temps
        rpms = [r for r in self.last_rpm if r is not None]
        self.history.append({
            "t": round(time.time(), 1),
            "edge": edge,
            "tctl": tctl,
            "pct": round(self.v_curr * 100, 1) if self.controlling else None,
            "rpm": rpms[0] if rpms else None,
            "soc": round(self.soc_w, 2) if self.soc_w is not None else None,
        })

    def _step(self) -> float:
        """Run one control step, return seconds to sleep."""
        now = time.monotonic()
        dt = max(0.05, min(2.0, now - self.last_t))
        self.last_t = now
        self._poll_context(now)

        edge, tctl = self._read_temps()
        self._read_rpm()

        scope, cfg = self.scope_and_config
        key = (scope, self.game if scope == "game" else None, cfg["mode"], cfg["response"])
        if key != self.active_key:
            if self.active_key is not None:
                logger.info("Active profile: %s / %s / %s", scope, cfg["mode"], cfg["response"])
            self.active_key = key
            self._reset_state()

        mode = cfg["mode"]
        if mode == "disabled" or self.stalled:
            self.release()
            self._sample_history(now)
            return IDLE_T

        self._take_control()
        self._reassert()

        if mode == "fixed":
            self.v_curr = self.v_target = cfg["fixed"] / 100
            self.in_setpoint = True
            self.t_target = None
            delay = 1.0
        elif mode == "rpm":
            delay = self._rpm_step(cfg, dt)
        else:
            junction = mode == "manual_junction" and tctl is not None
            temp = tctl if junction else edge
            if temp is None:
                raise RuntimeError("온도 센서를 읽을 수 없습니다")
            delay = self._curve_step(cfg, temp, junction, dt)

        pct = self.v_curr * 100
        if self._check_failsafe(edge, tctl):
            pct = 100.0
            delay = 1.0

        self._write_pct(pct)
        if now - self._last_beat >= HEARTBEAT_T:
            self._last_beat = now
            hw.heartbeat_beat()
        self._check_stall(pct, now)
        self._sample_history(now)
        return delay

    def _read_power(self):
        self.soc_w = tdp.read_soc_power()
        if self.soc_w is not None:
            self.soc_hist.append(self.soc_w)
        self.bat_w = tdp.read_battery_power()

    def _perf_tick(self):
        pf = self.cfg["perf"]
        key = tuple(sorted(pf.items()))
        now = time.monotonic()
        # apply on change; re-check periodically (writes only when a value drifted)
        if key != self._perf_key or now - self._last_perf >= self.settings.get("tdp_interval", TDP_REAPPLY_T) or self._tdp_burst:
            self._perf_key = key
            self._last_perf = now
            errs = self.perf.apply(pf)
            if errs != self.perf_errors and errs:
                logger.error("Perf settings: %s", "; ".join(errs))
            self.perf_errors = errs

    async def _tdp_tick(self):
        if not self.manage_tdp:
            return
        try:
            self._perf_tick()
        except Exception as e:
            self.perf_errors = [f"오류: {e}"]
        t = self.cfg["tdp"]
        if not t["enabled"]:
            self.tdp_applied = None
            self.tdp_error = None
            self._tdp_target = None
            return
        now = time.monotonic()
        offset = time.time() - now
        resumed = abs(offset - self._clock_offset) > RESUME_JUMP_T
        self._clock_offset = offset
        watts = max(TDP_MIN, min(t["watts"], self.settings["tdp_max"]))
        # A failed attempt is retried on the normal period, not on every loop.
        burst = False
        while self._tdp_burst and now >= self._tdp_burst[0]:
            self._tdp_burst.pop(0)
            burst = True
        interval = self.settings.get("tdp_interval", TDP_REAPPLY_T)
        due = watts != self._tdp_target or now - self._last_tdp >= interval or resumed or burst
        if due:
            self._last_tdp = now
            self._tdp_target = watts
            if self.ryzenadj and not os.path.exists(self.ryzenadj):
                self.ryzenadj = None
            if not self.ryzenadj and not (self.smu and self.smu.supported):
                self.ryzenadj = tdp.find_ryzenadj(self.runtime_dir, self.home)
            ok, msg, method = await tdp.apply_tdp_auto(self.smu, self.ryzenadj, watts)
            self.tdp_method = method
            if ok:
                if watts != self.tdp_applied or resumed:
                    logger.info("TDP %dW applied via %s%s%s", watts, method,
                                " (after resume)" if resumed else "", f" [{msg}]" if msg else "")
                self.tdp_applied = watts
                self.tdp_error = None
            else:
                if msg != self.tdp_error:
                    logger.error("TDP %dW failed: %s", watts, msg)
                self.tdp_error = msg
                self.tdp_applied = None
        if self.cpu_boost_ok and (due or t["cpu_boost"] != self.cpu_boost_applied):
            if tdp.set_cpu_boost(t["cpu_boost"]):
                self.cpu_boost_applied = t["cpu_boost"]

    async def _run_tdp_only(self):
        """No controllable fan: still offer TDP control and monitoring."""
        while True:
            now = time.monotonic()
            self._poll_context(now)
            self._read_power()
            try:
                await self._tdp_tick()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.tdp_error = f"오류: {e}"
            self._sample_history(now)
            self._overlay_tick()
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=IDLE_T)
            except asyncio.TimeoutError:
                pass

    async def run(self):
        if not self.info:
            if self.manage_tdp:
                await self._run_tdp_only()
            return
        while True:
            try:
                self._read_power()
                delay = self._step()
                if not self.stalled:
                    self.last_error = None
            except asyncio.CancelledError:
                raise
            except Exception as e:
                if isinstance(e, PermissionError):
                    msg = f"쓰기 권한이 없습니다: {e.filename}"
                elif isinstance(e, FileNotFoundError):
                    msg = f"센서/팬 파일을 찾을 수 없습니다: {e.filename}"
                elif isinstance(e, OSError):
                    msg = f"장치 접근 오류: {e.strerror or e} ({e.filename})"
                else:
                    msg = f"오류: {e}"
                if msg != self.last_error:
                    logger.error("Fan loop error, returning control to EC: %s", e)
                self.last_error = msg
                self.release()
                delay = ERROR_BACKOFF_T
            try:
                await self._tdp_tick()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.tdp_error = f"오류: {e}"
            try:
                self._overlay_tick()
            except Exception as e:
                logger.error("Overlay update: %s", e)
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    # ---------- performance overlay ----------
    def overlay_levels(self) -> list:
        if not self.settings.get("overlay"):
            return []
        return [lv for lv in (1, 2, 3) if self.settings.get(f"overlay_lv{lv}")]

    def overlay_sync(self) -> dict:
        levels = self.overlay_levels()
        res = overlay_mod.sync(self.home, levels, bool(self.settings.get("overlay_large", True)),
                               self.overlay_items())
        if not res["ok"]:
            logger.error("Overlay presets.conf: %s", res["error"])
        elif res["skipped"]:
            logger.info("Overlay: level(s) %s already defined by the user, left alone", res["skipped"])
        self.ov_result = res
        if levels:
            self._overlay_tick()
        else:
            self.ov_writer.clear()
        return res

    def overlay_items(self) -> list:
        """Enabled items in the user's display order."""
        order = overlay_mod.normalize_order(self.settings.get("ov_order"))
        items = [k for k in order if self.settings.get("ov_" + k)]
        return items or [k for k in order if k in overlay_mod.DEFAULT_ITEMS]

    def set_overlay_order(self, order) -> list:
        self.settings["ov_order"] = overlay_mod.normalize_order(order)
        self._save_now()
        if self.settings.get("overlay"):
            self.overlay_sync()     # level 3 rows follow the order too
        return self.settings["ov_order"]

    def _overlay_tick(self):
        if not self.settings.get("overlay"):
            return
        items = self.overlay_items()
        v = {}
        if "tdp" in items:
            t = self.cfg["tdp"]
            v["tdp"] = overlay_mod.tdp_text(self.manage_tdp and t["enabled"], self.tdp_applied, self.tdp_error)
        if "soc" in items:
            v["soc"] = overlay_mod.soc_text(self.soc_w)
        if "fan" in items:
            v["fan"] = overlay_mod.fan_text(
                self.info is not None, self.controlling,
                self.v_curr * 100 if self.controlling else None, self.failsafe_active)
        if "temp" in items:
            edge, tctl = self.last_temps
            v["temp"] = overlay_mod.temp_text(tctl if tctl is not None else edge)
        if "time" in items:
            v["time"] = overlay_mod.time_text()
        if "bat" in items:
            v["bat"] = overlay_mod.bat_text(*overlay_mod.read_battery())
        if "rem" in items:
            v["rem"] = overlay_mod.rem_text(self._remaining_hours())
        if "pwr" in items:
            v["pwr"] = overlay_mod.pwr_text(tdp.read_battery_power())
        if "net" in items:
            v["net"] = overlay_mod.net_text(overlay_mod.read_network())
        self.ov_writer.update(v, items, bool(self.settings.get("overlay_icons", True)))

    REM_TAU = 30.0   # s, smoothing of the battery power used for the remaining-time estimate

    def _remaining_hours(self, now=None):
        """Battery energy / smoothed discharge power. 'ac' while not discharging."""
        now = time.monotonic() if now is None else now
        p = tdp.read_battery_power()
        if p is None or p <= 0.1:
            self._rem_ema = None
            return "ac" if p is None else None
        prev, last = getattr(self, "_rem_ema", None), getattr(self, "_rem_t", None)
        if prev is None or last is None:
            ema = p
        else:
            a = 1 - math.exp(-max(0.0, now - last) / self.REM_TAU)
            ema = prev + (p - prev) * a
        self._rem_ema, self._rem_t = ema, now
        e = overlay_mod.read_battery_energy()
        return None if e is None else e / ema

    def overlay_stop(self):
        self.ov_writer.clear()

    def overlay_remove(self):
        self.ov_writer.clear()
        try:
            overlay_mod.sync(self.home, [])
        except Exception as e:
            logger.error("Overlay cleanup: %s", e)

    # ---------- status ----------
    def status(self) -> dict:
        scope, cfg = self.scope_and_config
        out = {
            "available": self.info is not None,
            "error": self.error,
            "is_root": self.is_root,
            "hhd_running": self.hhd,
            "hhd_fan_mode": self.hhd_mode,
            "hhd_conflict": bool(self.hhd and self.hhd_mode not in (None, "disabled") and cfg["mode"] != "disabled"),
            "mode": cfg["mode"],
            "scope": scope,
            "game_name": self.game_name,
            "on_ac": self.ac,
            "controlling": self.controlling,
            "last_error": self.last_error,
            "failsafe_active": self.failsafe_active,
            "stalled": self.stalled,
            "overlay": {
                "enabled": bool(self.settings.get("overlay")),
                "levels": self.ov_result.get("applied", []),
                "skipped": self.ov_result.get("skipped", []),
                "error": self.ov_result.get("error"),
                "net": overlay_mod.read_network() if self.settings.get("ov_net") else None,
            },
        }
        t = cfg["tdp"]
        avg = sum(self.soc_hist) / len(self.soc_hist) if self.soc_hist else None
        out["tdp"] = {
            "managed": self.manage_tdp,
            "enabled": t["enabled"],
            "watts": t["watts"],
            "applied": self.tdp_applied,
            "error": self.tdp_error,
            "ryzenadj": self.ryzenadj,
            "builtin": bool(self.smu and self.smu.supported),
            "family": self.smu.family if self.smu else None,
            "method": self.tdp_method,
            "soc_w": round(self.soc_w, 1) if self.soc_w is not None else None,
            "soc_avg": round(avg, 1) if avg is not None else None,
            "bat_w": round(self.bat_w, 1) if self.bat_w is not None else None,
            "cpu_boost_supported": self.cpu_boost_ok,
            "cpu_boost": tdp.read_cpu_boost() if self.cpu_boost_ok else None,
            "sdtdp_installed": self.sdtdp,
            "sdtdp_conflict": bool(self.sdtdp and t["enabled"]),
            "max": self.settings["tdp_max"],
            "min": TDP_MIN,
            "interval": self.settings["tdp_interval"],
            "pmf": tdp.pmf_info(),
        }
        if self.manage_tdp:
            out["perf"] = {
                **self.perf_caps,
                "errors": self.perf_errors,
                "gpu_clock": perf.gpu_clock(),
            }
        if not self.info:
            return out
        edge, tctl = self.last_temps
        out["t_edge"] = edge
        out["t_junction"] = tctl
        out["rpm"] = self.last_rpm
        out["has_junction"] = self.info.tctl is not None
        out["has_rpm"] = any(f.rpm for f in self.info.fans)
        out["driver"] = self.info.fans[0].hwmon_name
        if self.controlling:
            out["v_curr"] = round(100.0 if self.failsafe_active else self.v_curr * 100, 1)
            out["v_target"] = round(100.0 if self.failsafe_active else self.v_target * 100, 1)
            out["t_target"] = self.t_target
            out["in_setpoint"] = self.in_setpoint
        return out

    def get_history(self) -> list:
        return list(self.history)
