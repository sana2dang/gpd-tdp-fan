import asyncio
import logging
import os
import shutil

import decky

from gpd_tdp_fan import controller as ctl
from gpd_tdp_fan import early
from gpd_tdp_fan import hotkey
from gpd_tdp_fan import updater

ctl.logger.handlers = decky.logger.handlers
ctl.logger.setLevel(logging.INFO)
ctl.logger.propagate = False  # avoid duplicate log lines

SERVICE_OPTIONS = ("early_boot", "keep_on_shutdown", "watchdog")


def _on_save(settings: dict):
    # Keep the helper services' copy of the settings in sync.
    if any(settings.get(k) for k in SERVICE_OPTIONS):
        early.write_conf(settings)


class Plugin:
    fan: "ctl.FanController" = None
    task: "asyncio.Task" = None
    hk: "hotkey.HotkeyListener" = None
    hk_task: "asyncio.Task" = None
    upd_task: "asyncio.Task" = None
    update: dict = {}
    update_notified: str = ""
    updating: bool = False
    stage: dict = {}
    just_updated: str = ""     # previous version when this start follows an update
    RESTART_DELAY = 2.0        # s: let the UI show "restarting" before Decky goes away
    early_error: str = None
    legacy_plugin: list = []

    async def _migration(self):
        # Carry over settings from older builds ("GPD Fan" / "HHD Fan").
        new = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "settings.json")
        base = os.path.dirname(decky.DECKY_PLUGIN_SETTINGS_DIR)
        for old_dir in ("gpd-fan", "GPD Fan", "hhd-fan", "HHD Fan"):
            old = os.path.join(base, old_dir, "settings.json")
            if not os.path.exists(new) and os.path.exists(old):
                os.makedirs(decky.DECKY_PLUGIN_SETTINGS_DIR, exist_ok=True)
                shutil.copy2(old, new)
                decky.logger.info("Migrated settings from %s", old)
                break

    async def _main(self):
        path = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "settings.json")
        Plugin.fan = ctl.FanController(
            path, on_save=_on_save, manage_tdp=True,
            runtime_dir=decky.DECKY_PLUGIN_RUNTIME_DIR, home=decky.DECKY_USER_HOME,
        )
        if Plugin.fan.hhd:
            decky.logger.info("Handheld Daemon is running (fan mode: %s)", Plugin.fan.hhd_mode)

        try:
            early.remove_legacy()
        except Exception as e:
            decky.logger.error("Legacy cleanup failed: %s", e)
        Plugin.legacy_plugin = [
            name for d, name in (("gpd-fan", "GPD Fan"), ("hhd-fan", "HHD Fan"))
            if os.path.isdir(os.path.join(decky.DECKY_HOME, "plugins", d))
        ]
        if Plugin.legacy_plugin:
            decky.logger.warning("Older plugin(s) still installed: %s; uninstall them.", Plugin.legacy_plugin)

        # Sync helper services (also refreshes their files after plugin updates)
        try:
            early.sync(Plugin.fan.settings)
        except Exception as e:
            Plugin.early_error = str(e)
            decky.logger.error("Service sync failed: %s", e)

        # Take over from the early-boot service without dropping to EC/full speed
        try:
            early.handoff()
        except Exception as e:
            decky.logger.error("Handoff failed: %s", e)

        Plugin.task = asyncio.get_event_loop().create_task(Plugin.fan.run())

        # Controller combo -> TDP +/-
        def hk_cfg():
            st = Plugin.fan.settings
            return st.get("hotkey", False), st.get("hotkey_mods"), st.get("hotkey_inc"), st.get("hotkey_dec")

        def hk_step(delta):
            try:
                res = Plugin.fan.tdp_step(delta)
            except Exception as e:
                decky.logger.error("Hotkey TDP step failed: %s", e)
                return
            decky.logger.info("Hotkey: TDP %+d -> %dW (%s)", delta, res["watts"], res["scope"])
            if Plugin.fan.settings.get("hotkey_toast", True):
                res["toast_ms"] = Plugin.fan.settings.get("hotkey_toast_ds", 10) * 100
                asyncio.get_event_loop().create_task(decky.emit("tdp_hotkey", res))

        Plugin.hk = hotkey.HotkeyListener(hk_cfg, hk_step)
        Plugin.hk_task = asyncio.get_event_loop().create_task(Plugin.hk.run())
        Plugin.upd_task = asyncio.get_event_loop().create_task(Plugin._update_loop())
        Plugin._note_version()
        decky.logger.info("GPD TDP Fan plugin started")

    async def _unload(self):
        if Plugin.upd_task:
            Plugin.upd_task.cancel()
        if Plugin.hk_task:
            Plugin.hk_task.cancel()
            try:
                await Plugin.hk_task
            except (asyncio.CancelledError, Exception):
                pass
        if Plugin.task:
            Plugin.task.cancel()
            try:
                await Plugin.task
            except (asyncio.CancelledError, Exception):
                pass
        if Plugin.fan:
            Plugin.fan.release()
            Plugin.fan.restore_perf()
            Plugin.fan.overlay_stop()
            try:
                Plugin.fan._save_now()
            except Exception:
                pass
        decky.logger.info("GPD TDP Fan plugin unloaded")

    async def _uninstall(self):
        if Plugin.fan:
            Plugin.fan.release()
            Plugin.fan.restore_perf()
        try:
            from gpd_tdp_fan import overlay as overlay_mod
            overlay_mod.StatusWriter().clear()
            overlay_mod.sync(decky.DECKY_USER_HOME, [])
        except Exception as e:
            decky.logger.error("Overlay removal failed: %s", e)
        try:
            early.uninstall()
        except Exception as e:
            decky.logger.error("Service removal failed: %s", e)

    # ---- state ----
    async def get_settings(self):
        return Plugin.fan.get_settings()

    async def get_status(self):
        s = Plugin.fan.status()
        s["early_installed"] = early.installed()
        s["shutdown_installed"] = early.shutdown_installed()
        s["watchdog_installed"] = early.watchdog_installed()
        s["early_error"] = Plugin.early_error
        s["legacy_plugin"] = Plugin.legacy_plugin
        s["hotkey"] = {
            "devices": Plugin.hk.device_names if Plugin.hk else [],
            "error": Plugin.hk.error if Plugin.hk else None,
        }
        return s

    async def get_history(self):
        return Plugin.fan.get_history()

    # ---- active profile ----
    async def set_mode(self, mode: str):
        Plugin.fan.set_mode(mode)
        return Plugin.fan.get_settings()

    async def set_point(self, curve: str, temp: int, speed: int):
        Plugin.fan.set_point(curve, temp, speed)

    async def reset_curve(self, curve: str):
        Plugin.fan.reset_curve(curve)
        return Plugin.fan.get_settings()

    async def apply_preset(self, curve: str, preset: str):
        Plugin.fan.apply_preset(curve, preset)
        return Plugin.fan.get_settings()

    async def set_fixed(self, speed: int):
        Plugin.fan.set_fixed(speed)

    async def set_rpm(self, rpm: int):
        Plugin.fan.set_rpm(rpm)

    async def set_response(self, response: str):
        Plugin.fan.set_response(response)
        return Plugin.fan.get_settings()

    async def set_tdp(self, key: str, value):
        Plugin.fan.set_tdp(key, value)
        return Plugin.fan.get_settings()

    async def set_perf(self, key: str, value):
        Plugin.fan.set_perf(key, value)
        return Plugin.fan.get_settings()

    async def clear_stall(self):
        Plugin.fan.clear_stall()

    # ---- profiles ----
    async def set_game(self, appid, name: str = ""):
        Plugin.fan.set_game(appid, name)
        return Plugin.fan.get_settings()

    async def set_game_profile(self, enabled: bool):
        Plugin.fan.set_game_profile(enabled)
        return Plugin.fan.get_settings()

    async def delete_game_profile(self, appid: str):
        Plugin.fan.delete_game_profile(appid)
        return Plugin.fan.get_settings()

    async def set_ac_profile(self, enabled: bool):
        Plugin.fan.set_ac_profile(enabled)
        return Plugin.fan.get_settings()

    # ---- self-update (GitHub releases) ----
    UPDATE_FIRST_DELAY = 60          # s after start (network may still be coming up)
    UPDATE_INTERVAL = 6 * 3600

    @staticmethod
    def _version() -> str:
        return getattr(decky, "DECKY_PLUGIN_VERSION", "") or "0"

    @staticmethod
    async def _do_check() -> dict:
        res = await asyncio.get_event_loop().run_in_executor(None, updater.check, Plugin._version())
        Plugin.update = res
        if res.get("error"):
            decky.logger.info("Update check: %s", res["error"])
        elif res.get("available"):
            decky.logger.info("Update available: %s -> %s", res["current"], res["latest"])
        return res

    @staticmethod
    async def _update_loop():
        await asyncio.sleep(Plugin.UPDATE_FIRST_DELAY)
        while True:
            if Plugin.fan and Plugin.fan.settings.get("update_check", True):
                try:
                    res = await Plugin._do_check()
                    if res.get("available") and Plugin.update_notified != res["latest"]:
                        Plugin.update_notified = res["latest"]
                        await decky.emit("update_available", {"current": res["current"], "latest": res["latest"]})
                except Exception as e:
                    decky.logger.error("Update check failed: %s", e)
            await asyncio.sleep(Plugin.UPDATE_INTERVAL)

    @staticmethod
    def _note_version():
        """Remember the running version; flag when it differs from the last run (= just updated)."""
        path = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "last_version")
        cur = Plugin._version()
        try:
            with open(path) as f:
                prev = f.read().strip()
        except OSError:
            prev = ""
        if prev and prev != cur and updater.newer(cur, prev):
            Plugin.just_updated = prev
            decky.logger.info("Updated %s -> %s", prev, cur)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(cur)
        except OSError:
            pass

    @staticmethod
    def _update_view() -> dict:
        u = dict(Plugin.update or {})
        u.pop("info", None)
        u.setdefault("current", Plugin._version())
        u["updating"] = Plugin.updating
        u["stage"] = dict(Plugin.stage)
        u["just_updated_from"] = Plugin.just_updated
        u["repo"] = updater.REPO
        return u

    async def ack_updated(self):
        Plugin.just_updated = ""

    async def get_update(self):
        return Plugin._update_view()

    async def check_update(self):
        try:
            await Plugin._do_check()
        except Exception as e:
            Plugin.update = {"current": Plugin._version(), "error": str(e), "available": False}
        return Plugin._update_view()

    async def install_update(self):
        info = (Plugin.update or {}).get("info")
        if not (Plugin.update or {}).get("available") or not info:
            return {"ok": False, "error": "설치할 새 버전이 없습니다"}
        if Plugin.updating:
            return {"ok": False, "error": "이미 업데이트 중입니다"}
        Plugin.updating = True
        Plugin.stage = {"stage": "download", "done": 0, "total": 0, "version": info["version"]}
        decky.logger.info("Updating %s -> %s", Plugin._version(), info["version"])

        def progress(stage, done, total):
            Plugin.stage = {"stage": stage, "done": done, "total": total, "version": info["version"]}

        try:
            res = await asyncio.get_event_loop().run_in_executor(
                None, lambda: updater.install(info, decky.DECKY_PLUGIN_DIR, restart=False, progress=progress))
        finally:
            Plugin.updating = False
        if res["ok"]:
            decky.logger.info("Update installed, restarting Decky in %.0fs", Plugin.RESTART_DELAY)
            Plugin.stage = {"stage": "restart", "done": 0, "total": 0, "version": info["version"]}
            asyncio.get_event_loop().call_later(Plugin.RESTART_DELAY, updater.restart_decky)
        else:
            decky.logger.error("Update failed: %s", res["error"])
            Plugin.stage = {"stage": "error", "error": res["error"], "version": info["version"]}
        return res

    async def set_overlay_order(self, order):
        Plugin.fan.set_overlay_order(order)
        return Plugin.fan.get_settings()

    # ---- controller hotkey ----
    async def set_hotkey(self, mods, inc, dec):
        try:
            Plugin.fan.set_hotkey(mods, inc, dec)
            return {"ok": True, "error": None, "settings": Plugin.fan.get_settings()}
        except ValueError as e:
            return {"ok": False, "error": str(e), "settings": Plugin.fan.get_settings()}

    async def reset_hotkey(self):
        Plugin.fan.reset_hotkey()
        return Plugin.fan.get_settings()

    async def hotkey_capture_start(self, kind: str):
        if Plugin.hk:
            Plugin.hk.capture_start(kind)

    async def hotkey_capture_poll(self):
        return Plugin.hk.capture_poll() if Plugin.hk else {"active": False}

    async def hotkey_capture_stop(self):
        if Plugin.hk:
            Plugin.hk.capture_stop()

    # ---- options ----
    async def set_option(self, key: str, value):
        prev = Plugin.fan.settings.get(key)
        Plugin.fan.set_option(key, value)
        if key in SERVICE_OPTIONS:
            try:
                early.sync(Plugin.fan.settings)
                Plugin.early_error = None
            except Exception as e:
                Plugin.early_error = str(e)
                decky.logger.error("Service sync failed (%s=%s): %s", key, value, e)
                Plugin.fan.set_option(key, prev)
                try:
                    early.sync(Plugin.fan.settings)
                except Exception:
                    pass
        return Plugin.fan.get_settings()
