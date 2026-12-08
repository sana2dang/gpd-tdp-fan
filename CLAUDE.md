# GPD TDP Fan – guide for Claude Code

Decky Loader plugin for the **GPD Win Mini** (tested: 8840U 2025, DMI `G1617-02-L`) on **SteamOS 3.9+** (main target, kernel 7.x) and **Bazzite 44+**.
It controls the fan (Handheld Daemon algorithm), sets TDP by talking to the AMD SMU directly (no ryzenadj), applies CPU/GPU performance settings, adds rows to the Steam performance overlay, provides a controller hotkey for TDP ±1 W, and updates itself from GitHub releases.

- Repo: https://github.com/sana2dang/gpd-tdp-fan (owner: sana2dang, personal account)
- License: LGPL-3.0-only (see NOTICE / README for the per-component origin)

## Working with the owner
- **Answer in Korean.** The plugin UI, README, release notes and toasts are Korean.
- Every document gets **both `.md` and `.html`** (README.md + README.html are kept in sync by hand; there is no generator).
- The owner tests on the real device and reports back. You cannot run anything on the device: for diagnostics, give exact commands, e.g.
  `journalctl -u plugin_loader -b --no-pager | grep -i gpd | tail -50`
  Detailed (INFO) logs are on by default; if the user turned off 설정 → 문제 해결 → **상세 로그** (`debug_log`), only warnings/errors are logged, so ask them to turn it back on first. All plugin code logs through the `gpd_tdp_fan` logger (`log` in `main.py`), whose level follows that setting (`controller.apply_log_level`, `early._setup_logging`).
- Use git identity `sana2dang <sana2dang@users.noreply.github.com>` in this repo (the PC also has a company GitHub account; never use it here).

## Layout
| Path | Role |
|---|---|
| `main.py` | Decky entry: `class Plugin` with every frontend-callable method, background tasks (controller loop, hotkey listener, update check). |
| `py_modules/gpd_tdp_fan/controller.py` | Core: settings/profiles, fan loop, TDP/perf ticks, overlay tick, status(). `DEFAULT_SETTINGS`, `BOOL_OPTIONS`, `OPTION_RANGES`, `CHOICE_OPTIONS`, `HOTKEY_KEYS` drive `set_option` + `get_settings()["options"]`. |
| `alg.py` | Fan curve maths, copied **verbatim** from Handheld Daemon (LGPL-2.1+). Do not edit. |
| `hw.py` | hwmon discovery (`gpdfan` kernel driver), PWM writes, temps, AC state, HHD detection, heartbeat file. |
| `smu.py` | RyzenAdj port: SMU mailbox via PCI config space (00:00.0, 0xB8/0xBC). Phoenix/Hawk Point/Strix tables. |
| `tdp.py` | TDP apply (built-in SMU first, ryzenadj fallback), CPU boost, SoC/battery power, amd_pmf info. |
| `perf.py` | CPU EPP/governor, SMT, GPU clock (amdgpu `pp_od_clk_voltage`); remembers originals and restores on "keep". |
| `overlay.py` | MangoHud `presets.conf` management + `/run/gpd-tdp-fan/ov-*` text files; live reload of mangoapp. |
| `hotkey.py` | evdev reader for the physical gamepad, combo detection, key-capture for the settings popup. |
| `updater.py` | GitHub release check / changelog / verified download + folder swap + Decky restart. |
| `early.py`, `watchdog.py` | systemd helper units (early-boot fan, reboot keep-state, watchdog) installed into `/etc/systemd/system`, payload in `/var/lib/gpd-tdp-fan`. |
| `src/index.tsx` | Whole UI (tabs TDP / 팬 / 설정, summary card, modals). `src/charts.tsx`: SVG graphs. |
| `tests/` | Simulation tests (no hardware). `tests/run_all.py`. |
| `scripts/make_release_zip.py` | Builds + verifies the release zip. |
| `scripts/make_screenshots.py` | Regenerates the README example screens `docs/screenshot-*.png` (HTML mock-ups rendered by headless Chrome/Edge; Windows OK). Update its mock-ups when the UI changes. |

## Build / test / release
```bash
pnpm install                 # once
pnpm run build               # -> dist/index.js (gitignored; must be in the release zip)
python3 tests/run_all.py     # Linux/WSL only; ~2 min. Filter: python3 tests/run_all.py overlay
python3 scripts/make_release_zip.py   # -> out/gpd-tdp-fan-v<version>.zip, verified like the device does
```
`npx tsc --noEmit -p .` for type checks (only errors under `src/` matter).

**Release checklist** (the self-updater depends on every point):
1. Bump `version` in `package.json` (the plugin reads it as `DECKY_PLUGIN_VERSION`).
2. Update README.md **and** README.html for user-visible changes.
3. `pnpm run build`, `python3 tests/run_all.py`, `python3 scripts/make_release_zip.py`.
4. Commit, push `main`.
5. GitHub release: tag **`v<version>`** exactly matching package.json, asset **`gpd-tdp-fan-v<version>.zip`** (name must start with `gpd-tdp-fan`), Korean release notes, **not** a pre-release.

