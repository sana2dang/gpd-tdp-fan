# CPU/GPU performance controls (EPP, governor, SMT, GPU clock mode).
# Same sysfs interfaces as SimpleDeckyTDP (aarron-lee/SimpleDeckyTDP, BSD-3-Clause):
#   cpu_utils.py (epp/governor/smt paths), power_utils.py, gpu_utils.py (amdgpu level / OD clocks).
# Differences: governor+EPP merged into one "CPU profile"; every control has a
# "keep" value and the original state is restored when returning to "keep".
# License: LGPL-3.0

import glob
import os
import re
from typing import Optional

CPU_DIR = "/sys/devices/system/cpu"
SMT_PATH = CPU_DIR + "/smt/control"
DRM_GLOB = "/sys/class/drm/card*/device"

# CPU profile -> (governor, epp or None)
CPU_PROFILES = {
    "power": ("powersave", "power"),
    "balance_power": ("powersave", "balance_power"),
    "balance_performance": ("powersave", "balance_performance"),
    "performance": ("performance", None),   # EPP is forced to performance by the driver
}
GPU_MODES = ("keep", "auto", "low", "high", "range", "fixed")


def _read(p: str) -> Optional[str]:
    try:
        with open(p) as f:
            return f.read().strip()
    except OSError:
        return None


def _write(p: str, v: str) -> bool:
    try:
        with open(p, "w") as f:
            f.write(v)
        return True
    except OSError:
        return False


def _cpu_files(name: str) -> list:
    return sorted(glob.glob(f"{CPU_DIR}/cpu[0-9]*/cpufreq/{name}"))


# ---------------- discovery ----------------

def cpu_profiles_available() -> list:
    """Profiles the current cpufreq driver supports.
    With EPP (amd-pstate-epp, intel_pstate): all four.
    Without EPP: only 'balance_power' (= plain powersave governor) and 'performance'."""
    gfiles = _cpu_files("scaling_available_governors")
    efiles = _cpu_files("energy_performance_available_preferences")
    govs = (_read(gfiles[0]) or "").split() if gfiles else []
    epps = (_read(efiles[0]) or "").split() if efiles else []
    out = []
    for name, (gov, epp) in CPU_PROFILES.items():
        if gov not in govs:
            continue
        if epp is None or epp in epps or (not epps and name == "balance_power"):
            out.append(name)
    return out


def smt_supported() -> bool:
    return _read(SMT_PATH) in ("on", "off")


def _gpu_dir() -> Optional[str]:
    for d in sorted(glob.glob(DRM_GLOB)):
        if os.path.exists(os.path.join(d, "power_dpm_force_performance_level")):
            return d
    return None


def gpu_od_range() -> Optional[tuple]:
    d = _gpu_dir()
    if not d:
        return None
    txt = _read(os.path.join(d, "pp_od_clk_voltage")) or ""
    m = re.search(r"OD_RANGE:\s*SCLK:\s*(\d+)\s*Mhz\s*(\d+)\s*Mhz", txt, re.I)
    return (int(m.group(1)), int(m.group(2))) if m else None


def gpu_supported() -> bool:
    return _gpu_dir() is not None


def gpu_clock() -> Optional[int]:
    """Current GPU core clock in MHz (marked with * in pp_dpm_sclk)."""
    d = _gpu_dir()
    if not d:
        return None
    for line in (_read(os.path.join(d, "pp_dpm_sclk")) or "").splitlines():
        if line.rstrip().endswith("*"):
            m = re.search(r"(\d+)\s*Mhz", line, re.I)
            if m:
                return int(m.group(1))
    return None


# ---------------- apply with restore ----------------

class PerfApplier:
    """Applies a perf config; remembers original values so 'keep' restores them."""

    def __init__(self):
        self.orig_gov: dict = {}
        self.orig_epp: dict = {}
        self.orig_smt: Optional[str] = None
        self.gpu_touched = False
        self.last_gpu: Optional[tuple] = None

    # -- CPU profile --
    def _set_cpu(self, profile: str) -> list:
        errs = []
        if profile == "keep":
            for p, v in self.orig_gov.items():
                if _read(p) != v:
                    _write(p, v)
            for p, v in self.orig_epp.items():
                if _read(p) != v:
                    _write(p, v)
            self.orig_gov.clear()
            self.orig_epp.clear()
            return errs
        if profile not in CPU_PROFILES:
            return [f"알 수 없는 CPU 프로필 {profile}"]
        gov, epp = CPU_PROFILES[profile]
        for p in _cpu_files("scaling_governor"):
            cur = _read(p)
            if cur is None:
                continue
            self.orig_gov.setdefault(p, cur)
            if cur != gov and not _write(p, gov):
                errs.append("governor 쓰기 실패")
                break
        if epp:
            for p in _cpu_files("energy_performance_preference"):
                cur = _read(p)
                if cur is None:
                    continue
                self.orig_epp.setdefault(p, cur)
                if cur != epp and not _write(p, epp):
                    errs.append("EPP 쓰기 실패")
                    break
        return errs

    # -- SMT --
    def _set_smt(self, value: str) -> list:
        if not smt_supported():
            return []
        cur = _read(SMT_PATH)
        if value == "keep":
            if self.orig_smt is not None and cur != self.orig_smt:
                _write(SMT_PATH, self.orig_smt)
            self.orig_smt = None
            return []
        if self.orig_smt is None:
            self.orig_smt = cur
        if cur != value and not _write(SMT_PATH, value):
            return ["SMT 쓰기 실패"]
        return []

    # -- GPU --
    def _set_gpu(self, mode: str, gmin: int, gmax: int, gfixed: int) -> list:
        d = _gpu_dir()
        if not d:
            return []
        level = os.path.join(d, "power_dpm_force_performance_level")
        od = os.path.join(d, "pp_od_clk_voltage")
        if mode == "keep":
            if self.gpu_touched and _read(level) != "auto":
                _write(level, "auto")
            self.gpu_touched = False
            self.last_gpu = None
            return []
        cur = _read(level)
        if mode in ("auto", "low", "high"):
            self.gpu_touched = True
            self.last_gpu = (mode,)
            if cur != mode and not _write(level, mode):
                return ["GPU 모드 쓰기 실패"]
            return []
        rng = gpu_od_range()
        if not rng:
            return ["이 GPU는 클럭 범위 설정(OD)을 지원하지 않습니다"]
        lo, hi = rng
        if mode == "fixed":
            a = b = max(lo, min(hi, gfixed))
        else:
            a, b = max(lo, min(hi, gmin)), max(lo, min(hi, gmax))
            if a > b:
                a, b = b, a
        want = ("manual", a, b)
        # Re-write only when something changed or the level was reset (e.g. after resume)
        if self.last_gpu == want and cur == "manual":
            return []
        self.gpu_touched = True
        if cur != "manual" and not _write(level, "manual"):
            return ["GPU 수동 모드 전환 실패"]
        ok = _write(od, f"s 0 {a}") and _write(od, f"s 1 {b}") and _write(od, "c")
        if not ok:
            return ["GPU 클럭 쓰기 실패"]
        self.last_gpu = want
        return []

    def apply(self, perf: dict) -> list:
        errs = []
        errs += self._set_cpu(perf.get("cpu", "keep"))
        smt = perf.get("smt", "keep")
        errs += self._set_smt(smt)
        errs += self._set_gpu(perf.get("gpu", "keep"), perf.get("gpu_min", 0), perf.get("gpu_max", 0), perf.get("gpu_fixed", 0))
        return errs

    def restore_all(self):
        self.apply({"cpu": "keep", "smt": "keep", "gpu": "keep"})
