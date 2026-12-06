# Direct SMU access for setting power limits, without the ryzenadj binary.
# Ported from RyzenAdj (FlyGoat/RyzenAdj, LGPL-3.0):
#   lib/nb_smu_ops.c   (mailbox protocol, addresses)
#   lib/linux/osdep_linux_mem.c (SMN access through PCI config 0xB8/0xBC of 00:00.0)
#   lib/api.c          (message IDs per family)
#   lib/cpuid.c        (family detection)
# Only the "set limit" path is ported. Reading the PM table needs /dev/mem,
# which SteamOS blocks; monitoring uses the amdgpu sensor instead.
# License: LGPL-3.0 (derived from RyzenAdj, LGPL-3.0)

import os
import struct
import threading
import time
from typing import Optional

PCI_CONFIG = "/sys/bus/pci/devices/0000:00:00.0/config"
NB_ADDR = 0xB8
NB_DATA = 0xBC

REP_OK = 0x01
REP_FAILED = 0xFF
REP_UNKNOWN_CMD = 0xFE
REP_REJECTED_PREREQ = 0xFD
REP_REJECTED_BUSY = 0xFC
SMU_TEST_MSG = 0x1
RESPONSE_TIMEOUT = 0.5  # s (ryzenadj waits forever; we don't)

# (msg, rep, arg_base)
MP1_ADDR_2 = (0x3B10528, 0x3B10578, 0x3B10998)  # Van Gogh, Rembrandt, Mendocino, Phoenix, Hawk Point
MP1_ADDR_3 = (0x3B10928, 0x3B10978, 0x3B10998)  # Krackan, Strix Point, Strix Halo
PSMU_ADDR_1 = (0x3B10A20, 0x3B10A80, 0x3B10A88)

# (cpu family, model) -> name, from RyzenAdj cpuid.c (APUs used in handhelds only)
FAMILIES = {
    (0x17, 144): "VANGOGH", (0x17, 145): "VANGOGH", (0x17, 160): "MENDOCINO",
    (0x19, 64): "REMBRANDT", (0x19, 68): "REMBRANDT",
    (0x19, 116): "PHOENIX", (0x19, 120): "PHOENIX", (0x19, 117): "HAWKPOINT",
    (0x1A, 32): "STRIXPOINT", (0x1A, 36): "STRIXPOINT",
    (0x1A, 96): "KRACKANPOINT", (0x1A, 112): "STRIXHALO",
}
MP1_BY_FAMILY = {
    "VANGOGH": MP1_ADDR_2, "REMBRANDT": MP1_ADDR_2, "MENDOCINO": MP1_ADDR_2,
    "PHOENIX": MP1_ADDR_2, "HAWKPOINT": MP1_ADDR_2,
    "KRACKANPOINT": MP1_ADDR_3, "STRIXPOINT": MP1_ADDR_3, "STRIXHALO": MP1_ADDR_3,
}
# Message IDs (same for every family above)
MSG_STAPM = 0x14
MSG_FAST = 0x15
MSG_SLOW = 0x16
MSG_TCTL = 0x19
MSG_APU_SKIN = 0x33          # value * 256; Van Gogh..Hawk Point only
PSMU_MSG_STAPM = 0x31        # stapm retry on PSMU, as ryzenadj does
SKIN_FAMILIES = ("VANGOGH", "REMBRANDT", "MENDOCINO", "PHOENIX", "HAWKPOINT")

_lock = threading.Lock()


def detect_family(cpuinfo: str = "/proc/cpuinfo") -> Optional[str]:
    fam = model = None
    vendor_ok = False
    try:
        with open(cpuinfo) as f:
            for line in f:
                k, _, v = line.partition(":")
                k = k.strip()
                if k == "vendor_id":
                    vendor_ok = v.strip() == "AuthenticAMD"
                elif k == "cpu family" and fam is None:
                    fam = int(v)
                elif k == "model" and model is None:
                    model = int(v)
                if fam is not None and model is not None:
                    break
    except (OSError, ValueError):
        return None
    if not vendor_ok or fam is None or model is None:
        return None
    return FAMILIES.get((fam, model))


