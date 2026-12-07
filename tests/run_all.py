#!/usr/bin/env python3
"""Run every test script in this folder.

    python3 tests/run_all.py            # all
    python3 tests/run_all.py overlay    # only scripts whose name contains "overlay"

test_*.py  : self-checking scripts; pass = exit code 0 and no "FAIL" line.
smoke_*.py : print-only scenario scripts; pass = exit code 0 (read the output when changing that area).

Linux only (uses /proc, FIFOs, os.geteuid...). On Windows run it inside WSL.
No hardware or root needed: sysfs, the SMU and the network are faked.
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TIMEOUT = 240


def main():
    filt = sys.argv[1] if len(sys.argv) > 1 else ""
    names = sorted(n for n in os.listdir(HERE)
                   if (n.startswith("test_") or n.startswith("smoke_")) and n.endswith(".py") and filt in n)
    failed = []
    for n in names:
        t0 = time.time()
        try:
            p = subprocess.run([sys.executable, os.path.join(HERE, n)], capture_output=True, text=True,
                               timeout=TIMEOUT, cwd=HERE)
            out = p.stdout + p.stderr
            bad = p.returncode != 0 or (n.startswith("test_") and any(l.startswith("FAIL") for l in out.splitlines()))
        except subprocess.TimeoutExpired:
            out, bad = f"timeout after {TIMEOUT}s", True
        src = p.stdout if not bad and 'p' in locals() and p.stdout.strip() else out
        last = next((l for l in reversed(src.strip().splitlines()) if l.strip()), "")
        print(f"{'FAIL' if bad else ' ok '}  {n:<28} {time.time() - t0:5.1f}s  {last[:70]}")
        if bad:
            failed.append((n, out))
    for n, out in failed:
        print(f"\n===== {n} =====\n{out[-3000:]}")
    print(f"\n{len(names) - len(failed)}/{len(names)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
