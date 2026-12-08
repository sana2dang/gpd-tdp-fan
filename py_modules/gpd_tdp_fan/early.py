# Early-boot fan control: a systemd service that applies the saved fan
# settings as soon as the gpdfan hwmon appears, long before Steam/Decky load.
# When the Decky plugin starts it takes over (handoff) and stops the service.
# License: LGPL-2.1-or-later

import asyncio
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import time

logger = logging.getLogger("gpd_tdp_fan")

SERVICE = "gpd-tdp-fan-early.service"
UNIT_PATH = f"/etc/systemd/system/{SERVICE}"
LIB_DIR = "/var/lib/gpd-tdp-fan"                # writable on Bazzite and SteamOS (read-only /usr)
OLD_LIB_DIRS = []  # same-name dirs from older layouts (none yet)
CONF_DIR = "/etc/gpd-tdp-fan"
CONF_PATH = f"{CONF_DIR}/settings.json"
HANDOFF = "/run/gpd-tdp-fan-handoff"
WAIT_HW_T = 120.0
BOOT_HOLD_MAX_T = 30.0  # safety cap for the boot speed without temperature feedback

UNIT = f"""[Unit]
Description=GPD TDP Fan - early boot fan control (until Decky plugin takes over)
# Start in the sysinit stage (during the Bazzite boot splash), not after multi-user.
DefaultDependencies=no
After=systemd-modules-load.service local-fs.target
RequiresMountsFor=/var
Conflicts=shutdown.target
Before=shutdown.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 -I {LIB_DIR}/early_main.py
Restart=no
TimeoutStopSec=5

[Install]
WantedBy=sysinit.target
"""

ENTRY = f"""import sys
sys.path.insert(0, {LIB_DIR!r})
from gpd_tdp_fan.early import service_main
service_main()
"""


def _run(*args) -> subprocess.CompletedProcess:
    # Decky's bundled runtime sets LD_LIBRARY_PATH, which breaks system binaries.
    env = {k: v for k, v in os.environ.items() if k not in ("LD_LIBRARY_PATH", "PYTHONPATH", "PYTHONHOME")}
    return subprocess.run(list(args), env=env, capture_output=True, text=True, timeout=20)


def systemctl(*args) -> subprocess.CompletedProcess:
    return _run("systemctl", *args)


def write_conf(settings: dict):
    os.makedirs(CONF_DIR, exist_ok=True)
    tmp = CONF_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(settings, f, indent=2)
    os.replace(tmp, CONF_PATH)


SD_SERVICE = "gpd-tdp-fan-shutdown.service"
SD_UNIT_PATH = f"/etc/systemd/system/{SD_SERVICE}"
SD_MIN_PWM = 30  # %: never leave the fan slower than this without an OS in control

# Started (no-op) at boot; its ExecStop runs at shutdown, *after* plugin_loader
# has stopped (Before= reverses on stop), and leaves the EC in manual mode so
# the fan stays quiet through the next BIOS/boot logo on a reboot.
SD_UNIT = f"""[Unit]
Description=GPD TDP Fan - keep fan in manual mode across reboot
DefaultDependencies=no
After=local-fs.target
RequiresMountsFor=/var
Before=plugin_loader.service shutdown.target
Conflicts=shutdown.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/true
ExecStop=/usr/bin/python3 -I {LIB_DIR}/shutdown_main.py
TimeoutStopSec=10

[Install]
WantedBy=sysinit.target
"""

SD_ENTRY = f"""import sys
sys.path.insert(0, {LIB_DIR!r})
from gpd_tdp_fan.early import shutdown_main
shutdown_main()
"""


WD_SERVICE = "gpd-tdp-fan-watchdog.service"
WD_UNIT_PATH = f"/etc/systemd/system/{WD_SERVICE}"
WD_TIMEOUT = 10.0  # seconds without a heartbeat before handing the fan back to the EC

WD_UNIT = f"""[Unit]
Description=GPD TDP Fan - watchdog (returns fan to EC if the plugin dies)
DefaultDependencies=no
After=local-fs.target
RequiresMountsFor=/var
Conflicts=shutdown.target
Before=shutdown.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 -I -S {LIB_DIR}/watchdog_main.py
Restart=always
RestartSec=2

[Install]
WantedBy=sysinit.target
"""

WD_ENTRY = f"""import sys
sys.path.insert(0, {LIB_DIR!r})
from gpd_tdp_fan.watchdog import main
main()
"""


def _copy_lib():
    pkg_src = os.path.dirname(os.path.abspath(__file__))
    pkg_dst = os.path.join(LIB_DIR, "gpd_tdp_fan")
    os.makedirs(LIB_DIR, exist_ok=True)
    for old in OLD_LIB_DIRS:
        if old != LIB_DIR and os.path.isdir(old):
            shutil.rmtree(old, ignore_errors=True)
    if os.path.realpath(pkg_src) != os.path.realpath(pkg_dst):
        if os.path.isdir(pkg_dst):
            shutil.rmtree(pkg_dst)
        shutil.copytree(pkg_src, pkg_dst, ignore=shutil.ignore_patterns("__pycache__"))
    for name, content in (("early_main.py", ENTRY), ("shutdown_main.py", SD_ENTRY), ("watchdog_main.py", WD_ENTRY)):
        with open(os.path.join(LIB_DIR, name), "w") as f:
            f.write(content)