class PciConfig:
    """32-bit access to a PCI config space file (what libpci's linux_sysfs does)."""

    def __init__(self, path: str = PCI_CONFIG):
        self.fd = os.open(path, os.O_RDWR)

    def read32(self, off: int) -> int:
        return struct.unpack("<I", os.pread(self.fd, 4, off))[0]

    def write32(self, off: int, val: int):
        os.pwrite(self.fd, struct.pack("<I", val & 0xFFFFFFFF), off)

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass


class Mailbox:
    def __init__(self, pci, addrs):
        self.pci = pci
        self.msg, self.rep, self.arg = addrs

    def _rd(self, addr: int) -> int:
        self.pci.write32(NB_ADDR, addr & ~0x3)
        return self.pci.read32(NB_DATA)

    def _wr(self, addr: int, val: int):
        self.pci.write32(NB_ADDR, addr)
        self.pci.write32(NB_DATA, val)

    def _wait(self) -> int:
        deadline = time.monotonic() + RESPONSE_TIMEOUT
        while True:
            r = self._rd(self.rep)
            if r != 0:
                return r
            if time.monotonic() > deadline:
                return 0
            time.sleep(0.0005)

    def test(self) -> bool:
        """ryzenadj's smu_service_test: arg echo + test message."""
        self._wr(self.rep, 0)
        self._wr(self.arg, 0x47)
        if self._rd(self.arg) != 0x47:
            raise PermissionError("PCI 설정 공간에 쓸 수 없습니다 (Secure Boot/커널 lockdown 확인)")
        self._wr(self.msg, SMU_TEST_MSG)
        return self._wait() == REP_OK

    def request(self, msg_id: int, arg0: int) -> int:
        self._wr(self.rep, 0)
        for i in range(6):
            self._wr(self.arg + 4 * i, arg0 if i == 0 else 0)
        self._wr(self.msg, msg_id)
        return self._wait()


def _rep_text(r: int) -> str:
    return {
        0: "SMU 응답 없음 (시간 초과)",
        REP_FAILED: "SMU 실패",
        REP_UNKNOWN_CMD: "지원하지 않는 명령",
        REP_REJECTED_PREREQ: "SMU가 거부 (조건 불충족)",
        REP_REJECTED_BUSY: "SMU 사용 중",
    }.get(r, f"SMU 응답 0x{r:x}")


class Smu:
    """Sets APU power limits through the SMU mailbox."""

    def __init__(self, family: Optional[str] = None, pci_factory=PciConfig):
        self.family = family if family is not None else detect_family()
        self.pci_factory = pci_factory

    @property
    def supported(self) -> bool:
        if self.family not in MP1_BY_FAMILY:
            return False
        return self.pci_factory is not PciConfig or os.path.exists(PCI_CONFIG)

    def set_tdp(self, watts: int, temp_limit: int = 95):
        """Returns (ok, message). ok means the STAPM limit was accepted."""
        if self.family not in MP1_BY_FAMILY:
            return False, f"지원하지 않는 CPU ({self.family or '알 수 없음'})"
        mw = int(watts) * 1000
        with _lock:
            pci = self.pci_factory()
            try:
                mp1 = Mailbox(pci, MP1_BY_FAMILY[self.family])
                if not mp1.test():
                    return False, "SMU 테스트 메시지에 응답하지 않습니다"
                r = mp1.request(MSG_STAPM, mw)
                if r != REP_OK:
                    # ryzenadj retries STAPM on the PSMU mailbox
                    r = Mailbox(pci, PSMU_ADDR_1).request(PSMU_MSG_STAPM, mw)
                if r != REP_OK:
                    return False, f"STAPM 설정 실패: {_rep_text(r)}"
                problems = []
                for name, mid, val in (("fast", MSG_FAST, mw), ("slow", MSG_SLOW, mw), ("tctl", MSG_TCTL, temp_limit)):
                    rr = mp1.request(mid, val)
                    if rr != REP_OK:
                        problems.append(f"{name}: {_rep_text(rr)}")
                if self.family in SKIN_FAMILIES:
                    mp1.request(MSG_APU_SKIN, temp_limit * 256)  # optional, ignore result
                return True, "; ".join(problems)
            finally:
                pci.close()
