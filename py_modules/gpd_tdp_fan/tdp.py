# TDP control and power monitoring.
# TDP is applied the same way as SimpleDeckyTDP (aarron-lee/SimpleDeckyTDP, BSD-3-Clause):
# stapm/fast/slow limits set to the same value, re-applied periodically.
# Primary path: built-in SMU mailbox access (smu.py, no external binary).
# Fallback: an existing ryzenadj binary, if one is found.
# License: LGPL-2.1-or-later

import asyncio
import glob
import os
import shutil
import stat
from typing import Optional

TDP_TEMP_LIMIT = 95  # °C, same as SimpleDeckyTDP
APPLY_TIMEOUT = 4.0
POLICY_GLOB = "/sys/devices/system/cpu/cpufreq/policy*/boost"
LEGACY_BOOST = "/sys/devices/system/cpu/cpufreq/boost"
HWMON_DIR = "/sys/class/hwmon"
POWER_DIR = "/sys/class/power_supply"
OK_MARK = "Successfully set stapm_limit"


# ---------------- ryzenadj discovery ----------------

def candidates(runtime_dir: str, home: str) -> list:
    return [
        os.path.join(runtime_dir, "bin", "ryzenadj"),                       # user-provided
        os.path.join(home, ".local", "bin", "ryzenadj"),
        "/usr/bin/ryzenadj",
        "/usr/local/bin/ryzenadj",
        os.path.join(home, "homebrew", "plugins", "SimpleDeckyTDP", "bin", "ryzenadj"),
    ]


def _usable(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def find_ryzenadj(runtime_dir: str, home: str) -> Optional[str]:
    for p in candidates(runtime_dir, home):
        if _usable(p):
            return p
    return None


def simpledeckytdp_installed(home: str) -> bool:
    return os.path.isdir(os.path.join(home, "homebrew", "plugins", "SimpleDeckyTDP"))


# ---------------- apply ----------------

def _clean_env() -> dict:
    # Decky's bundled runtime sets LD_LIBRARY_PATH, which breaks system binaries.
    return {k: v for k, v in os.environ.items() if k not in ("LD_LIBRARY_PATH", "PYTHONPATH", "PYTHONHOME")}


def tdp_args(path: str, watts: int) -> list:
    mw = str(int(watts) * 1000)
    t = str(TDP_TEMP_LIMIT)
    return [
        path,
        "--stapm-limit", mw,
        "--fast-limit", mw,
        "--slow-limit", mw,
        "--tctl-temp", t,
        "--apu-skin-temp", t,
        "--dgpu-skin-temp", t,
    ]


async def apply_tdp(path: str, watts: int):
    """Run ryzenadj asynchronously. Returns (ok, message)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *tdp_args(path, watts),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=_clean_env(),
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=APPLY_TIMEOUT)
        except asyncio.TimeoutError:
            proc.kill()
            return False, "ryzenadj 응답 시간 초과"
    except OSError as e:
        return False, f"ryzenadj 실행 실패: {e}"
    text = out.decode(errors="ignore")
    # Some optional limits (e.g. dgpu skin temp) are unsupported on APUs and make
    # ryzenadj return non-zero even though the TDP itself was applied.
    if OK_MARK in text:
        return True, ""
    lines = [l for l in text.splitlines() if l.strip() and "fallback to /dev/mem" not in l]
    return False, (lines[-1] if lines else f"ryzenadj 종료 코드 {proc.returncode}")


async def apply_tdp_auto(smu, ryzenadj: Optional[str], watts: int):
    """Built-in SMU access first; ryzenadj binary only as a fallback.
    Returns (ok, message, method)."""
    err = None
    if smu is not None and smu.supported:
        try:
            ok, msg = await asyncio.to_thread(smu.set_tdp, watts, TDP_TEMP_LIMIT)
        except Exception as e:  # permission/lockdown/IO errors
            ok, msg = False, str(e)
        if ok:
            return True, msg, "builtin"
        err = f"내장 방식 실패: {msg}"
    if ryzenadj:
        ok, msg = await apply_tdp(ryzenadj, watts)
        return ok, ("" if ok else msg), "ryzenadj"
    if err:
        return False, err, "builtin"
    fam = getattr(smu, "family", None)
    return False, f"이 CPU({fam or '알 수 없음'})는 내장 방식을 지원하지 않고 ryzenadj도 없습니다", "none"


# ---------------- CPU boost ----------------

def cpu_boost_paths() -> list:
    paths = sorted(glob.glob(POLICY_GLOB))
    if paths:
        return paths
    return [LEGACY_BOOST] if os.path.exists(LEGACY_BOOST) else []


def cpu_boost_supported() -> bool:
    return bool(cpu_boost_paths())


def read_cpu_boost() -> Optional[bool]:
    paths = cpu_boost_paths()
    if not paths:
        return None
    try:
        with open(paths[0]) as f:
            return f.read().strip() == "1"
    except OSError:
        return None


def set_cpu_boost(enabled: bool) -> bool:
    ok = False
    for p in cpu_boost_paths():
        try:
            with open(p) as f:
                if f.read().strip() == ("1" if enabled else "0"):
                    ok = True
                    continue
            with open(p, "w") as f:
                f.write("1" if enabled else "0")
            ok = True
        except OSError:
            continue
    return ok


# ---------------- monitoring ----------------

_SOC_PATH: Optional[str] = None


def _find_soc_power() -> Optional[str]:
    try:
        dirs = sorted(os.listdir(HWMON_DIR))
    except OSError:
        return None
    for d in dirs:
        base = os.path.join(HWMON_DIR, d)
        try:
            with open(os.path.join(base, "name")) as f:
                if f.read().strip() != "amdgpu":
                    continue
        except OSError:
            continue
        if not os.path.exists(os.path.join(base, "device", "local_cpus")):
            continue  # skip discrete GPUs
        p = os.path.join(base, "power1_input")
        if os.path.exists(p):
            return p
    return None


def read_soc_power() -> Optional[float]:
    """SoC (APU package) power in watts, from amdgpu hwmon power1_input."""
    global _SOC_PATH
    if _SOC_PATH is None:
        _SOC_PATH = _find_soc_power() or ""
    if not _SOC_PATH:
        return None
    try:
        with open(_SOC_PATH) as f:
            return int(f.read().strip()) / 1_000_000
    except (OSError, ValueError):
        return None


def read_battery_power() -> Optional[float]:
    """Battery discharge power in watts (None while charging/full or unknown)."""
    for bat in sorted(glob.glob(os.path.join(POWER_DIR, "BAT*"))):
        try:
            with open(os.path.join(bat, "status")) as f:
                if f.read().strip() != "Discharging":
                    return None
            p = os.path.join(bat, "power_now")
            if os.path.exists(p):
                with open(p) as f:
                    return abs(int(f.read().strip())) / 1_000_000
            with open(os.path.join(bat, "current_now")) as f:
                cur = abs(int(f.read().strip()))
            with open(os.path.join(bat, "voltage_now")) as f:
                vol = abs(int(f.read().strip()))
            return cur * vol / 1e12
        except (OSError, ValueError):
            continue
    return None


# ---------------- firmware power management (diagnostics) ----------------

def pmf_info() -> dict:
    """amd_pmf (AMD Platform Management Framework) can rewrite power limits on its own,
    e.g. when the charger is plugged in. Reported so the UI can explain overrides."""
    prof = None
    try:
        with open("/sys/firmware/acpi/platform_profile") as f:
            prof = f.read().strip()
    except OSError:
        pass
    return {"loaded": os.path.isdir("/sys/module/amd_pmf"), "platform_profile": prof}
