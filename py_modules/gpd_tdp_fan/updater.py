"""Self-update from GitHub Releases (sana2dang/gpd-tdp-fan).

check():   asks the GitHub API for the latest release and compares versions.
install(): downloads the release zip, verifies it, swaps the plugin folder, restarts Decky.

Safety
  * HTTPS with certificate verification (system CA bundle; never unverified).
  * SHA-256 checked against the digest GitHub publishes for the asset, when present.
  * The zip must contain exactly one top folder with plugin.json name "GPD TDP Fan",
    package.json version == the release version, main.py and dist/index.js, and no
    absolute or ".." paths.
  * The old folder is kept until the new one is in place; on failure it is restored.
"""
import hashlib
import json
import os
import shutil
import ssl
import subprocess
import tempfile
import time
import urllib.request
import zipfile

REPO = "sana2dang/gpd-tdp-fan"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
API_LIST = f"https://api.github.com/repos/{REPO}/releases?per_page=30"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
PLUGIN_NAME = "GPD TDP Fan"
MAX_ZIP = 50 * 1024 * 1024
TIMEOUT = 15
CA_FILES = (
    "/etc/ssl/certs/ca-certificates.crt",   # SteamOS / Arch / Debian
    "/etc/ssl/cert.pem",
    "/etc/pki/tls/certs/ca-bundle.crt",      # Fedora / Bazzite
)


def parse_version(v):
    """'v0.8.5' -> (0, 8, 5); None if not a plain dotted version."""
    if not isinstance(v, str):
        return None
    v = v.strip()
    if v[:1] in ("v", "V"):
        v = v[1:]
    parts = v.split(".")
    try:
        nums = tuple(int(p) for p in parts)
    except ValueError:
        return None
    return nums if 1 <= len(nums) <= 4 else None


def newer(latest, current) -> bool:
    a, b = parse_version(latest), parse_version(current)
    if a is None or b is None:
        return False
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


def ssl_context() -> ssl.SSLContext:
    """Verified context. Decky's bundled Python may lack CA certs, so fall back to the system bundle."""
    ctx = ssl.create_default_context()
    for f in CA_FILES:
        if os.path.exists(f):
            ctx.load_verify_locations(cafile=f)
            break
    return ctx


def _get(url: str, opener=None, accept="application/vnd.github+json"):
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "gpd-tdp-fan-updater"})
    if opener:
        return opener(req)
    return urllib.request.urlopen(req, timeout=TIMEOUT, context=ssl_context())


def _pick_asset(assets):
    zips = [a for a in assets or [] if str(a.get("name", "")).endswith(".zip")]
    for a in zips:
        if a["name"].startswith("gpd-tdp-fan"):
            return a
    return zips[0] if zips else None


def fetch_latest(opener=None) -> dict:
    """Latest release info from GitHub (raises on network/API errors)."""
    with _get(API_LATEST, opener) as r:
        data = json.loads(r.read().decode("utf-8"))
    asset = _pick_asset(data.get("assets"))
    digest = (asset or {}).get("digest") or ""
    return {
        "tag": data.get("tag_name") or "",
        "version": (data.get("tag_name") or "").lstrip("vV"),
        "name": data.get("name") or "",
        "notes": (data.get("body") or "")[:4000],
        "html_url": data.get("html_url") or RELEASES_PAGE,
        "published": data.get("published_at") or "",
        "asset": asset and {
            "name": asset.get("name"),
            "url": asset.get("browser_download_url"),
            "size": asset.get("size") or 0,
            "sha256": digest[7:].lower() if digest.startswith("sha256:") else None,
        },
    }


def fetch_changelog(opener=None) -> list:
    """Published (non-draft, non-prerelease) releases: [{version, tag, notes, published, url}], newest first."""
    with _get(API_LIST, opener) as r:
        data = json.loads(r.read().decode("utf-8"))
    out = []
    for rel in data if isinstance(data, list) else []:
        if rel.get("draft") or rel.get("prerelease"):
            continue
        ver = (rel.get("tag_name") or "").lstrip("vV")
        if parse_version(ver) is None:
            continue
        out.append({"version": ver, "tag": rel.get("tag_name"), "notes": (rel.get("body") or "")[:4000],
                    "published": (rel.get("published_at") or "")[:10], "url": rel.get("html_url") or RELEASES_PAGE})
    out.sort(key=lambda x: parse_version(x["version"]), reverse=True)
    return out


def changelog_for(entries: list, current: str, latest: str) -> tuple:
    """(new: releases newer than current up to latest, cur: the current version's entry or None)."""
    new = [e for e in entries if newer(e["version"], current) and not newer(e["version"], latest)]
    cur = next((e for e in entries if parse_version(e["version"]) == parse_version(current)), None)
    return new, cur


def check(current: str, opener=None) -> dict:
    out = {"current": current, "latest": None, "available": False, "notes": "", "html_url": RELEASES_PAGE,
           "error": None, "checked_at": time.time(), "info": None, "changelog": [], "current_notes": None}
    try:
        info = fetch_latest(opener)
    except Exception as e:  # network down, 404 (no release yet), rate limit ...
        msg = str(e)
        if "404" in msg:
            msg = "아직 공개된 릴리즈가 없습니다"
        out["error"] = msg
        return out
    out.update(latest=info["version"], notes=info["notes"], html_url=info["html_url"], info=info)
    try:
        new, cur = changelog_for(fetch_changelog(opener), current, info["version"])
    except Exception:
        new, cur = [], None
    if not new and newer(info["version"], current):
        new = [{"version": info["version"], "tag": info["tag"], "notes": info["notes"],
                "published": info["published"][:10], "url": info["html_url"]}]
    out["changelog"], out["current_notes"] = new, cur
    out["available"] = bool(info["asset"]) and newer(info["version"], current)
    if newer(info["version"], current) and not info["asset"]:
        out["error"] = "새 릴리즈에 zip 파일이 없습니다"
    return out


