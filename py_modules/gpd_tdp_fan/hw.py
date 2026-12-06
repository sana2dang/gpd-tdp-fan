# Hardware discovery and sysfs access.
# Based on Handheld Daemon (hhd-dev/hhd) src/adjustor/core/fan/utils.py
# License: LGPL-2.1-or-later

import os
from typing import NamedTuple, Optional

HWMON_DIR = "/sys/class/hwmon"

# Same hwmon names HHD accepts. GPD Win Mini 2025 (G1617-02, HX370) -> "gpdfan"
FAN_HWMONS_LEGACY = ["oxpec"]
FAN_HWMONS = ["oxp_ec", "gpdfan", "ayaneo_ec", "acer"]


class Fan(NamedTuple):
    hwmon_name: str
    pwm: str
    enable: str
    rpm: Optional[str]
    legacy: bool


class FanInfo(NamedTuple):
    fans: list
    edge: str
    tctl: Optional[str]


def _hwmons():
    try:
        entries = sorted(os.listdir(HWMON_DIR))
    except OSError:
        return
    for d in entries:
        if not d.startswith("hwmon"):
            continue
        path = os.path.join(HWMON_DIR, d)
        try:
            with open(os.path.join(path, "name")) as f:
                yield path, f.read().strip()
        except OSError:
            continue


def _find_amd_temp(want: str) -> Optional[str]:
    for path, name in _hwmons():
        if name != want:
            continue
        # Skip eGPUs: the APU's hwmon device exposes local_cpus
        if not os.path.exists(os.path.join(path, "device", "local_cpus")):
            continue
        fn = os.path.join(path, "temp1_input")
        if os.path.exists(fn):
            return fn
    return None


def find_edge_temp() -> Optional[str]:
    return _find_amd_temp("amdgpu")


def find_tctl_temp() -> Optional[str]:
    return _find_amd_temp("k10temp")


def find_fans() -> list:
    fans = []
    for path, name in _hwmons():
        if name not in FAN_HWMONS and name not in FAN_HWMONS_LEGACY:
            continue
        files = os.listdir(path)
        for fn in sorted(files):
            if fn.startswith("pwm") and fn[3:].isdigit() and f"{fn}_enable" in files:
                idx = fn[3:]
                rpm = f"fan{idx}_input"
                fans.append(
                    Fan(
                        hwmon_name=name,
                        pwm=os.path.join(path, fn),
                        enable=os.path.join(path, f"{fn}_enable"),
                        rpm=os.path.join(path, rpm) if rpm in files else None,
                        legacy=name in FAN_HWMONS_LEGACY,
                    )
                )
    return fans


def get_fan_info() -> tuple:
    """Returns (FanInfo | None, error message | None)."""
    fans = find_fans()
    if not fans:
        return None, (
            "PWM 제어 가능한 팬을 찾지 못했습니다 (gpdfan hwmon 없음). "
            "커널 6.18 이상에 gpd_fan 드라이버가 포함되어야 합니다. "
            "'modinfo gpd_fan'으로 드라이버가 있는지, 'lsmod | grep gpd'로 로드됐는지 확인하세요."
        )
    edge = find_edge_temp()
    if edge is None:
        return None, "amdgpu edge 온도 센서를 찾지 못했습니다."
    return FanInfo(fans=fans, edge=edge, tctl=find_tctl_temp()), None


def read_temp(path: str) -> float:
    with open(path) as f:
        return int(f.read()) / 1000


def read_int(path: str) -> Optional[int]:
    # gpd-fan returns EOPNOTSUPP for pwm1 in auto mode on most boards
    try:
        with open(path) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def write(path: str, value) -> None:
    with open(path, "w") as f:
        f.write(str(value))


def set_manual(info: FanInfo, enable: bool) -> None:
    for fan in info.fans:
        if enable:
            write(fan.enable, 1)
        else:
            # 2 = EC automatic (0 on legacy oxpec). NB: on gpdfan 0 = full speed.
            write(fan.enable, 0 if fan.legacy else 2)


