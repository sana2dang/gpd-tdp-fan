"""Tests for the "상세 로그" (debug_log) option: on by default; off = warnings/errors only."""
import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
ROOT = _os.path.dirname(HERE)
import io
import json
import logging
import os
import sys
import tempfile

sys.path.insert(0, _os.path.join(ROOT, "py_modules"))
from gpd_tdp_fan import controller as ctl, early  # noqa: E402

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
    else:
        failed += 1
        print("FAIL:", name)


# Capture what the plugin logger would write to Decky's log file.
buf = io.StringIO()
h = logging.StreamHandler(buf)
ctl.logger.handlers = [h]
ctl.logger.propagate = False


def lines():
    out = buf.getvalue()
    buf.seek(0)
    buf.truncate()
    return out


with tempfile.TemporaryDirectory() as d:
    sp = os.path.join(d, "s.json")

    # defaults
    check("default on", ctl.DEFAULT_SETTINGS["debug_log"] is True)
    check("bool option", "debug_log" in ctl.BOOL_OPTIONS)

    fc = ctl.FanController(sp, manage_tdp=False, home=d)
    check("level info by default", ctl.logger.level == logging.INFO)
    check("in options", fc.get_settings()["options"]["debug_log"] is True)
    lines()
    fc.set_game(570, "Dota 2")
    check("info shown by default", "Running game" in lines())

    fc.set_option("debug_log", False)
    check("level warning when off", ctl.logger.level == logging.WARNING)
    fc.set_game(0)
    check("info hidden when off", "Running game" not in lines())
    ctl.logger.error("boom")
    check("errors still logged", "boom" in lines())
    check("saved", json.load(open(sp))["debug_log"] is False)

    # reload keeps the user's choice
    ctl.FanController(sp, manage_tdp=False, home=d)
    check("reload keeps off", ctl.logger.level == logging.WARNING)

    fc.set_option("debug_log", True)
    check("on again", ctl.logger.level == logging.INFO)

    # old settings file (v0.9.3 and earlier) without the key -> on, like before
    fc.set_option("debug_log", False)
    json.dump({"default": {"mode": "fixed", "fixed": 50}}, open(sp, "w"))
    old = ctl.FanController(sp, manage_tdp=False, home=d)
    check("old file -> on", old.settings["debug_log"] is True and ctl.logger.level == logging.INFO)
    json.dump({"debug_log": "yes please"}, open(sp, "w"))
    bad = ctl.FanController(sp, manage_tdp=False, home=d)
    check("bad value -> bool", isinstance(bad.settings["debug_log"], bool))

    # early-boot / shutdown services read the same key from their copy of the settings
    early.CONF_PATH = os.path.join(d, "conf.json")
    root = logging.getLogger()
    for hd in list(root.handlers):
        root.removeHandler(hd)
    early._setup_logging()
    check("early: no conf -> info", early.logger.level == logging.INFO)
    json.dump({"default": {}}, open(early.CONF_PATH, "w"))
    early._setup_logging()
    check("early: old conf -> info", early.logger.level == logging.INFO)
    json.dump({"debug_log": False}, open(early.CONF_PATH, "w"))
    early._setup_logging()
    check("early: off -> warning", early.logger.level == logging.WARNING)
    open(early.CONF_PATH, "w").write("{broken")
    early._setup_logging()
    check("early: broken conf -> info", early.logger.level == logging.INFO)

print(f"{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
