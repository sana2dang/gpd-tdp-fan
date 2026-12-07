"""Tests for the GitHub-release self-updater (no network: fake opener)."""
import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
ROOT = _os.path.dirname(HERE)
import hashlib
import io
import json
import os
import sys
import tempfile
import zipfile

sys.path.insert(0, _os.path.join(ROOT, "py_modules"))
from gpd_tdp_fan import updater as up  # noqa: E402

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
    else:
        failed += 1
        print("FAIL:", name)


# ---- versions ----
check("parse", up.parse_version("v0.8.5") == (0, 8, 5) and up.parse_version("1.2") == (1, 2))
check("parse bad", up.parse_version("v1.0-beta") is None and up.parse_version(None) is None)
check("newer", up.newer("0.9.0", "0.8.5") and up.newer("v0.8.10", "0.8.9") and up.newer("1.0", "0.99.99"))
check("not newer", not up.newer("0.8.5", "0.8.5") and not up.newer("0.8.4", "0.8.5") and not up.newer("0.9", "0.9.0"))
check("bad never newer", not up.newer("garbage", "0.8.5") and not up.newer("0.9.0", ""))


def make_zip(version="0.9.0", name="GPD TDP Fan", top="gpd-tdp-fan", extra=None, skip=()):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        files = {
            f"{top}/plugin.json": json.dumps({"name": name, "flags": ["root"]}),
            f"{top}/package.json": json.dumps({"name": "gpd-tdp-fan", "version": version}),
            f"{top}/main.py": "# new main\n",
            f"{top}/dist/index.js": "// new ui\n",
            f"{top}/py_modules/gpd_tdp_fan/__init__.py": "",
        }
        files.update(extra or {})
        for n, c in files.items():
            if n.split("/", 1)[-1] in skip:
                continue
            z.writestr(n, c)
    return buf.getvalue()


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


LIST = [
    {"tag_name": "v0.9.3-rc", "prerelease": True, "body": "rc"},
    {"tag_name": "v0.9.0", "body": "- 자동 업데이트 추가", "published_at": "2026-12-07T00:00:00Z", "html_url": "u0"},
    {"tag_name": "v0.8.9", "body": "old", "published_at": "2026-12-01T00:00:00Z"},
    {"tag_name": "v0.9.2", "body": "- 0.9.2 변경", "published_at": "2026-12-09T00:00:00Z"},
    {"tag_name": "v0.9.1", "body": "- 0.9.1 변경", "published_at": "2026-12-08T00:00:00Z"},
    {"tag_name": "draft", "draft": True},
]


def opener_for(release: dict, blobs: dict, rel_list=None):
    def op(req):
        url = req.full_url
        if url == up.API_LATEST:
            if release is None:
                raise Exception("HTTP Error 404: Not Found")
            return Resp(json.dumps(release).encode())
        if url == up.API_LIST:
            if rel_list is None:
                raise Exception("HTTP Error 500")
            return Resp(json.dumps(rel_list).encode())
        return Resp(blobs[url])
    return op


ZIP = make_zip()
SHA = hashlib.sha256(ZIP).hexdigest()
REL = {
    "tag_name": "v0.9.0", "name": "v0.9.0", "body": "- 자동 업데이트 추가", "html_url": "https://github.com/x/releases/v0.9.0",
    "assets": [
        {"name": "source.tar.gz", "browser_download_url": "https://dl/src", "size": 10},
        {"name": "gpd-tdp-fan-v0.9.0.zip", "browser_download_url": "https://dl/zip", "size": len(ZIP), "digest": "sha256:" + SHA},
    ],
}
OP = opener_for(REL, {"https://dl/zip": ZIP})

# ---- check ----
r = up.check("0.8.5", OP)
check("available", r["available"] and r["latest"] == "0.9.0" and r["error"] is None)
check("asset picked", r["info"]["asset"]["url"] == "https://dl/zip" and r["info"]["asset"]["sha256"] == SHA)
check("notes", "자동 업데이트" in r["notes"])
check("same version", not up.check("0.9.0", OP)["available"])
check("newer local", not up.check("1.0.0", OP)["available"])
r = up.check("0.8.5", opener_for(None, {}))
check("no release 404", not r["available"] and "릴리즈가 없습니다" in r["error"])
r = up.check("0.8.5", opener_for({**REL, "assets": []}, {}))
check("no zip asset", not r["available"] and "zip" in r["error"])
def boom(req):
    raise OSError("network unreachable")
check("network error", up.check("0.8.5", boom)["error"] == "network unreachable")

# ---- changelog ----
REL2 = {**REL, "tag_name": "v0.9.2", "body": "- 0.9.2 변경"}
op_cl = opener_for(REL2, {}, LIST)
r = up.check("0.9.0", op_cl)
check("changelog skipped versions", [e["version"] for e in r["changelog"]] == ["0.9.2", "0.9.1"])
check("changelog dates", r["changelog"][0]["published"] == "2026-12-09")
check("current notes", r["current_notes"]["version"] == "0.9.0" and "자동" in r["current_notes"]["notes"])
check("no prerelease/draft", all("rc" not in e["version"] for e in r["changelog"]))
r = up.check("0.9.2", op_cl)
check("up to date: no new, current notes", r["changelog"] == [] and r["current_notes"]["version"] == "0.9.2")
r = up.check("0.9.0", opener_for(REL2, {}, None))   # list endpoint fails -> fallback to latest body
check("changelog fallback", [e["version"] for e in r["changelog"]] == ["0.9.2"] and r["current_notes"] is None)