The device rejects a zip whose `package.json` version ≠ tag, whose `plugin.json` name ≠ `GPD TDP Fan`, that lacks `main.py`/`dist/index.js`, has more than one top folder, or contains `..` paths.

## Compatibility rules (things that must not break)
- **The update is performed by the *installed* version's code.** Changes to the update UI/flow only show up from the *next* update. Never change: repo name, asset naming, `plugin.json` `name`, the GitHub API URLs in `updater.py`, or the settings folder.
- **Settings must stay backward compatible.** New keys go into `DEFAULT_SETTINGS`; `_sanitize_settings` must accept older files (unknown/invalid values fall back to defaults). Removing an option = drop it from the defaults and let sanitize ignore it.
- Old plugin generations (`gpd-fan`, `hhd-fan`) are migrated in `Plugin._migration` and `early.remove_legacy()`; keep that code.

## Platform facts learned the hard way
- `plugin.json` flags must be `["root"]` (`"_root"` silently disables root → EPERM on `pwm1_enable`).
- gpd-fan hwmon: `pwm1_enable` 1 = manual, 2 = EC auto; writing 1 resets PWM to 255 (write PWM right after).
- SteamOS: `/usr` read-only (helpers go to `/var/lib`), `/dev/mem` blocked (ryzenadj `-i` fails, writes work). The built-in SMU path does not need ryzenadj.
- Decky's bundled Python sets `LD_LIBRARY_PATH` etc.: **strip them** before running system binaries (`systemctl`, `ryzenadj`) – see `updater.restart_decky`, `tdp.apply_tdp`.
- Decky's Python may lack CA certs: `updater.ssl_context()` loads the system bundle. Never disable verification.
- amd_pmf/firmware rewrites power limits on charger plug/unplug → TDP is re-applied in a burst (`AC_BURST`) and every `tdp_interval` s.
- Restarting Decky from inside the plugin: `systemctl --no-block restart plugin_loader.service`, delayed 2 s so the UI can show "restarting".

### Overlay (MangoHud / mangoapp)
- Steam writes `/tmp/mangohud.XXXX` (env `MANGOHUD_CONFIGFILE` of `mangoapp`); levels come from presets. We redefine levels in `~/.config/MangoHud/presets.conf` between `# >>> gpd-tdp-fan` / `# <<< gpd-tdp-fan` markers and never touch levels the user defined.
- `exec=` only works with `legacy_layout=0`. Built-in levels 3/4 are legacy → level 3 is written out explicitly. Level 1 is `fps_only` (window sized to digits) → redefined as a minimal horizontal bar. Level 2 = `inherit` + our item.
- mangoapp only re-reads presets when its config file changes: `overlay.poke_mangoapp()` rewrites the same bytes (inotify IN_MODIFY).
- Default font is **Unispace (monospace)**: values are padded with spaces to fixed widths so the overlay does not resize. No Hangul glyphs → overlay text is ASCII (+ `°`). Icons are ForkAwesome U+F000–F35F (merged into every MangoHud font); there is no fan icon (snowflake used).
- `custom_text`/`exec` use the small font (55 %); `no_small_font=1` enlarges (works on all versions; `font_size_secondary` only ≥ 0.8.2).
- The exec output is not trimmed by MangoHud; only the last line is used.

### Controller hotkey
- Physical pad = xpad `Microsoft X-Box 360 pad` (USB). `... pad 0` and other `/devices/virtual/` devices are Steam Input virtual pads → skipped to avoid double counting.
- xpad reports **L2/R2 as axes** `ABS_Z`/`ABS_RZ` (0–255, press ≥ 60 %, release ≤ 40 %) and the **D-pad as a hat** `ABS_HAT0X/Y`; `BTN_DPAD_*` is also handled for other pads.
- Input is read without grabbing: games also receive the buttons. Back buttons L4/R4 are keyboard keys from the firmware (not usable in combos).
- Default combo: hold L2+R2, D-pad → +1 W, ← −1 W; hold = auto-repeat.

### UI (Decky / Steam QAM)
- Read-only blocks must be focusable (`Field focusable`, `Focusable onActivate`) or the controller cannot scroll to them.
- Inline backgrounds hide Steam's focus ring → use `SelButton` / `useFocusRing` for selected buttons.
- L1/R1 switch tabs via `Focusable onButtonDown` (`GamepadButton.BUMPER_LEFT/RIGHT`).
- Rollup output must have only a default export from `src/index.tsx`.

## Tests
- Scripts, not pytest: each `test_*.py` prints `FAIL: ...` on failure and exits non-zero; `smoke_*.py` only print a scenario (check the output when you touch early-boot/shutdown services).
- Hardware is faked (temp sysfs trees, `tests/fake_smu.py`, fake GitHub opener, FIFOs for evdev). Add a test next to any behaviour change.
- `test_controller.py` has timing-based cases; if it flakes once under load, re-run before debugging.