def write_pwm(info: FanInfo, pwm: int) -> None:
    for fan in info.fans:
        write(fan.pwm, pwm)


def hhd_installed() -> bool:
    """Cheap check: HHD binary or state file present (Bazzite 44+ ships without HHD)."""
    import glob

    if any(os.path.exists(p) for p in ("/usr/bin/hhd", "/usr/local/bin/hhd", "/etc/hhd/state.yml")):
        return True
    return bool(glob.glob("/home/*/.local/bin/hhd") or glob.glob("/var/home/*/.local/bin/hhd")
                or glob.glob("/home/*/.config/hhd/state.yml") or glob.glob("/var/home/*/.config/hhd/state.yml"))


def hhd_running() -> bool:
    """Detect a running Handheld Daemon, which may also touch the fan."""
    if not hhd_installed():
        return False
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return False
    for pid in pids:
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                args = f.read().split(b"\0")
        except OSError:
            continue
        for a in args[:2]:
            base = os.path.basename(a.decode(errors="ignore"))
            if base == "hhd":
                return True
    return False


# ---------------- power supply ----------------

POWER_DIR = "/sys/class/power_supply"


def on_ac() -> bool:
    """True if a mains/USB-PD charger is connected."""
    try:
        names = os.listdir(POWER_DIR)
    except OSError:
        return False
    for n in names:
        base = os.path.join(POWER_DIR, n)
        try:
            with open(os.path.join(base, "type")) as f:
                typ = f.read().strip()
            if typ not in ("Mains", "USB"):
                continue
            with open(os.path.join(base, "online")) as f:
                if f.read().strip() == "1":
                    return True
        except OSError:
            continue
    return False


# ---------------- HHD state ----------------

HHD_STATE_FILES = ["/etc/hhd/state.yml"]
HHD_STATE_GLOBS = ["/home/*/.config/hhd/state.yml", "/var/home/*/.config/hhd/state.yml"]


def _yaml_path_value(text: str, path: list) -> Optional[str]:
    """Tiny indentation-based lookup of a scalar at `path` (no PyYAML needed)."""
    stack = []  # (indent, key)
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip() or line.lstrip().startswith("- "):
            continue
        indent = len(line) - len(line.lstrip())
        if ":" not in line:
            continue
        key, _, val = line.strip().partition(":")
        key = key.strip().strip("'\"")
        while stack and stack[-1][0] >= indent:
            stack.pop()
        cur = [k for _, k in stack] + [key]
        val = val.strip().strip("'\"")
        if cur == path and val:
            return val
        stack.append((indent, key))
    return None


def hhd_fan_mode() -> Optional[str]:
    """HHD's configured fan mode (tdp.unified.fan.mode), or None if unknown."""
    import glob

    files = list(HHD_STATE_FILES)
    for g in HHD_STATE_GLOBS:
        files += glob.glob(g)
    for fn in files:
        try:
            with open(fn) as f:
                v = _yaml_path_value(f.read(), ["tdp", "unified", "fan", "mode"])
        except OSError:
            continue
        if v:
            return v
    return None


# ---------------- watchdog heartbeat ----------------
# Contents are CLOCK_MONOTONIC seconds, which does not advance during suspend,
# so the watchdog does not misfire right after resume.

HEARTBEAT = "/run/gpd-tdp-fan-heartbeat"


def heartbeat_beat():
    import time

    tmp = HEARTBEAT + ".tmp"
    with open(tmp, "w") as f:
        f.write(f"{time.monotonic():.3f}")
    os.replace(tmp, HEARTBEAT)


def heartbeat_clear():
    try:
        os.remove(HEARTBEAT)
    except FileNotFoundError:
        pass


def heartbeat_age() -> Optional[float]:
    import time

    try:
        with open(HEARTBEAT) as f:
            return time.monotonic() - float(f.read().strip())
    except (OSError, ValueError):
        return None