def _ensure_unit(service: str, path: str, content: str, start: bool):
    changed = True
    try:
        with open(path) as f:
            changed = f.read() != content
    except FileNotFoundError:
        pass
    if changed:
        with open(path, "w") as f:
            f.write(content)
        systemctl("daemon-reload")
    # reenable moves stale WantedBy links (e.g. old multi-user.target.wants)
    args = ["reenable" if changed else "enable"] + (["--now"] if start else []) + [service]
    r = systemctl(*args)
    if r.returncode != 0:
        raise RuntimeError(f"systemctl {args[0]} {service} 실패: {r.stderr.strip()}")
    if changed and start:
        # pick up the new unit (e.g. a moved LIB_DIR) in an already running service
        systemctl("restart", service)


def _remove_unit(service: str, path: str):
    if os.path.exists(path):
        systemctl("disable", "--now", service)
        os.remove(path)
        systemctl("daemon-reload")
        logger.info("Removed %s", service)


def sync(settings: dict):
    """Install/remove the helper services to match the settings (idempotent)."""
    need_early = bool(settings.get("early_boot"))
    need_sd = bool(settings.get("keep_on_shutdown"))
    need_wd = bool(settings.get("watchdog"))
    if need_early or need_sd or need_wd:
        _copy_lib()
        write_conf(settings)
    if need_wd:
        _ensure_unit(WD_SERVICE, WD_UNIT_PATH, WD_UNIT, start=True)
    else:
        _remove_unit(WD_SERVICE, WD_UNIT_PATH)
    if need_early:
        _ensure_unit(SERVICE, UNIT_PATH, UNIT, start=False)
    else:
        _remove_unit(SERVICE, UNIT_PATH)
    if need_sd:
        # must be active now so that its ExecStop runs at this shutdown
        _ensure_unit(SD_SERVICE, SD_UNIT_PATH, SD_UNIT, start=True)
    else:
        _remove_unit(SD_SERVICE, SD_UNIT_PATH)
    if not (need_early or need_sd or need_wd):
        shutil.rmtree(LIB_DIR, ignore_errors=True)
        for old in OLD_LIB_DIRS:
            shutil.rmtree(old, ignore_errors=True)
        shutil.rmtree(CONF_DIR, ignore_errors=True)


def uninstall():
    sync({})


# Earlier builds of this plugin under other names: their helper services and files.
LEGACY = [
    {   # "HHD Fan" (v0.1-0.2)
        "services": ["hhd-fan-early.service"],
        "paths": ["/usr/local/lib/hhd-fan", "/etc/hhd-fan"],
    },
    {   # "GPD Fan" (v0.3-0.5)
        "services": ["gpd-fan-early.service", "gpd-fan-shutdown.service", "gpd-fan-watchdog.service"],
        "paths": ["/var/lib/gpd-fan", "/usr/local/lib/gpd-fan", "/etc/gpd-fan", "/run/gpd-fan-heartbeat"],
    },
]


def remove_legacy() -> bool:
    """Remove helper services/files left by older builds (HHD Fan, GPD Fan)."""
    found = False
    reload = False
    for entry in LEGACY:
        for svc in entry["services"]:
            unit = f"/etc/systemd/system/{svc}"
            if os.path.exists(unit):
                systemctl("disable", "--now", svc)
                os.remove(unit)
                found = reload = True
        for p in entry["paths"]:
            if os.path.isdir(p):
                shutil.rmtree(p, ignore_errors=True)
                found = True
            elif os.path.exists(p):
                try:
                    os.remove(p)
                    found = True
                except OSError:
                    pass
    if reload:
        systemctl("daemon-reload")
    if found:
        logger.info("Removed services/files of older builds")
    return found


def watchdog_installed() -> bool:
    return os.path.exists(WD_UNIT_PATH)


def installed() -> bool:
    return os.path.exists(UNIT_PATH)


def shutdown_installed() -> bool:
    return os.path.exists(SD_UNIT_PATH)


def handoff():
    """Stop the early service without letting it hand the fan back to the EC."""
    if systemctl("is-active", "--quiet", SERVICE).returncode != 0:
        return
    with open(HANDOFF, "w") as f:
        f.write(str(time.time()))
    systemctl("stop", SERVICE)
    logger.info("Took over fan control from early-boot service")


# ---------------- service side ----------------

def _uptime() -> float:
    try:
        with open("/proc/uptime") as f:
            return float(f.read().split()[0])
    except Exception:
        return -1.0


