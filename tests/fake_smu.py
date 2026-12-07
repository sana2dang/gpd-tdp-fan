import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
ROOT = _os.path.dirname(HERE)
import sys
sys.path.insert(0, _os.path.join(ROOT, "py_modules"))
from gpd_tdp_fan import smu as S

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