# ---------------- install ----------------

class UpdateError(Exception):
    pass


def download(asset: dict, dest: str, opener=None, progress=None) -> str:
    if not asset or not asset.get("url"):
        raise UpdateError("다운로드할 파일이 없습니다")
    if asset.get("size", 0) > MAX_ZIP:
        raise UpdateError("파일이 너무 큽니다")
    h = hashlib.sha256()
    total = 0
    with _get(asset["url"], opener, accept="application/octet-stream") as r, open(dest, "wb") as f:
        while True:
            chunk = r.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_ZIP:
                raise UpdateError("파일이 너무 큽니다")
            h.update(chunk)
            f.write(chunk)
            if progress:
                progress("download", total, asset.get("size") or 0)
    if asset.get("sha256") and h.hexdigest() != asset["sha256"]:
        raise UpdateError("파일 해시가 맞지 않습니다 (손상되었거나 변조됨)")
    return dest


def verify_zip(path: str, version: str) -> str:
    """Return the top folder name inside the zip, or raise UpdateError."""
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise UpdateError("zip 파일이 아닙니다")
    with z:
        names = z.namelist()
        tops = set()
        for n in names:
            if n.startswith("/") or "\\" in n or ".." in n.split("/"):
                raise UpdateError(f"잘못된 경로가 들어 있습니다: {n}")
            tops.add(n.split("/", 1)[0])
        if len(tops) != 1:
            raise UpdateError("zip 안에 폴더가 하나여야 합니다")
        top = tops.pop()
        for req in ("plugin.json", "package.json", "main.py", "dist/index.js"):
            if f"{top}/{req}" not in names:
                raise UpdateError(f"{req}가 없습니다")
        try:
            pj = json.loads(z.read(f"{top}/plugin.json"))
            pk = json.loads(z.read(f"{top}/package.json"))
        except ValueError:
            raise UpdateError("plugin.json / package.json을 읽을 수 없습니다")
        if pj.get("name") != PLUGIN_NAME:
            raise UpdateError(f"다른 플러그인입니다: {pj.get('name')}")
        if parse_version(pk.get("version")) != parse_version(version):
            raise UpdateError(f"버전이 맞지 않습니다 (zip {pk.get('version')}, 릴리즈 {version})")
        if sum(i.file_size for i in z.infolist()) > 4 * MAX_ZIP:
            raise UpdateError("압축 해제 크기가 너무 큽니다")
    return top


def swap_in(zip_path: str, top: str, plugin_dir: str):
    """Extract next to plugin_dir and swap folders; restore the old one on failure."""
    plugin_dir = os.path.abspath(plugin_dir)
    parent = os.path.dirname(plugin_dir)
    base = os.path.basename(plugin_dir)
    # staging/backup live next to the plugin (same filesystem for atomic renames) but are
    # removed again before Decky restarts, so it never sees them as extra plugins
    stage = tempfile.mkdtemp(prefix=f".{base}-new-", dir=parent)
    backup = os.path.join(parent, f".{base}-old")
    try:
        with zipfile.ZipFile(zip_path) as z:
            z.extractall(stage)
        new_dir = os.path.join(stage, top)
        st = os.stat(plugin_dir)
        for root, dirs, files in os.walk(new_dir):
            for n in dirs + files:
                p = os.path.join(root, n)
                try:
                    os.chown(p, st.st_uid, st.st_gid)
                except OSError:
                    pass
        if os.path.exists(backup):
            shutil.rmtree(backup, ignore_errors=True)
        os.rename(plugin_dir, backup)
        try:
            os.rename(new_dir, plugin_dir)
        except OSError:
            os.rename(backup, plugin_dir)
            raise
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    shutil.rmtree(backup, ignore_errors=True)


def restart_decky():
    env = {k: v for k, v in os.environ.items() if k not in ("LD_LIBRARY_PATH", "LD_PRELOAD", "PYTHONHOME", "PYTHONPATH")}
    env["PATH"] = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    # --no-block: we are inside plugin_loader, which is about to be restarted
    subprocess.Popen(["systemctl", "--no-block", "restart", "plugin_loader.service"], env=env,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def install(info: dict, plugin_dir: str, opener=None, restart=True, progress=None) -> dict:
    """Download + verify + swap (+ restart). Returns {"ok", "error", "version"}.
    progress(stage, done, total) is called with stage in download / verify / install."""
    tmp = tempfile.mkdtemp(prefix="gpd-tdp-fan-update-")
    step = progress or (lambda *a: None)
    try:
        step("download", 0, (info.get("asset") or {}).get("size") or 0)
        path = download(info.get("asset"), os.path.join(tmp, "update.zip"), opener, progress)
        step("verify", 0, 0)
        top = verify_zip(path, info["version"])
        step("install", 0, 0)
        swap_in(path, top, plugin_dir)
    except UpdateError as e:
        return {"ok": False, "error": str(e), "version": info.get("version")}
    except Exception as e:
        return {"ok": False, "error": f"업데이트 실패: {e}", "version": info.get("version")}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if restart:
        restart_decky()
    return {"ok": True, "error": None, "version": info["version"]}