def _setup_logging():
    """Detailed logs, unless "debug_log" (상세 로그) is off in the saved settings: then warnings/errors only."""
    debug = True
    try:
        with open(CONF_PATH) as f:
            debug = bool(json.load(f).get("debug_log", True))
    except Exception:
        pass
    logging.basicConfig(level=logging.INFO if debug else logging.WARNING,
                        format="%(levelname)s: %(message)s", stream=sys.stdout)
    logger.setLevel(logging.INFO if debug else logging.WARNING)


def service_main():
    _setup_logging()
    try:
        os.remove(HANDOFF)
    except FileNotFoundError:
        pass
    asyncio.run(_service())


async def _service():
    from . import hw
    from .controller import FanController, _sanitize_settings

    try:
        with open(CONF_PATH) as f:
            conf = _sanitize_settings(json.load(f))
    except Exception as e:
        logger.error("Could not read %s: %s", CONF_PATH, e)
        return
    from .controller import resolve
    if resolve(conf, None, hw.on_ac())[1]["mode"] == "disabled":
        logger.info("Mode is disabled, leaving fan to EC")
        return

    # 1) As soon as the fan hwmon exists, take control and apply the boot speed.
    t0 = time.monotonic()
    fans = []
    while not fans:
        fans = hw.find_fans()
        if fans:
            break
        if time.monotonic() - t0 > WAIT_HW_T:
            logger.error("Fan driver (gpdfan) not found, giving up")
            return
        await asyncio.sleep(0.2)
    boot_pwm = min(255, max(0, int(conf["boot_pwm"] / 100 * 255)))
    for f in fans:
        hw.write(f.enable, 1)   # gpd-tdp-fan sets 255 here...
        hw.write(f.pwm, boot_pwm)  # ...so override immediately
    logger.info("Fan driver ready after %.1fs, boot speed %d%% applied (%.1fs since kernel start)",
                time.monotonic() - t0, conf["boot_pwm"], _uptime())

    # 2) Wait for temperature sensors. If they never show up, hand the fan back to the EC.
    t1 = time.monotonic()
    while True:
        info, err = hw.get_fan_info()
        if info:
            break
        if time.monotonic() - t1 > BOOT_HOLD_MAX_T:
            logger.error("Temperature sensors not ready after %.0fs, returning fan to EC: %s", BOOT_HOLD_MAX_T, err)
            for f in fans:
                hw.write(f.enable, 0 if f.legacy else 2)
            return
        await asyncio.sleep(0.2)
    logger.info("Sensors ready after %.1fs", time.monotonic() - t1)

    fan = FanController(CONF_PATH)

    loop = asyncio.get_running_loop()
    task = loop.create_task(fan.run())
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    logger.info("Applying saved fan mode '%s' until the Decky plugin takes over", fan.cfg["mode"])
    await stop.wait()
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

    if os.path.exists(HANDOFF):
        logger.info("Handed over to Decky plugin, keeping manual fan state")
        try:
            os.remove(HANDOFF)
        except OSError:
            pass
    else:
        fan.release()  # stopped by user/shutdown: give the fan back to the EC


def _system_stopping() -> bool:
    r = _run("systemctl", "is-system-running")
    return r.stdout.strip() == "stopping"


REBOOT_TARGETS = ("reboot.target", "kexec.target", "soft-reboot.target")


def _is_reboot() -> bool:
    """True if the pending shutdown is a reboot (EC state survives only that)."""
    r = _run("systemctl", "list-jobs", "--no-legend", "--plain")
    return any(t in r.stdout for t in REBOOT_TARGETS)


def shutdown_main():
    """ExecStop of gpd-tdp-fan-shutdown.service: leave the EC in manual mode."""
    _setup_logging()
    from . import hw
    from .controller import _sanitize_settings

    if not _system_stopping():
        # Stopped manually / by toggling the option off: do nothing.
        logger.info("Not a system shutdown, leaving fan untouched")
        return
    if not _is_reboot():
        # Power-off resets the EC anyway; leave it in automatic mode.
        logger.info("Power-off (not reboot): leaving fan to EC")
        return
    try:
        with open(CONF_PATH) as f:
            conf = _sanitize_settings(json.load(f))
    except Exception as e:
        logger.error("Could not read %s: %s", CONF_PATH, e)
        return
    from .controller import resolve
    if not conf["keep_on_shutdown"] or resolve(conf, None, hw.on_ac())[1]["mode"] == "disabled":
        return
    fans = hw.find_fans()
    if not fans:
        logger.error("Fan driver not found at shutdown")
        return
    pct = max(SD_MIN_PWM, conf["shutdown_pwm"])
    pwm = min(255, int(pct / 100 * 255))
    for f in fans:
        hw.write(f.enable, 1)
        hw.write(f.pwm, pwm)
    logger.info("Reboot: fan left in manual mode at %d%% for the next boot", pct)


def watchdog_check() -> bool:
    """One watchdog pass (see watchdog.py). Returns True if it had to intervene."""
    from . import hw, watchdog
    watchdog.HEARTBEAT = hw.HEARTBEAT
    watchdog.HWMON_DIR = hw.HWMON_DIR
    watchdog.TIMEOUT = WD_TIMEOUT
    return watchdog.check()
