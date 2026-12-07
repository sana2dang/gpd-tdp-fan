#!/usr/bin/env python3
"""Build the release zip that Decky installs and the self-updater downloads.

    pnpm run build                      # dist/index.js first
    python3 scripts/make_release_zip.py # -> out/gpd-tdp-fan-v<version>.zip

The zip has one top folder "gpd-tdp-fan/" and is checked with the same rules the
updater applies on the device (plugin name, version, required files), so a zip that
passes here will install.
"""
import json
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "py_modules"))
from gpd_tdp_fan import updater  # noqa: E402

TOP = "gpd-tdp-fan"
FILES = ["main.py", "plugin.json", "package.json", "README.md", "README.html", "NOTICE",
         "LICENSE", "LICENSE-LGPL-3.0", "LICENSE-GPL-3.0", "LICENSE-decky-plugin-template",
         "dist/index.js"]
DIRS = [("py_modules/gpd_tdp_fan", (".py",)), ("docs", (".png",))]


def main():
    version = json.load(open(os.path.join(ROOT, "package.json"), encoding="utf-8"))["version"]
    if not os.path.exists(os.path.join(ROOT, "dist", "index.js")):
        sys.exit("dist/index.js not found - run `pnpm run build` first")
    out_dir = os.path.join(ROOT, "out")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, f"{TOP}-v{version}.zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in FILES:
            z.write(os.path.join(ROOT, f), f"{TOP}/{f}")
        for d, exts in DIRS:
            for n in sorted(os.listdir(os.path.join(ROOT, d))):
                if n.endswith(exts):
                    z.write(os.path.join(ROOT, d, n), f"{TOP}/{d}/{n}")
    top = updater.verify_zip(out, version)   # raises UpdateError if the device would reject it
    assert top == TOP
    print(f"{out}  ({os.path.getsize(out) // 1024} KB, v{version}) - verified")
    print(f"Release: tag v{version}, attach this file as is (name must start with '{TOP}').")


if __name__ == "__main__":
    main()