# ---- verify_zip ----
with tempfile.TemporaryDirectory() as d:
    def vz(data, version="0.9.0"):
        p = os.path.join(d, "t.zip")
        open(p, "wb").write(data)
        try:
            return up.verify_zip(p, version)
        except up.UpdateError as e:
            return "ERR:" + str(e)
    check("good zip", vz(ZIP) == "gpd-tdp-fan")
    check("other plugin", vz(make_zip(name="Evil")).startswith("ERR:다른 플러그인"))
    check("version mismatch", vz(ZIP, "0.9.1").startswith("ERR:버전"))
    check("missing dist", vz(make_zip(skip=("dist/index.js",))).startswith("ERR:dist/index.js"))
    check("traversal", vz(make_zip(extra={"gpd-tdp-fan/../../etc/x": "x"})).startswith("ERR:잘못된 경로"))
    check("two tops", vz(make_zip(extra={"other/x": "x"})).startswith("ERR:zip 안에 폴더"))
    check("not zip", vz(b"hello").startswith("ERR:zip 파일이 아닙니다"))

# ---- install end-to-end (no restart) ----
with tempfile.TemporaryDirectory() as d:
    plugins = os.path.join(d, "plugins")
    pdir = os.path.join(plugins, "gpd-tdp-fan")
    os.makedirs(os.path.join(pdir, "dist"))
    open(os.path.join(pdir, "main.py"), "w").write("# old main\n")
    open(os.path.join(pdir, "old_only.txt"), "w").write("x")
    os.makedirs(os.path.join(plugins, "OtherPlugin"))

    info = up.check("0.8.5", OP)["info"]
    res = up.install(info, pdir, OP, restart=False)
    check("install ok", res["ok"] and res["version"] == "0.9.0")
    check("new files", open(os.path.join(pdir, "main.py")).read() == "# new main\n"
          and os.path.exists(os.path.join(pdir, "dist", "index.js")))
    check("old files gone", not os.path.exists(os.path.join(pdir, "old_only.txt")))
    check("no leftovers", sorted(os.listdir(plugins)) == ["OtherPlugin", "gpd-tdp-fan"])

    # bad hash -> nothing changes
    bad = dict(info, asset=dict(info["asset"], sha256="0" * 64))
    before = open(os.path.join(pdir, "main.py")).read()
    res = up.install(bad, pdir, OP, restart=False)
    check("hash mismatch rejected", not res["ok"] and "해시" in res["error"])
    check("untouched after hash fail", open(os.path.join(pdir, "main.py")).read() == before)
    check("no leftovers 2", sorted(os.listdir(plugins)) == ["OtherPlugin", "gpd-tdp-fan"])

    # wrong plugin inside the zip -> rejected, untouched
    evil = make_zip(name="Evil")
    op2 = opener_for(REL, {"https://dl/zip": evil})
    info2 = dict(info, asset=dict(info["asset"], sha256=hashlib.sha256(evil).hexdigest(), size=len(evil)))
    res = up.install(info2, pdir, op2, restart=False)
    check("evil rejected", not res["ok"] and "다른 플러그인" in res["error"])
    check("untouched after evil", os.path.exists(os.path.join(pdir, "dist", "index.js")))

    # swap failure -> old folder restored
    real_rename = os.rename
    calls = {"n": 0}

    def flaky(a, b):
        calls["n"] += 1
        if calls["n"] == 2:   # second rename (new -> plugin dir) fails
            raise OSError("disk full")
        return real_rename(a, b)
    os.rename = flaky
    open(os.path.join(pdir, "marker"), "w").write("keep")
    res = up.install(info, pdir, OP, restart=False)
    os.rename = real_rename
    check("swap fail reported", not res["ok"] and "disk full" in res["error"])
    check("old restored", os.path.exists(os.path.join(pdir, "marker")))
    check("no leftovers 3", sorted(os.listdir(plugins)) == ["OtherPlugin", "gpd-tdp-fan"])

    # too large
    big = dict(info, asset=dict(info["asset"], size=up.MAX_ZIP + 1))
    check("too big", "너무 큽니다" in up.install(big, pdir, OP, restart=False)["error"])

# progress callback
with tempfile.TemporaryDirectory() as d:
    pdir = os.path.join(d, "plugins", "gpd-tdp-fan"); os.makedirs(pdir)
    seen = []
    res = up.install(up.check("0.8.5", OP)["info"], pdir, OP, restart=False, progress=lambda *a: seen.append(a[0]))
    order = [x for i, x in enumerate(seen) if i == 0 or seen[i - 1] != x]
    check("progress stages", res["ok"] and order == ["download", "verify", "install"])

# ---- ssl context is verifying ----
import ssl  # noqa: E402
ctx = up.ssl_context()
check("ssl verifies", ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname)

print(f"update: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
