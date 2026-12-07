import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
ROOT = _os.path.dirname(HERE)
import sys, asyncio, os, tempfile, json, logging
sys.path.insert(0, _os.path.join(ROOT, "py_modules"))
from gpd_tdp_fan import smu as S, tdp as T, controller as C, hw as H
ok = lambda c, m: print(("PASS " if c else "FAIL ") + m)

class FakeSmu:
    """Emulates SMN index/data access through PCI config 0xB8/0xBC and the SMU mailboxes."""
    def __init__(self, reject=(), silent=False, readonly=False, psmu_ok=True):
        self.mem = {}; self.idx = 0; self.log = []; self.writes = []
        self.reject = set(reject); self.silent = silent; self.readonly = readonly; self.psmu_ok = psmu_ok
    def __call__(self): return self           # used as pci_factory
    def close(self): pass
    def read32(self, off):
        assert off == S.NB_DATA, off
        return self.mem.get(self.idx, 0)
    def write32(self, off, val):
        if off == S.NB_ADDR: self.idx = val; return
        assert off == S.NB_DATA
        self.writes.append((self.idx, val))
        if self.readonly and self.idx not in (S.MP1_ADDR_2[0], S.MP1_ADDR_3[0]):
            return
        self.mem[self.idx] = val
        for msg, rep, arg in (S.MP1_ADDR_2, S.MP1_ADDR_3, S.PSMU_ADDR_1):
            if self.idx == msg:
                arg0 = self.mem.get(arg, 0)
                box = "psmu" if (msg, rep, arg) == S.PSMU_ADDR_1 else "mp1"
                self.log.append((box, val, arg0))
                if self.silent: return
                if box == "psmu": self.mem[rep] = S.REP_OK if self.psmu_ok else S.REP_FAILED
                elif val in self.reject: self.mem[rep] = S.REP_REJECTED_PREREQ
                else: self.mem[rep] = S.REP_OK

# 1) normal Hawk Point
f = FakeSmu(); smu = S.Smu("HAWKPOINT", pci_factory=f)
okk, msg = smu.set_tdp(10)
ok(okk and msg == "", "Hawk Point: set 10W ok")
ok(f.log == [("mp1", 0x1, 0x47), ("mp1", 0x14, 10000), ("mp1", 0x15, 10000), ("mp1", 0x16, 10000), ("mp1", 0x19, 95), ("mp1", 0x33, 95 * 256)],
   "message sequence = ryzenadj (test, stapm, fast, slow, tctl, apu-skin)")
# order inside one request: rep cleared, 6 args, then msg (as smu_service_req)
req = [w for w in f.writes][3:3 + 8]  # after test msg (rep clear, arg echo, msg) -> stapm request
ok(req[0] == (0x3B10578, 0) and [a for a, _ in req[1:7]] == [0x3B10998 + 4 * i for i in range(6)] and req[7] == (0x3B10528, 0x14),
   "request register order: clear rep -> args0..5 -> msg")
ok(f.mem.get(0x3B10998) == 95 * 256, "last arg written")
# 2) Strix Point uses other mailbox, no skin message
f = FakeSmu(); okk, _ = S.Smu("STRIXPOINT", pci_factory=f).set_tdp(20)
ok(okk and f.log[0] == ("mp1", 1, 0x47) and all(m != 0x33 for _, m, _ in f.log) and ("mp1", 0x14, 20000) in f.log, "Strix Point: MP1_ADDR_3, no skin msg")
ok(any(a == S.MP1_ADDR_3[0] for a, _ in f.writes) and not any(a == S.MP1_ADDR_2[1] for a, _ in f.writes), "Strix Point addresses")
# 3) STAPM rejected on MP1 -> PSMU retry
f = FakeSmu(reject={0x14}); okk, msg = S.Smu("HAWKPOINT", pci_factory=f).set_tdp(12)
ok(okk and ("psmu", 0x31, 12000) in f.log, "STAPM rejected -> PSMU 0x31 retry")
f = FakeSmu(reject={0x14}, psmu_ok=False); okk, msg = S.Smu("HAWKPOINT", pci_factory=f).set_tdp(12)
ok(not okk and "STAPM" in msg, f"both rejected -> failure: {msg}")
# 4) fast rejected -> still ok (stapm applied) but reported
f = FakeSmu(reject={0x15}); okk, msg = S.Smu("HAWKPOINT", pci_factory=f).set_tdp(12)
ok(okk and "fast" in msg, f"partial: {msg}")
# 5) no response -> timeout, no hang
S.RESPONSE_TIMEOUT = 0.05
import time; t = time.time(); f = FakeSmu(silent=True); okk, msg = S.Smu("HAWKPOINT", pci_factory=f).set_tdp(12)
ok(not okk and time.time() - t < 1, f"silent SMU -> timeout in {time.time()-t:.2f}s: {msg}")
# 6) PCI not writable (lockdown)
f = FakeSmu(readonly=True)
try:
    S.Smu("HAWKPOINT", pci_factory=f).set_tdp(12); ok(False, "readonly should raise")
except PermissionError as e:
    ok("Secure Boot" in str(e), "readonly PCI -> PermissionError with hint")
# 7) unsupported family
okk, msg = S.Smu("CEZANNE", pci_factory=FakeSmu()).set_tdp(12); ok(not okk and not S.Smu("CEZANNE", pci_factory=FakeSmu()).supported, f"unsupported family: {msg}")

# 8) apply_tdp_auto: builtin first, ryzenadj fallback
async def auto():
    root = tempfile.mkdtemp(); rz = root + "/ryzenadj"
    open(rz, "w").write("#!/bin/sh\necho \"Successfully set stapm_limit to $2\"\n"); os.chmod(rz, 0o755)
    r = await T.apply_tdp_auto(S.Smu("HAWKPOINT", pci_factory=FakeSmu()), rz, 15); ok(r[0] and r[2] == "builtin", f"auto: builtin preferred {r}")
    r = await T.apply_tdp_auto(S.Smu("HAWKPOINT", pci_factory=FakeSmu(silent=True)), rz, 15); ok(r[0] and r[2] == "ryzenadj", f"auto: builtin fails -> ryzenadj {r}")
    r = await T.apply_tdp_auto(S.Smu("HAWKPOINT", pci_factory=FakeSmu(readonly=True)), None, 15); ok(not r[0] and "내장 방식 실패" in r[1], f"auto: builtin fails, no ryzenadj -> {r[1]}")
    r = await T.apply_tdp_auto(S.Smu("CEZANNE", pci_factory=FakeSmu()), None, 15); ok(not r[0] and r[2] == "none", f"auto: unsupported + no ryzenadj -> {r[1]}")
asyncio.run(auto())

# 9) real PCI config file path handling with a regular file (offset math)
root = tempfile.mkdtemp(); cfg = root + "/config"; open(cfg, "wb").write(b"\0" * 256)
p = S.PciConfig(cfg); p.write32(0xB8, 0x3B10578); p.write32(0xBC, 0xDEADBEEF)
data = open(cfg, "rb").read(); p.close()
ok(data[0xB8:0xBC] == (0x3B10578).to_bytes(4, "little") and data[0xBC:0xC0] == (0xDEADBEEF).to_bytes(4, "little"), "PciConfig little-endian pwrite at 0xB8/0xBC")
