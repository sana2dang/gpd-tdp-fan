import {
  ButtonItem,
  DialogButton,
  DropdownItem,
  Field,
  Focusable,
  ModalRoot,
  ConfirmModal,
  GamepadButton,
  PanelSection,
  PanelSectionRow,
  Router,
  SliderField,
  ToggleField,
  showModal,
  staticClasses,
} from "@decky/ui";
import { addEventListener, callable, definePlugin, removeEventListener, toaster } from "@decky/api";
import { useEffect, useRef, useState } from "react";
// Font Awesome Free "fan" icon (CC BY 4.0, https://fontawesome.com/license/free) via react-icons (MIT)
import { FaFan } from "react-icons/fa";
import { CurveGraph, HistoryGraph, PowerGraph, Point, Response, Sample, C_FAN, C_POWER, C_TEMP } from "./charts";

// ---------------- types ----------------

type Mode = "disabled" | "manual_edge" | "manual_junction" | "fixed" | "rpm";
type CurveName = "manual_edge" | "manual_junction";
type Scope = "default" | "ac" | "game";
type Tab = "fan" | "tdp" | "settings";
interface TdpConfig { enabled: boolean; watts: number; cpu_boost: boolean }
type CpuProfile = "keep" | "power" | "balance_power" | "balance_performance" | "performance";
type GpuMode = "keep" | "auto" | "low" | "high" | "range" | "fixed";
interface PerfConfig { cpu: CpuProfile; smt: "keep" | "on" | "off"; gpu: GpuMode; gpu_min: number; gpu_max: number; gpu_fixed: number }
interface PerfStatus { cpu_profiles: CpuProfile[]; smt: boolean; gpu: boolean; gpu_range: [number, number] | null; errors: string[]; gpu_clock: number | null }
interface Config {
  mode: Mode;
  fixed: number;
  rpm: number;
  response: Response;
  tdp: TdpConfig;
  perf: PerfConfig;
  curves: Record<CurveName, Point[]>;
}
interface Options {
  failsafe: boolean;
  failsafe_temp: number;
  stall_check: boolean;
  watchdog: boolean;
  early_boot: boolean;
  boot_pwm: number;
  keep_on_shutdown: boolean;
  shutdown_pwm: number;
  tdp_max: number;
  tdp_interval: number;
  overlay: boolean;
  overlay_lv1: boolean;
  overlay_lv2: boolean;
  overlay_lv3: boolean;
  overlay_large: boolean;
  overlay_icons: boolean;
  hotkey: boolean;
  hotkey_mods: string[];
  hotkey_inc: string;
  hotkey_dec: string;
  hotkey_toast: boolean;
  hotkey_toast_ds: number;
  update_check: boolean;
  debug_log: boolean;
  ov_tdp: boolean;
  ov_soc: boolean;
  ov_fan: boolean;
  ov_temp: boolean;
  ov_time: boolean;
  ov_bat: boolean;
  ov_rem: boolean;
  ov_pwr: boolean;
  ov_net: boolean;
  ov_order: string[];
}
interface Settings {
  scope: Scope;
  game: { appid: string; name: string | null } | null;
  has_game_profile: boolean;
  has_ac_profile: boolean;
  on_ac: boolean;
  config: Config;
  options: Options;
  game_profiles: { appid: string; name: string }[];
}
interface TdpStatus {
  managed: boolean;
  enabled: boolean;
  watts: number;
  applied: number | null;
  error: string | null;
  ryzenadj: string | null;
  builtin: boolean;
  family: string | null;
  method: "builtin" | "ryzenadj" | "none" | null;
  soc_w: number | null;
  soc_avg: number | null;
  bat_w: number | null;
  cpu_boost_supported: boolean;
  cpu_boost: boolean | null;
  sdtdp_installed: boolean;
  sdtdp_conflict: boolean;
  max: number;
  min: number;
  interval: number;
  pmf: { loaded: boolean; platform_profile: string | null };
}
interface Status {
  available: boolean;
  error: string | null;
  is_root: boolean;
  hhd_running: boolean;
  hhd_fan_mode: string | null;
  hhd_conflict: boolean;
  mode: Mode;
  scope: Scope;
  game_name: string | null;
  on_ac: boolean;
  controlling: boolean;
  last_error: string | null;
  failsafe_active: boolean;
  stalled: boolean;
  overlay?: { enabled: boolean; levels: number[]; skipped: number[]; error: string | null; net?: "wifi" | "eth" | null };
  hotkey?: { devices: string[]; error: string | null };
  tdp: TdpStatus;
  perf?: PerfStatus;
  t_edge?: number | null;
  t_junction?: number | null;
  rpm?: (number | null)[];
  has_junction?: boolean;
  has_rpm?: boolean;
  v_curr?: number;
  v_target?: number;
  t_target?: number | null;
  in_setpoint?: boolean;
  early_error?: string | null;
  legacy_plugin?: string[];
}

// ---------------- backend ----------------

const getSettings = callable<[], Settings>("get_settings");
const getStatus = callable<[], Status>("get_status");
const getHistory = callable<[], Sample[]>("get_history");
const setMode = callable<[mode: Mode], Settings>("set_mode");
const setPoint = callable<[curve: CurveName, temp: number, speed: number], void>("set_point");
const resetCurve = callable<[curve: CurveName], Settings>("reset_curve");
const applyPreset = callable<[curve: CurveName, preset: string], Settings>("apply_preset");
const setFixed = callable<[speed: number], void>("set_fixed");
const setRpm = callable<[rpm: number], void>("set_rpm");
const setResponse = callable<[response: Response], Settings>("set_response");
const setTdp = callable<[key: keyof TdpConfig, value: boolean | number], Settings>("set_tdp");
const setPerf = callable<[key: keyof PerfConfig, value: string | number], Settings>("set_perf");
const clearStall = callable<[], void>("clear_stall");
const setGame = callable<[appid: number, name: string], Settings>("set_game");
const setGameProfile = callable<[enabled: boolean], Settings>("set_game_profile");
const deleteGameProfile = callable<[appid: string], Settings>("delete_game_profile");
const setAcProfile = callable<[enabled: boolean], Settings>("set_ac_profile");
type CaptureKind = "mods" | "inc" | "dec";
interface CapturePoll { active: boolean; kind?: CaptureKind; held?: string[]; progress?: number; hint?: string | null; result?: string[] | null; timeout?: boolean; devices?: number }
const setHotkey = callable<[mods: string[], inc: string, dec: string], { ok: boolean; error: string | null; settings: Settings }>("set_hotkey");
const resetHotkey = callable<[], Settings>("reset_hotkey");
const captureStart = callable<[kind: CaptureKind], void>("hotkey_capture_start");
const capturePoll = callable<[], CapturePoll>("hotkey_capture_poll");
const captureStop = callable<[], void>("hotkey_capture_stop");
interface ChangeEntry { version: string; notes: string; published: string; url: string }
interface UpdateInfo { current: string; latest?: string | null; available?: boolean; notes?: string; html_url?: string; error?: string | null; checked_at?: number; updating?: boolean; repo?: string; changelog?: ChangeEntry[]; current_notes?: ChangeEntry | null;
  stage?: { stage?: string; done?: number; total?: number; version?: string; error?: string }; just_updated_from?: string }
const getUpdate = callable<[], UpdateInfo>("get_update");
const checkUpdate = callable<[], UpdateInfo>("check_update");
const installUpdate = callable<[], { ok: boolean; error: string | null; version?: string }>("install_update");
const setOverlayOrder = callable<[order: string[]], Settings>("set_overlay_order");
const ackUpdated = callable<[], void>("ack_updated");
const setOption = callable<[key: keyof Options, value: boolean | number | string], Settings>("set_option");

// ---------------- labels ----------------

const MODE_LABELS: Record<Mode, string> = {
  disabled: "사용 안 함 (EC 자동)",
  manual_edge: "수동 커브 (표면 온도, 부드럽게)",
  manual_junction: "수동 커브 (코어 온도, 빠르게)",
  fixed: "고정 속도",
  rpm: "목표 RPM 유지",
};
const MODE_SHORT: Record<Mode, string> = {
  disabled: "EC 자동",
  manual_edge: "커브(표면)",
  manual_junction: "커브(코어)",
  fixed: "고정",
  rpm: "RPM 유지",
};
const MODE_HINTS: Record<Mode, string> = {
  disabled: "기기 펌웨어(EC)가 팬 속도를 자동으로 조절합니다.",
  manual_edge: "칩 표면 온도(Edge) 기준. 반응이 느린 대신 부드럽습니다.",
  manual_junction: "칩 내부 최고 온도(Tctl) 기준. 반응이 빨라 스로틀링을 막는 데 좋습니다.",
  fixed: "온도와 관계없이 설정한 속도로 고정합니다.",
  rpm: "실제 회전수를 측정하며 목표 RPM이 되도록 자동 보정합니다.",
};
const RESPONSE_LABELS: Record<Response, string> = {
  step: "계단식 (HHD 원본)",
  linear: "선형 보간 (부드럽게)",
  instant: "선형 보간 (즉시 반영)",
};
const RESPONSE_HINTS: Record<Response, string> = {
  step: "현재 온도 바로 아래 지점 값만 쓰고, 20~40초에 걸쳐 천천히 바뀝니다.",
  linear: "지점 사이를 직선으로 이어 계산하고, 초당 최대 10%(감속 4%)씩 바뀝니다.",
  instant: "지점 사이를 직선으로 이어 계산하고 바로 반영합니다. 2°C 내려가야 감속합니다.",
};
const PRESETS = [
  { data: "quiet", label: "저소음" },
  { data: "balanced", label: "균형 (기본값)" },
  { data: "performance", label: "성능" },
];
const CPU_PROFILE_LABELS: Record<CpuProfile, string> = {
  keep: "변경 안 함",
  power: "절전 (배터리 우선)",
  balance_power: "균형 (절전 쪽)",
  balance_performance: "균형 (성능 쪽)",
  performance: "최대 성능",
};
const GPU_MODE_LABELS: Record<GpuMode, string> = {
  keep: "변경 안 함",
  auto: "자동",
  low: "절전 (최저 클럭)",
  high: "성능 (최고 클럭)",
  range: "범위 지정",
  fixed: "고정 클럭",
};
const GPU_MODE_HINTS: Record<GpuMode, string> = {
  keep: "GPU 클럭을 건드리지 않습니다.",
  auto: "드라이버가 부하에 맞춰 클럭을 조절합니다 (기본 동작).",
  low: "항상 최저 클럭. 가벼운 게임·에뮬레이터에서 전력을 아낍니다.",
  high: "항상 최고 클럭. 전력은 더 쓰지만 클럭 변동이 없습니다.",
  range: "최소~최대 클럭 범위 안에서만 움직이게 합니다.",
  fixed: "한 클럭으로 고정해 프레임 타임을 일정하게 합니다.",
};
const TDP_QUICK = [
  { w: 8, label: "절전" },
  { w: 15, label: "균형" },
  { w: 25, label: "성능" },
];

const fmtT = (t?: number | null) => (t == null ? "-" : `${t.toFixed(0)}°`);
const fmtW = (w?: number | null) => (w == null ? "-" : `${w.toFixed(1)}W`);

// remembered while Steam is running
let lastTab: Tab = "tdp";
let curveEditOpen = false;

// ---------------- small UI pieces ----------------

function SubHead({ children }: { children: string }) {
  return <div style={{ fontSize: 11, fontWeight: 700, color: "#8b929a", letterSpacing: 1, padding: "10px 0 2px" }}>{children}</div>;
}

function Warn({ label, desc }: { label: string; desc?: string }) {
  return (
    <PanelSectionRow>
      <Field label={label} description={desc} focusable />
    </PanelSectionRow>
  );
}

/** Scroll the Quick Access panel to the very top (tab bar / summary got focus). */
function scrollPanelTop(el: HTMLElement | null) {
  let p = el?.parentElement ?? null;
  while (p) {
    const oy = getComputedStyle(p).overflowY;
    if ((oy === "auto" || oy === "scroll") && p.scrollHeight > p.clientHeight) {
      p.scrollTo({ top: 0, behavior: "smooth" });
      return;
    }
    p = p.parentElement;
  }
}

/** Visible highlight for read-only blocks the controller can land on. */
function useFocusRing() {
  const [focused, setFocused] = useState(false);
  const style: React.CSSProperties = {
    borderRadius: 6,
    outline: focused ? "2px solid #1a9fff" : "2px solid transparent",
    outlineOffset: 1,
    background: focused ? "rgba(26,159,255,0.12)" : undefined,
    transition: "outline-color 0.1s, background 0.1s",
  };
  return { focused, style, onFocus: () => setFocused(true), onBlur: () => setFocused(false) };
}

/** Toggle-style button: blue when selected, and a clear white ring when the controller is on it
 *  (the inline blue background would otherwise hide Steam's own focus highlight). */
function SelButton({ selected, onClick, children, style }: { selected: boolean; onClick: () => void; children: React.ReactNode; style?: React.CSSProperties }) {
  const [focus, setFocus] = useState(false);
  return (
    <DialogButton
      onClick={onClick}
      onGamepadFocus={() => setFocus(true)}
      onGamepadBlur={() => setFocus(false)}
      style={{
        flex: 1,
        minWidth: 0,
        fontWeight: selected ? 700 : 400,
        ...(selected ? { background: focus ? "#4db3ff" : "#1a9fff", color: "#fff" } : {}),
        boxShadow: focus ? "inset 0 0 0 3px #fff, 0 0 6px 1px rgba(255,255,255,0.7)" : undefined,
        transition: "box-shadow 0.1s, background 0.1s",
        ...style,
      }}
    >
      {children}
    </DialogButton>
  );
}

/** Read-only block that the controller can still land on (so the panel scrolls to it). */
function ViewBlock({ children }: { children: React.ReactNode }) {
  const ring = useFocusRing();
  return (
    <Focusable onActivate={() => {}} noFocusRing onFocus={ring.onFocus} onBlur={ring.onBlur} style={{ width: "100%", ...ring.style }}>
      {children}
    </Focusable>
  );
}

const tile: React.CSSProperties = {
  flex: 1,
  minWidth: 0,
  background: "rgba(255,255,255,0.06)",
  borderRadius: 6,
  padding: "6px 8px",
};
const tileLabel: React.CSSProperties = { fontSize: 10, color: "#8b929a", letterSpacing: 0.5 };
const tileValue: React.CSSProperties = { fontSize: 16, fontWeight: 700, lineHeight: 1.25, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" };
const tileSub: React.CSSProperties = { fontSize: 11, color: "#b8bcbf", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" };

/** Always-visible dashboard: fan, power and temperature at a glance. */
function Summary({ s, st }: { s: Settings; st: Status | null }) {
  const fanPct = st?.controlling && st.v_curr != null ? `${st.failsafe_active ? 100 : st.v_curr.toFixed(0)}%` : "자동";
  const rpm = (st?.rpm ?? []).find((r) => r != null);
  const t = st?.tdp;
  const scope =
    (st?.scope ?? s.scope) === "game" ? `🎮 ${st?.game_name ?? s.game?.name ?? "게임"}` : (st?.scope ?? s.scope) === "ac" ? "🔌 충전 중 설정" : "기본 설정";
  const warnings =
    (st?.hhd_conflict ? 1 : 0) + (st?.failsafe_active ? 1 : 0) + (st?.stalled ? 1 : 0) +
    (st?.last_error && !st.stalled ? 1 : 0) + (t?.error ? 1 : 0) + (t?.sdtdp_conflict ? 1 : 0) + (st?.legacy_plugin?.length ? 1 : 0) + (st?.perf?.errors?.length ? 1 : 0);
  const ref = useRef<HTMLDivElement>(null);
  const ring = useFocusRing();
  return (
    <Focusable ref={ref} onActivate={() => {}} noFocusRing
      onFocus={() => { ring.onFocus(); scrollPanelTop(ref.current); }} onBlur={ring.onBlur}
      style={{ padding: "4px 4px 6px", margin: "0 -4px", width: "100%", ...ring.style }}>
      <div style={{ display: "flex", gap: 6 }}>
        <div style={tile}>
          <div style={{ ...tileLabel, color: C_FAN }}>팬 · {MODE_SHORT[st?.mode ?? s.config.mode]}</div>
          <div style={tileValue}>{st?.available === false ? "없음" : fanPct}</div>
          <div style={tileSub}>{rpm != null ? `${rpm} RPM` : "-"}</div>
        </div>
        <div style={tile}>
          <div style={{ ...tileLabel, color: C_POWER }}>전력 · TDP {t?.enabled ? `${t.watts}W` : "끔"}</div>
          <div style={tileValue}>{fmtW(t?.soc_w)}</div>
          <div style={tileSub}>{t?.bat_w != null ? `배터리 ${fmtW(t.bat_w)}` : st?.on_ac ? "충전 중" : "평균 " + fmtW(t?.soc_avg)}</div>
        </div>
        <div style={{ ...tile, flex: 0.8 }}>
          <div style={{ ...tileLabel, color: C_TEMP }}>온도</div>
          <div style={tileValue}>{fmtT(st?.t_junction ?? st?.t_edge)}</div>
          <div style={tileSub}>표면 {fmtT(st?.t_edge)}</div>
        </div>
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", fontSize: 11, color: "#8b929a", marginTop: 5 }}>
        <span>{scope}</span>
        {warnings > 0 && <span style={{ color: "#ffb454" }}>⚠ 알림 {warnings}</span>}
      </div>
    </Focusable>
  );
}

const HINT: React.CSSProperties = { alignSelf: "center", fontSize: 10, color: "#8b929a", border: "1px solid #5a626e", borderRadius: 3, padding: "0 3px", lineHeight: "14px" };
const TAB_ORDER: Tab[] = ["tdp", "fan", "settings"];

function TabBar({ tab, onChange, updateDot }: { tab: Tab; onChange: (t: Tab) => void; updateDot?: boolean }) {
  const items: { id: Tab; label: string }[] = [
    { id: "tdp", label: "TDP" },
    { id: "fan", label: "팬" },
    { id: "settings", label: updateDot ? "설정 ●" : "설정" },
  ];
  const ref = useRef<HTMLDivElement>(null);
  return (
    <Focusable ref={ref} flow-children="horizontal" onFocus={() => scrollPanelTop(ref.current)}
      style={{ display: "flex", gap: 4, padding: "6px 0 2px" }}>
      <span style={HINT}>L1</span>
      {items.map((it) => (
        <SelButton key={it.id} selected={tab === it.id} onClick={() => onChange(it.id)} style={{ padding: "6px 0", fontSize: 14 }}>
          {it.label}
        </SelButton>
      ))}
      <span style={HINT}>R1</span>
    </Focusable>
  );
}

// ---------------- tabs ----------------

function FanTab({ s, st, history, setS }: { s: Settings; st: Status | null; history: Sample[]; setS: (x: Settings | ((p: Settings | null) => Settings | null)) => void }) {
  const [editOpen, setEditOpen] = useState(curveEditOpen);
  const cfg = s.config;
  const mode = cfg.mode;
  const isCurve = mode === "manual_edge" || mode === "manual_junction";
  const curTemp = mode === "manual_junction" ? st?.t_junction ?? st?.t_edge : st?.t_edge;
  const modes = (["disabled", "manual_edge", "manual_junction", "fixed", "rpm"] as Mode[]).filter(
    (m) => (m !== "manual_junction" || st?.has_junction !== false) && (m !== "rpm" || st?.has_rpm !== false),
  );
  const patch = (p: Partial<Config>) => setS((prev) => prev && { ...prev, config: { ...prev.config, ...p } });
  const updatePoint = (curve: CurveName, temp: number, speed: number) => {
    setS((prev) =>
      prev && {
        ...prev,
        config: {
          ...prev.config,
          curves: { ...prev.config.curves, [curve]: prev.config.curves[curve].map((p) => (p.temp === temp ? { ...p, speed } : p)) },
        },
      },
    );
    setPoint(curve, temp, speed);
  };

  if (st && !st.available) {
    return <Warn label="팬 제어를 사용할 수 없습니다" desc={st.error ?? ""} />;
  }
  return (
    <>
      {st?.hhd_conflict && (
        <Warn label="⚠ HHD 팬 커브와 충돌" desc={`HHD의 팬 모드가 '${st.hhd_fan_mode}'입니다. HHD에서 Custom Fan Curve를 Disabled로 바꾸세요.`} />
      )}
      {st?.failsafe_active && <Warn label="🔥 과열 보호 동작 중" desc={`${s.options.failsafe_temp}°C를 넘어 팬을 100%로 돌리고 있습니다.`} />}
      {st?.stalled && (
        <PanelSectionRow>
          <ButtonItem layout="below" description={st.last_error ?? ""} onClick={() => clearStall()}>
            ⚠ 팬 멈춤 감지 — 다시 시도
          </ButtonItem>
        </PanelSectionRow>
      )}
      {st?.last_error && !st.stalled && <Warn label="⚠ 제어 오류" desc={st.last_error} />}

      <PanelSectionRow>
        <DropdownItem
          label="팬 모드"
          description={MODE_HINTS[mode]}
          rgOptions={modes.map((m) => ({ data: m, label: MODE_LABELS[m] }))}
          selectedOption={mode}
          onChange={async (o) => setS(await setMode(o.data as Mode))}
        />
      </PanelSectionRow>

      {mode === "fixed" && (
        <PanelSectionRow>
          <SliderField label="팬 속도" value={cfg.fixed} min={0} max={100} step={2} showValue valueSuffix="%"
            onChange={(v) => { patch({ fixed: v }); setFixed(v); }} />
        </PanelSectionRow>
      )}

      {mode === "rpm" && (
        <PanelSectionRow>
          <SliderField label="목표 회전수" description="약 1500 미만은 팬이 유지하지 못할 수 있습니다." value={cfg.rpm} min={0} max={6000} step={100} showValue valueSuffix=" RPM"
            onChange={(v) => { patch({ rpm: v }); setRpm(v); }} />
        </PanelSectionRow>
      )}

      {isCurve && (
        <>
          <PanelSectionRow>
            <CurveGraph points={cfg.curves[mode]} response={cfg.response} temp={curTemp} pct={st?.controlling ? st.v_curr : null} />
          </PanelSectionRow>
          <PanelSectionRow>
            <DropdownItem
              label="반응 방식"
              description={RESPONSE_HINTS[cfg.response]}
              rgOptions={(["step", "linear", "instant"] as Response[]).map((r) => ({ data: r, label: RESPONSE_LABELS[r] }))}
              selectedOption={cfg.response}
              onChange={async (o) => setS(await setResponse(o.data as Response))}
            />
          </PanelSectionRow>
          <PanelSectionRow>
            <DropdownItem label="프리셋 적용" rgOptions={PRESETS} selectedOption={null} strDefaultLabel="선택…"
              onChange={async (o) => setS(await applyPreset(mode, o.data as string))} />
          </PanelSectionRow>
          <PanelSectionRow>
            <ToggleField label="커브 세부 편집" description="온도 지점 9개를 슬라이더로 직접 조정합니다." checked={editOpen}
              onChange={(v) => { curveEditOpen = v; setEditOpen(v); }} />
          </PanelSectionRow>
          {editOpen &&
            cfg.curves[mode].map((p) => (
              <PanelSectionRow key={`${mode}-${p.temp}`}>
                <SliderField label={`${p.temp}°C 이상`} value={p.speed} min={0} max={100} step={2} showValue valueSuffix="%"
                  onChange={(v) => updatePoint(mode, p.temp, v)} />
              </PanelSectionRow>
            ))}
          {editOpen && (
            <PanelSectionRow>
              <ButtonItem layout="below" onClick={async () => setS(await resetCurve(mode))}>커브 기본값으로 초기화</ButtonItem>
            </PanelSectionRow>
          )}
        </>
      )}

      <PanelSectionRow>
        <ViewBlock>
          <Field label="최근 5분" bottomSeparator="none" description={`주황: ${mode === "manual_junction" ? "코어" : "표면"} 온도 · 파랑: 팬 RPM`} />
          <HistoryGraph samples={history} junction={mode === "manual_junction"} />
        </ViewBlock>
      </PanelSectionRow>
    </>
  );
}

function TdpTab({ s, st, history, setS }: { s: Settings; st: Status | null; history: Sample[]; setS: (x: Settings | ((p: Settings | null) => Settings | null)) => void }) {
  const cfg = s.config.tdp;
  const t = st?.tdp;
  const max = s.options.tdp_max;
  const min = t?.min ?? 4;
  const patch = (p: Partial<TdpConfig>) =>
    setS((prev) => prev && { ...prev, config: { ...prev.config, tdp: { ...prev.config.tdp, ...p } } });
  const setWatts = (w: number) => {
    const v = Math.max(min, Math.min(max, w));
    patch({ watts: v });
    setTdp("watts", v);
  };
  let applied = "꺼짐 (기기 기본값)";
  if (cfg.enabled) {
    if (t?.error) applied = "❌ 적용 실패";
    else if (t?.applied != null) applied = `✅ ${t.applied}W 적용됨`;
    else applied = "적용 중…";
  }
  return (
    <>
      {t?.sdtdp_conflict && (
        <Warn label="⚠ SimpleDeckyTDP와 충돌" desc="두 플러그인이 15초마다 서로 TDP를 덮어씁니다. Decky에서 SimpleDeckyTDP를 삭제하세요. 이 플러그인은 ryzenadj 없이도 TDP를 적용합니다." />
      )}
      {cfg.enabled && t && !t.builtin && !t.ryzenadj && (
        <Warn label="⚠ 이 CPU는 내장 방식 미지원" desc={`CPU(${t.family ?? "알 수 없음"})가 내장 TDP 적용 목록에 없습니다. ryzenadj를 ~/.local/bin/ryzenadj 에 두면 그것으로 적용합니다.`} />
      )}
      {t?.error && <Warn label="⚠ TDP 적용 오류" desc={t.error} />}

      <PanelSectionRow>
        <ToggleField label="TDP 제어" description="끄면 TDP를 건드리지 않습니다. (이미 적용된 값은 재부팅 전까지 유지)" checked={cfg.enabled}
          onChange={async (v) => setS(await setTdp("enabled", v))} />
      </PanelSectionRow>

      {cfg.enabled && (
        <>
          <PanelSectionRow>
            <SliderField label="TDP" value={Math.min(cfg.watts, max)} min={min} max={max} step={1} showValue valueSuffix="W"
              onChange={setWatts} />
          </PanelSectionRow>
          <PanelSectionRow>
            <Focusable flow-children="horizontal" style={{ display: "flex", gap: 4 }}>
              {TDP_QUICK.filter((q) => q.w <= max).map((q) => (
                <SelButton key={q.w} selected={cfg.watts === q.w} onClick={() => setWatts(q.w)} style={{ padding: "4px 0", fontSize: 12 }}>
                  {q.label} {q.w}W
                </SelButton>
              ))}
            </Focusable>
          </PanelSectionRow>
          {t?.cpu_boost_supported && (
            <PanelSectionRow>
              <ToggleField label="CPU 부스트" description="끄면 CPU 최대 클럭을 낮춰 발열·전력을 줄입니다. 저TDP에서 GPU에 전력을 더 줄 수 있습니다." checked={cfg.cpu_boost}
                onChange={async (v) => setS(await setTdp("cpu_boost", v))} />
            </PanelSectionRow>
          )}
        </>
      )}

      <PerfSection s={s} st={st} setS={setS} />

      <SubHead>상태</SubHead>
      <PanelSectionRow>
        <Field focusable label="적용 상태" bottomSeparator="none">{applied}</Field>
      </PanelSectionRow>
      {cfg.enabled && t?.method && t.method !== "none" && (
        <PanelSectionRow>
          <Field focusable label="적용 방식" bottomSeparator="none">{t.method === "builtin" ? `내장 (SMU 직접, ${t.family})` : "ryzenadj (대체 경로)"}</Field>
        </PanelSectionRow>
      )}
      <PanelSectionRow>
        <Field focusable label="SoC 전력" bottomSeparator="none">{`${fmtW(t?.soc_w)} (평균 ${fmtW(t?.soc_avg)})`}</Field>
      </PanelSectionRow>
      {t?.pmf?.loaded && (
        <PanelSectionRow>
          <Field focusable label="펌웨어 전원 관리" bottomSeparator="none"
            description="amd_pmf가 켜져 있으면 충전기 연결 등에서 TDP를 자체적으로 바꿀 수 있습니다. 이 플러그인이 다시 적용하지만, 계속 되돌려지면 설정 탭에서 재적용 간격을 줄이세요.">
            {`amd_pmf 사용 중${t.pmf.platform_profile ? ` (${t.pmf.platform_profile})` : ""}`}
          </Field>
        </PanelSectionRow>
      )}
      {st?.perf?.gpu_clock != null && (
        <PanelSectionRow>
          <Field focusable label="GPU 클럭" bottomSeparator="none">{`${st.perf.gpu_clock} MHz`}</Field>
        </PanelSectionRow>
      )}
      <PanelSectionRow>
        <Field focusable label="배터리" bottomSeparator="standard">{t?.bat_w != null ? `${fmtW(t.bat_w)} 소모 중` : st?.on_ac ? "충전 중" : "-"}</Field>
      </PanelSectionRow>
      <PanelSectionRow>
        <ViewBlock>
          <Field label="최근 5분 SoC 전력" bottomSeparator="none" description="TDP는 평균 전력 제한이라 순간적으로 설정값을 넘을 수 있습니다." />
          <PowerGraph samples={history} tdp={cfg.enabled ? t?.applied ?? null : null} max={max} />
        </ViewBlock>
      </PanelSectionRow>
    </>
  );
}

function PerfSection({ s, st, setS }: { s: Settings; st: Status | null; setS: (x: Settings | ((p: Settings | null) => Settings | null)) => void }) {
  const pf = s.config.perf;
  const caps = st?.perf;
  if (!caps) return null;
  const patch = (p: Partial<PerfConfig>) =>
    setS((prev) => prev && { ...prev, config: { ...prev.config, perf: { ...prev.config.perf, ...p } } });
  const cpuOpts: CpuProfile[] = ["keep", ...caps.cpu_profiles];
  const gpuOpts: GpuMode[] = ["keep", "auto", "low", "high", ...(caps.gpu_range ? (["range", "fixed"] as GpuMode[]) : [])];
  const [lo, hi] = caps.gpu_range ?? [0, 0];
  const slider = (label: string, key: "gpu_min" | "gpu_max" | "gpu_fixed") => (
    <PanelSectionRow>
      <SliderField label={label} value={Math.min(hi, Math.max(lo, pf[key] || lo))} min={lo} max={hi} step={50} showValue valueSuffix=" MHz"
        onChange={(v) => { patch({ [key]: v } as Partial<PerfConfig>); setPerf(key, v); }} />
    </PanelSectionRow>
  );
  return (
    <>
      <SubHead>퍼포먼스</SubHead>
      {caps.errors.length > 0 && <Warn label="⚠ 퍼포먼스 설정 오류" desc={caps.errors.join(" · ")} />}
      {caps.cpu_profiles.length > 0 && (
        <PanelSectionRow>
          <DropdownItem label="CPU 전력 프로필" description="같은 TDP에서 CPU가 전력을 얼마나 적극적으로 쓸지 정합니다 (EPP·거버너)."
            rgOptions={cpuOpts.map((c) => ({ data: c, label: CPU_PROFILE_LABELS[c] }))} selectedOption={pf.cpu}
            onChange={async (o) => setS(await setPerf("cpu", o.data as string))} />
        </PanelSectionRow>
      )}
      {caps.smt && (
        <PanelSectionRow>
          <DropdownItem label="SMT (멀티스레드)" description="끄면 스레드가 절반이 됩니다. 저TDP에서 스레드를 적게 쓰는 게임에 유리할 수 있습니다."
            rgOptions={[{ data: "keep", label: "변경 안 함" }, { data: "on", label: "켜기" }, { data: "off", label: "끄기" }]} selectedOption={pf.smt}
            onChange={async (o) => setS(await setPerf("smt", o.data as string))} />
        </PanelSectionRow>
      )}
      {caps.gpu && (
        <PanelSectionRow>
          <DropdownItem label="GPU 모드" description={GPU_MODE_HINTS[pf.gpu]}
            rgOptions={gpuOpts.map((g) => ({ data: g, label: GPU_MODE_LABELS[g] }))} selectedOption={pf.gpu}
            onChange={async (o) => setS(await setPerf("gpu", o.data as string))} />
        </PanelSectionRow>
      )}
      {pf.gpu === "range" && caps.gpu_range && (
        <>
          {slider("GPU 최소 클럭", "gpu_min")}
          {slider("GPU 최대 클럭", "gpu_max")}
        </>
      )}
      {pf.gpu === "fixed" && caps.gpu_range && slider("GPU 고정 클럭", "gpu_fixed")}
    </>
  );
}

const OV_ITEMS: { key: keyof Options; label: string }[] = [
  { key: "ov_tdp", label: "TDP" },
  { key: "ov_soc", label: "SoC 전력" },
  { key: "ov_fan", label: "팬" },
  { key: "ov_temp", label: "온도" },
  { key: "ov_time", label: "현재 시간" },
  { key: "ov_bat", label: "배터리" },
  { key: "ov_rem", label: "남은 시간" },
  { key: "ov_pwr", label: "소모 전력" },
  { key: "ov_net", label: "네트워크" },
];

/** 3x3 grid of item switches + a preview of the overlay line. */
const ITEM_NAME: Record<string, string> = Object.fromEntries(OV_ITEMS.map((it) => [String(it.key).slice(3), it.label]));
const DEFAULT_ORDER = ["tdp", "soc", "fan", "temp", "time", "bat", "rem", "pwr", "net"];
const fullOrder = (opt: Options) => {
  const o = (opt.ov_order ?? []).filter((k) => DEFAULT_ORDER.includes(k));
  return [...new Set([...o, ...DEFAULT_ORDER])];
};

/** Small ▲/▼ button with a clear focus ring. Never `disabled`: a disabled button drops the
 *  controller focus, so an item moved to the top/bottom would lose the cursor. */
function ArrowButton({ label, dim, onClick, onFocusChange }: { label: string; dim: boolean; onClick: () => void; onFocusChange: (focused: boolean) => void }) {
  const [focus, setFocus] = useState(false);
  return (
    <DialogButton
      onClick={() => { if (!dim) onClick(); }}
      onGamepadFocus={() => { setFocus(true); onFocusChange(true); }}
      onGamepadBlur={() => { setFocus(false); onFocusChange(false); }}
      style={{
        minWidth: 0, width: 40, padding: "2px 0", fontSize: 13,
        opacity: dim && !focus ? 0.35 : 1,
        ...(focus ? { background: dim ? "rgba(255,255,255,0.15)" : "#1a9fff", color: "#fff" } : {}),
        boxShadow: focus ? "inset 0 0 0 3px #fff, 0 0 6px 1px rgba(255,255,255,0.7)" : undefined,
        transition: "box-shadow 0.1s, background 0.1s",
      }}
    >
      {label}
    </DialogButton>
  );
}

/** Reorder the enabled overlay items: one row per item with ▲ / ▼. */
function OverlayOrder({ opt, onChange }: { opt: Options; onChange: (order: string[]) => void }) {
  const [focusKey, setFocusKey] = useState<string | null>(null);
  const order = fullOrder(opt);
  const shown = order.filter((k) => opt[`ov_${k}` as keyof Options]);
  if (shown.length < 2) return null;
  const move = (k: string, dir: -1 | 1) => {
    const i = shown.indexOf(k), j = i + dir;
    if (j < 0 || j >= shown.length) return;
    // swap the two shown items inside the full order (hidden items keep their place)
    const a = order.indexOf(shown[i]), b = order.indexOf(shown[j]);
    const next = [...order];
    [next[a], next[b]] = [next[b], next[a]];
    onChange(next);
  };
  return (
    <div style={{ width: "100%" }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", margin: "4px 0" }}>
        <span style={{ fontSize: 12, color: "#8b929a" }}>표시 순서 (위 → 왼쪽부터)</span>
      </div>
      {shown.map((k, i) => {
        const active = focusKey === k;
        return (
          <Focusable key={k} flow-children="horizontal"
            style={{ display: "flex", alignItems: "center", gap: 4, marginBottom: 3, padding: "1px 2px", borderRadius: 6,
              outline: active ? "2px solid #1a9fff" : "2px solid transparent", background: active ? "rgba(26,159,255,0.15)" : undefined,
              transition: "outline-color 0.1s, background 0.1s" }}>
            <span style={{ width: 18, fontSize: 12, color: active ? "#fff" : "#8b929a", textAlign: "right" }}>{i + 1}</span>
            <span style={{ flex: 1, fontSize: 14, fontWeight: active ? 700 : 400 }}>{ITEM_NAME[k]}</span>
            <ArrowButton label="▲" dim={i === 0} onClick={() => move(k, -1)} onFocusChange={(f) => setFocusKey(f ? k : (p) => (p === k ? null : p))} />
            <ArrowButton label="▼" dim={i === shown.length - 1} onClick={() => move(k, 1)} onFocusChange={(f) => setFocusKey(f ? k : (p) => (p === k ? null : p))} />
          </Focusable>
        );
      })}
      <Focusable flow-children="horizontal" style={{ display: "flex", justifyContent: "flex-end", marginTop: 2 }}>
        <DialogButton style={{ minWidth: 0, width: "auto", padding: "3px 10px", fontSize: 12 }} onClick={() => onChange(DEFAULT_ORDER)}>기본 순서로</DialogButton>
      </Focusable>
    </div>
  );
}

function OverlayItems({ opt, st, onToggle }: { opt: Options; st: Status | null; onToggle: (k: keyof Options, v: boolean) => void }) {
  const t = st?.tdp;
  const temp = st?.t_junction ?? st?.t_edge;
  const fan = st?.available === false ? "-" : st?.failsafe_active ? "100%!" : st?.controlling && st.v_curr != null ? `${st.v_curr.toFixed(0)}%` : "auto";
  const now = new Date();
  const ic = opt.overlay_icons;
  const net = st?.overlay?.net;
  // icons here only approximate MangoHud's ForkAwesome glyphs
  const lbl = (text: string, icon: string) => (ic ? icon : text + " ");
  const parts: Record<string, string> = {
    tdp: `${lbl("TDP", "⚡")}${t?.enabled ? (t.error ? "ERR" : t.applied != null ? `${t.applied}W` : "-") : "auto"}`,
    soc: `${lbl("SoC", "▣")}${t?.soc_w != null ? t.soc_w.toFixed(1) + "W" : "-"}`,
    fan: `${lbl("FAN", "❄")}${fan}`,
    temp: `${lbl("TEMP", "🌡")}${temp != null ? temp.toFixed(0) + (ic ? "°" : "°C") : "-"}`,
    time: `${ic ? "🕘" : ""}${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`,
    bat: `${lbl("BAT", "🔋")}…%`,
    rem: `${lbl("LEFT", "⌛")}${st?.tdp?.bat_w && st.tdp.bat_w > 0.1 ? "…" : "AC"}`,
    pwr: `${lbl("PWR", "⏲")}${st?.tdp?.bat_w != null ? st.tdp.bat_w.toFixed(1) + "W" : "AC"}`,
    // left out while not connected
    net: net === "wifi" ? (ic ? "📶" : "WIFI") : net === "eth" ? (ic ? "🖧" : "LAN") : "",
  };
  const preview = fullOrder(opt).filter((k) => opt[`ov_${k}` as keyof Options]).map((k) => parts[k]).filter((p) => p).join(ic ? " " : "  ");
  const rows = [OV_ITEMS.slice(0, 3), OV_ITEMS.slice(3, 6), OV_ITEMS.slice(6)];
  return (
    <div style={{ width: "100%" }}>
      <div style={{ fontSize: 12, color: "#8b929a", margin: "4px 0" }}>표시 항목</div>
      {rows.map((row, i) => (
        <Focusable key={i} flow-children="horizontal" style={{ display: "flex", gap: 4, marginBottom: 4 }}>
          {row.map((it) => {
            const on = !!opt[it.key];
            return (
              <SelButton key={it.key} selected={on} onClick={() => onToggle(it.key, !on)} style={{ padding: "5px 0", fontSize: 13 }}>
                {on ? "✓ " : ""}{it.label}
              </SelButton>
            );
          })}
        </Focusable>
      ))}
      <div style={{ fontSize: 12, color: "#b8bcbf", background: "rgba(0,0,0,0.35)", borderRadius: 4, padding: "4px 6px",
        fontFamily: "monospace", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
        {preview || "TDP · 팬 (기본)"}
      </div>
    </div>
  );
}

const BTN_LABEL: Record<string, string> = {
  L1: "L1", R1: "R1", L2: "L2", R2: "R2", L3: "L3", R3: "R3", VIEW: "View", MENU: "Menu",
  A: "A", B: "B", X: "X", Y: "Y", UP: "십자키 ↑", DOWN: "십자키 ↓", LEFT: "십자키 ←", RIGHT: "십자키 →",
};
const btnText = (names?: string[] | string | null) =>
  !names || (Array.isArray(names) && names.length === 0) ? "-" : (Array.isArray(names) ? names : [names]).map((n) => BTN_LABEL[n] ?? n).join(" + ");
const CAPTURE_TITLE: Record<CaptureKind, string> = {
  mods: "누르고 있을 버튼",
  inc: "TDP +1W 버튼",
  dec: "TDP −1W 버튼",
};

/** Popup: press the buttons on the controller, hold 2 s to accept. */
function CaptureModal({ kind, opt, closeModal, onSaved }: { kind: CaptureKind; opt: Options; closeModal?: () => void; onSaved: (s: Settings) => void }) {
  const [poll, setPoll] = useState<CapturePoll | null>(null);
  const [run, setRun] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const done = !!poll?.result || !!poll?.timeout;

  useEffect(() => {
    let alive = true;
    setPoll(null);
    setError(null);
    captureStart(kind).catch(() => {});
    const id = window.setInterval(async () => {
      try {
        const r = await capturePoll();
        if (!alive) return;
        setPoll(r);
        if (r.result || r.timeout) window.clearInterval(id);
      } catch {}
    }, 100);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, [run]);
  useEffect(() => () => { captureStop().catch(() => {}); }, []);

  const save = async () => {
    const res = poll?.result ?? [];
    const mods = kind === "mods" ? res : opt.hotkey_mods;
    const inc = kind === "inc" ? res[0] : opt.hotkey_inc;
    const dec = kind === "dec" ? res[0] : opt.hotkey_dec;
    const r = await setHotkey(mods, inc, dec);
    if (!r.ok) { setError(r.error); return; }
    onSaved(r.settings);
    closeModal?.();
  };
  const pct = Math.round((poll?.progress ?? 0) * 100);
  const held = poll?.result ?? poll?.held ?? [];

  return (
    // While capturing, B must not close the popup (it may be the button being set).
    <ModalRoot bHideCloseIcon bDisableBackgroundDismiss
      onCancel={done ? closeModal : () => {}} closeModal={done ? closeModal : undefined}>
      <div style={{ fontSize: 20, fontWeight: 700, marginBottom: 6 }}>{CAPTURE_TITLE[kind]} 입력</div>
      <div style={{ fontSize: 13, color: "#b8bcbf", marginBottom: 14 }}>
        {kind === "mods"
          ? "TDP를 바꿀 때 누르고 있을 버튼을 함께 누르세요 (최대 3개)."
          : "버튼 하나를 누르세요."}{" "}같은 버튼을 2초 동안 누르고 있으면 확정됩니다.
      </div>
      <div style={{ background: "rgba(255,255,255,0.06)", borderRadius: 8, padding: "18px 12px", textAlign: "center",
        fontSize: 26, fontWeight: 700, minHeight: 34, color: poll?.result ? "#59bf40" : "#fff" }}>
        {held.length ? btnText(held) : poll?.timeout ? "입력 없음" : "버튼을 누르세요…"}
      </div>
      <div style={{ height: 6, background: "rgba(255,255,255,0.1)", borderRadius: 3, marginTop: 10, overflow: "hidden" }}>
        <div style={{ width: `${pct}%`, height: "100%", background: poll?.result ? "#59bf40" : "#1a9fff", transition: "width 0.1s linear" }} />
      </div>
      <div style={{ fontSize: 13, minHeight: 18, marginTop: 8, color: error || poll?.hint ? "#ffb454" : "#8b929a" }}>
        {error ?? poll?.hint ?? (poll?.devices === 0 ? "컨트롤러를 찾지 못했습니다." : poll?.result ? "입력 완료" : poll?.timeout ? "시간이 지나 입력을 멈췄습니다." : "")}
      </div>
      {done && (
        <Focusable flow-children="horizontal" style={{ display: "flex", gap: 8, marginTop: 12 }}>
          {poll?.result && <DialogButton style={{ flex: 1 }} onClick={save}>저장</DialogButton>}
          <DialogButton style={{ flex: 1 }} onClick={() => setRun((n) => n + 1)}>다시 입력</DialogButton>
          <DialogButton style={{ flex: 1 }} onClick={() => closeModal?.()}>취소</DialogButton>
        </Focusable>
      )}
    </ModalRoot>
  );
}

function ChangeList({ entries }: { entries: ChangeEntry[] }) {
  return (
    <div style={{ maxHeight: 300, overflow: "auto" }}>
      {entries.map((e) => (
        <div key={e.version} style={{ marginBottom: 12 }}>
          <div style={{ fontWeight: 700, color: "#fff" }}>v{e.version}{e.published ? <span style={{ fontWeight: 400, color: "#8b929a" }}> · {e.published}</span> : null}</div>
          <div style={{ whiteSpace: "pre-wrap", color: "#dcdedf", marginTop: 2 }}>{(e.notes || "(릴리즈 노트 없음)").slice(0, 2000)}</div>
        </div>
      ))}
    </div>
  );
}

const STAGE_TEXT: Record<string, string> = {
  download: "내려받는 중",
  verify: "파일 확인 중 (해시·버전)",
  install: "설치 중",
  restart: "설치 완료 · Decky 다시 시작 중",
};

/** Progress popup: runs the install and shows each step; cannot be dismissed while running. */
function UpdateProgressModal({ version, closeModal, onFail }: { version: string; closeModal?: () => void; onFail: (e: string) => void }) {
  const [stage, setStage] = useState<{ stage?: string; done?: number; total?: number; error?: string }>({ stage: "download" });
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    const id = window.setInterval(async () => {
      try { const u = await getUpdate(); if (alive && u.stage?.stage) setStage(u.stage); } catch {}
    }, 250);
    installUpdate().then((r) => {
      if (!alive) return;
      if (!r.ok) { setError(r.error ?? "알 수 없는 오류"); onFail(r.error ?? ""); window.clearInterval(id); }
      else setStage({ stage: "restart" });
    }).catch((e) => { if (alive) { setError(String(e)); window.clearInterval(id); } });
    return () => { alive = false; window.clearInterval(id); };
  }, []);
  const steps = ["download", "verify", "install", "restart"];
  const cur = steps.indexOf(stage.stage ?? "download");
  const pct = stage.stage === "download" && stage.total ? Math.min(100, Math.round(((stage.done ?? 0) / stage.total) * 100)) : null;
  const done = !!error;
  return (
    <ModalRoot bHideCloseIcon bDisableBackgroundDismiss onCancel={done ? closeModal : () => {}} closeModal={done ? closeModal : undefined}>
      <div style={{ fontSize: 20, fontWeight: 700, marginBottom: 12 }}>v{version} 업데이트 중…</div>
      {steps.map((s, i) => {
        const state = error && i === cur ? "err" : i < cur ? "ok" : i === cur ? "now" : "todo";
        return (
          <div key={s} style={{ display: "flex", gap: 10, alignItems: "center", padding: "5px 0", fontSize: 15,
            color: state === "todo" ? "#6b737d" : state === "err" ? "#ff7b72" : "#fff" }}>
            <span style={{ width: 20, textAlign: "center" }}>{state === "ok" ? "✓" : state === "now" ? "●" : state === "err" ? "✕" : "○"}</span>
            <span>{STAGE_TEXT[s]}{state === "now" && s === "download" && pct != null ? ` ${pct}%` : state === "now" ? "…" : ""}</span>
          </div>
        );
      })}
      {pct != null && cur === 0 && (
        <div style={{ height: 6, background: "rgba(255,255,255,0.1)", borderRadius: 3, margin: "8px 0", overflow: "hidden" }}>
          <div style={{ width: `${pct}%`, height: "100%", background: "#1a9fff" }} />
        </div>
      )}
      <div style={{ fontSize: 13, marginTop: 12, color: error ? "#ff7b72" : "#b8bcbf" }}>
        {error ? `업데이트 실패: ${error} (기존 버전은 그대로 유지됩니다)`
          : stage.stage === "restart" ? "곧 Steam 화면이 다시 불러와집니다. 끝나면 메뉴를 다시 열어 주세요."
          : "창을 닫지 말고 잠시 기다려 주세요. 끝나면 Decky가 다시 시작되어 Steam 화면이 몇 초간 다시 불러와집니다."}
      </div>
      {done && (
        <Focusable style={{ marginTop: 12 }}>
          <DialogButton onClick={() => closeModal?.()}>닫기</DialogButton>
        </Focusable>
      )}
    </ModalRoot>
  );
}

function UpdateSection({ opt, upd, setUpd, toggle }: { opt: Options; upd: UpdateInfo | null; setUpd: (u: UpdateInfo) => void; toggle: (k: keyof Options, v: boolean) => void }) {
  const [busy, setBusy] = useState<"" | "check" | "install">("");
  const [msg, setMsg] = useState<string | null>(null);
  const check = async () => {
    setBusy("check"); setMsg(null);
    try { setUpd(await checkUpdate()); } finally { setBusy(""); }
  };
  const doInstall = () => {
    setBusy("install");
    showModal(<UpdateProgressModal version={upd?.latest ?? ""} onFail={(e) => { setMsg(`⚠ ${e}`); setBusy(""); }} />);
  };
  const newEntries = upd?.changelog?.length ? upd.changelog
    : upd?.available ? [{ version: upd.latest ?? "", notes: upd.notes ?? "", published: "", url: "" }] : [];
  const ask = () => showModal(
    <ConfirmModal strTitle={`v${upd?.latest}로 업데이트`} strOKButtonText="업데이트" strCancelButtonText="취소"
      strDescription={
        <div style={{ fontSize: 13 }}>
          <div style={{ marginBottom: 6 }}>현재 v{upd?.current} → 새 버전 v{upd?.latest}. 설정은 그대로 유지됩니다.</div>
          <div style={{ marginBottom: 10, padding: "6px 8px", borderRadius: 4, background: "rgba(255,180,84,0.15)", color: "#ffcf8a" }}>
            ⚠ 설치가 끝나면 Decky(플러그인 로더)가 다시 시작되어 <b>Steam 화면이 몇 초간 다시 불러와집니다</b>. 게임 중이라면 저장한 뒤 진행하세요.
          </div>
          <ChangeList entries={newEntries} />
        </div> as any
      }
      onOK={doInstall} />
  );
  const showLog = () => showModal(
    <ConfirmModal strTitle={upd?.available ? "새 버전 변경 내용" : `v${upd?.current} 변경 내용`} strOKButtonText="닫기" bAlertDialog
      strDescription={
        <div style={{ fontSize: 13 }}>
          {upd?.available ? <ChangeList entries={newEntries} />
            : upd?.current_notes ? <ChangeList entries={[upd.current_notes]} />
            : <div>이 버전의 릴리즈 노트를 찾지 못했습니다.</div>}
        </div> as any
      } />
  );
  const status = !upd ? "확인 전"
    : upd.error ? `⚠ ${upd.error}`
    : upd.available ? `새 버전 v${upd.latest} 있음`
    : upd.latest ? "최신 버전입니다" : "확인 전";
  return (
    <>
      <SubHead>업데이트</SubHead>
      <PanelSectionRow>
        <Field focusable label={`현재 v${upd?.current ?? "?"}`} description={upd?.repo ? `github.com/${upd.repo}` : undefined}>
          {status}
        </Field>
      </PanelSectionRow>
      {upd?.available && (
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={!!busy} onClick={ask}>⬆ v{upd.latest}로 업데이트</ButtonItem>
        </PanelSectionRow>
      )}
      {msg && <PanelSectionRow><Field focusable label={msg} /></PanelSectionRow>}
      {upd && !upd.error && (upd.available || upd.current_notes) && (
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={!!busy} onClick={showLog}>
            {upd.available ? `변경 내용 보기 (${newEntries.length}개 버전)` : "현재 버전 변경 내용"}
          </ButtonItem>
        </PanelSectionRow>
      )}
      <PanelSectionRow>
        <ButtonItem layout="below" disabled={!!busy} onClick={check}>{busy === "check" ? "확인 중…" : "지금 확인"}</ButtonItem>
      </PanelSectionRow>
      <PanelSectionRow>
        <ToggleField label="새 버전 자동 확인" description="6시간마다 GitHub 릴리즈를 확인하고, 새 버전이 있으면 알려 줍니다. 설치는 직접 눌러야 진행됩니다."
          checked={opt.update_check} onChange={(v) => toggle("update_check", v)} />
      </PanelSectionRow>
    </>
  );
}

function SettingsTab({ s, st, setS, upd, setUpd }: { s: Settings; st: Status | null; setS: (x: Settings | ((p: Settings | null) => Settings | null)) => void; upd: UpdateInfo | null; setUpd: (u: UpdateInfo) => void }) {
  const opt = s.options;
  const patchOpt = (p: Partial<Options>) => setS((prev) => prev && { ...prev, options: { ...prev.options, ...p } });
  const toggle = async (key: keyof Options, v: boolean | number | string) => setS(await setOption(key, v));
  const H = SubHead;
  return (
    <>
      <H>프로필</H>
      {s.game ? (
        <PanelSectionRow>
          <ToggleField label="이 게임 전용 설정" description={`${s.game.name ?? s.game.appid} 실행 중에는 팬·TDP 모두 이 설정을 사용합니다.`}
            checked={s.has_game_profile} onChange={async (v) => setS(await setGameProfile(v))} />
        </PanelSectionRow>
      ) : (
        <Warn label="게임별 설정" desc="게임 실행 중에 열면 그 게임 전용 팬·TDP 설정을 만들 수 있습니다." />
      )}
      <PanelSectionRow>
        <ToggleField label="충전 중 별도 설정" description={`현재: ${s.on_ac ? "충전 중" : "배터리"}. 게임 전용 설정이 있으면 그쪽이 우선합니다.`}
          checked={s.has_ac_profile} onChange={async (v) => setS(await setAcProfile(v))} />
      </PanelSectionRow>
      {s.game_profiles.map((g) => (
        <PanelSectionRow key={g.appid}>
          <ButtonItem label={g.name} layout="inline" onClick={async () => setS(await deleteGameProfile(g.appid))}>삭제</ButtonItem>
        </PanelSectionRow>
      ))}

      <H>TDP</H>
      <PanelSectionRow>
        <SliderField label="TDP 재적용 간격" description="펌웨어가 TDP를 되돌리는 기기(특히 충전 중)에서는 짧게 하세요. 충전기를 꽂거나 뺄 때는 간격과 관계없이 바로 다시 적용합니다."
          value={opt.tdp_interval} min={3} max={15} step={1} showValue valueSuffix="초"
          onChange={(v) => { patchOpt({ tdp_interval: v }); setOption("tdp_interval", v); }} />
      </PanelSectionRow>
      <PanelSectionRow>
        <SliderField label="TDP 슬라이더 최대값" description="기기가 감당할 수 있는 범위로 설정하세요. (Win Mini 8840U 권장 28~30W)" value={opt.tdp_max} min={15} max={40} step={1} showValue valueSuffix="W"
          onChange={(v) => { patchOpt({ tdp_max: v }); setOption("tdp_max", v); }} />
      </PanelSectionRow>

      <H>오버레이</H>
      <PanelSectionRow>
        <ToggleField label="성능 오버레이에 TDP·팬 표시"
          description="Steam 성능 오버레이에 'TDP 15W FAN 45%'를 추가합니다. (약 1초마다 갱신)"
          checked={opt.overlay} onChange={(v) => toggle("overlay", v)} />
      </PanelSectionRow>
      {opt.overlay && (
        <>
          <PanelSectionRow>
            <ToggleField label="레벨 1 (FPS)" description="FPS 옆에 한 줄로 표시" checked={opt.overlay_lv1} onChange={(v) => toggle("overlay_lv1", v)} />
          </PanelSectionRow>
          <PanelSectionRow>
            <ToggleField label="레벨 2 (가로 막대)" description="가로 막대 끝에 표시" checked={opt.overlay_lv2} onChange={(v) => toggle("overlay_lv2", v)} />
          </PanelSectionRow>
          <PanelSectionRow>
            <ToggleField label="레벨 3 (세로 상세)" description="TDP / FAN 두 줄로 표시" checked={opt.overlay_lv3} onChange={(v) => toggle("overlay_lv3", v)} />
          </PanelSectionRow>
          <PanelSectionRow>
            <OverlayItems opt={opt} st={st} onToggle={(k, v) => toggle(k, v)} />
          </PanelSectionRow>
          <PanelSectionRow>
            <OverlayOrder opt={opt} onChange={async (order) => setS(await setOverlayOrder(order))} />
          </PanelSectionRow>
          <PanelSectionRow>
            <ToggleField label="아이콘으로 짧게" description="TDP·FAN 같은 글자 대신 아이콘(⚡ ❄ 🌡 🔋 등)을 써서 줄 길이를 약 40% 줄입니다."
              checked={opt.overlay_icons} onChange={(v) => toggle("overlay_icons", v)} />
          </PanelSectionRow>
          <PanelSectionRow>
            <ToggleField label="큰 글자" description="TDP·FAN 글자를 FPS와 같은 크기로 키웁니다. (W, % 같은 작은 단위 글자도 함께 커짐)"
              checked={opt.overlay_large} onChange={(v) => toggle("overlay_large", v)} />
          </PanelSectionRow>
        </>
      )}
      {opt.overlay && st?.overlay?.error && <Warn label="⚠ 오버레이 설정 오류" desc={st.overlay.error} />}
      {opt.overlay && (st?.overlay?.skipped.length ?? 0) > 0 && (
        <Warn label="오버레이 일부 미적용"
          desc={`presets.conf에 직접 만든 레벨 ${st!.overlay!.skipped.join(", ")} 설정이 있어 건드리지 않았습니다.`} />
      )}

      <H>TDP 단축키</H>
      <PanelSectionRow>
        <ToggleField label="컨트롤러 버튼으로 TDP 조절"
          description={`게임 중 ${btnText(opt.hotkey_mods)}를 누른 채 ${btnText(opt.hotkey_inc)} 은 +1W, ${btnText(opt.hotkey_dec)} 은 −1W. 길게 누르면 연속 조절.`}
          checked={opt.hotkey} onChange={(v) => toggle("hotkey", v)} />
      </PanelSectionRow>
      {opt.hotkey && (
        <>
          {(["mods", "inc", "dec"] as CaptureKind[]).map((k) => (
            <PanelSectionRow key={k}>
              <ButtonItem layout="inline" label={CAPTURE_TITLE[k]}
                onClick={() => showModal(<CaptureModal kind={k} opt={opt} onSaved={(x) => setS(x)} />)}>
                {btnText(k === "mods" ? opt.hotkey_mods : k === "inc" ? opt.hotkey_inc : opt.hotkey_dec)}
              </ButtonItem>
            </PanelSectionRow>
          ))}
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={async () => setS(await resetHotkey())}>기본값으로 (L2 + R2, → +1W, ← −1W)</ButtonItem>
          </PanelSectionRow>
          <PanelSectionRow>
            <ToggleField label="변경 알림" description="바뀐 TDP를 화면 알림으로 표시합니다. 연속으로 바꾸면 이전 알림을 바로 교체합니다." checked={opt.hotkey_toast} onChange={(v) => toggle("hotkey_toast", v)} />
          </PanelSectionRow>
          {opt.hotkey_toast && (
            <PanelSectionRow>
              <SliderField label={`알림 표시 시간: ${(opt.hotkey_toast_ds / 10).toFixed(1)}초`} value={opt.hotkey_toast_ds} min={3} max={30} step={1}
                onChange={(v) => { patchOpt({ hotkey_toast_ds: v }); setOption("hotkey_toast_ds", v); }} />
            </PanelSectionRow>
          )}
          <PanelSectionRow>
            <Field focusable label="감지된 컨트롤러" description={st?.hotkey?.error ?? undefined}>
              {st?.hotkey?.devices?.length ? st.hotkey.devices.join(", ") : "없음"}
            </Field>
          </PanelSectionRow>
        </>
      )}

      <H>안전</H>
      <PanelSectionRow>
        <ToggleField label="과열 보호" description="코어 온도가 설정값을 넘으면 팬을 100%로 돌립니다." checked={opt.failsafe} onChange={(v) => toggle("failsafe", v)} />
      </PanelSectionRow>
      {opt.failsafe && (
        <PanelSectionRow>
          <SliderField label="과열 보호 온도" value={opt.failsafe_temp} min={80} max={100} step={1} showValue valueSuffix="°C"
            onChange={(v) => { patchOpt({ failsafe_temp: v }); setOption("failsafe_temp", v); }} />
        </PanelSectionRow>
      )}
      <PanelSectionRow>
        <ToggleField label="팬 멈춤 감지" description="30% 이상인데 6초간 0 RPM이면 EC 자동으로 되돌립니다." checked={opt.stall_check} onChange={(v) => toggle("stall_check", v)} />
      </PanelSectionRow>
      <PanelSectionRow>
        <ToggleField label="워치독" description="플러그인이 비정상 종료되면 10초 뒤 팬을 EC 자동으로 되돌립니다." checked={opt.watchdog} onChange={(v) => toggle("watchdog", v)} />
      </PanelSectionRow>

      <H>부팅</H>
      <PanelSectionRow>
        <ToggleField label="부팅 초기부터 팬 제어" description="Steam이 뜨기 전부터 저장된 팬 모드를 적용합니다. (BIOS·로고 구간은 불가)" checked={opt.early_boot} onChange={(v) => toggle("early_boot", v)} />
      </PanelSectionRow>
      {opt.early_boot && (
        <PanelSectionRow>
          <SliderField label="부팅 직후 초기 팬 속도" value={opt.boot_pwm} min={0} max={100} step={5} showValue valueSuffix="%"
            onChange={(v) => { patchOpt({ boot_pwm: v }); setOption("boot_pwm", v); }} />
        </PanelSectionRow>
      )}
      <PanelSectionRow>
        <ToggleField label="재부팅 시 팬 상태 유지" description="재부팅이면 GPD 로고부터 조용해집니다. (전원 끄기 후엔 효과 없음)" checked={opt.keep_on_shutdown} onChange={(v) => toggle("keep_on_shutdown", v)} />
      </PanelSectionRow>
      {opt.keep_on_shutdown && (
        <PanelSectionRow>
          <SliderField label="재부팅 중 팬 속도" value={opt.shutdown_pwm} min={30} max={100} step={5} showValue valueSuffix="%"
            onChange={(v) => { patchOpt({ shutdown_pwm: v }); setOption("shutdown_pwm", v); }} />
        </PanelSectionRow>
      )}
      {st?.early_error && <Warn label="⚠ 서비스 설치 오류" desc={st.early_error} />}

      <H>문제 해결</H>
      <PanelSectionRow>
        <ToggleField label="상세 로그" description="게임 전환, TDP 변경, 단축키 입력 등을 로그에 남깁니다. 끄면 오류·경고만 남깁니다."
          checked={opt.debug_log} onChange={(v) => toggle("debug_log", v)} />
      </PanelSectionRow>

      <UpdateSection opt={opt} upd={upd} setUpd={setUpd} toggle={(k, v) => toggle(k, v)} />
    </>
  );
}

// ---------------- main panel ----------------

function Content() {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [status, setStatus] = useState<Status | null>(null);
  const [history, setHistory] = useState<Sample[]>([]);
  const [tab, setTab] = useState<Tab>(lastTab);
  const [upd, setUpd] = useState<UpdateInfo | null>(null);
  const scopeKey = useRef<string>("");
  const settingsRef = useRef<Settings | null>(null);
  settingsRef.current = settings;

  useEffect(() => {
    let alive = true;
    try {
      const app = Router.MainRunningApp;
      setGame(app ? Number(app.appid) : 0, app?.display_name ?? "")
        .then((s) => alive && setSettings(s))
        .catch(() => getSettings().then((s) => alive && setSettings(s)));
    } catch {
      getSettings().then((s) => alive && setSettings(s));
    }
    const poll = async () => {
      try {
        const st = await getStatus();
        if (!alive) return;
        setStatus(st);
        const key = `${st.scope}|${st.game_name ?? ""}`;
        const cur = settingsRef.current?.config.tdp;
        const tdpMoved = cur && st.tdp && (st.tdp.watts !== cur.watts || st.tdp.enabled !== cur.enabled);
        if ((scopeKey.current && key !== scopeKey.current) || tdpMoved) setSettings(await getSettings());
        scopeKey.current = key;
      } catch {}
    };
    const pollHist = () => getHistory().then((h) => alive && setHistory(h)).catch(() => {});
    poll();
    pollHist();
    getUpdate().then((u) => alive && setUpd(u)).catch(() => {});
    const t1 = window.setInterval(poll, 1000);
    const t2 = window.setInterval(pollHist, 2000);
    return () => {
      alive = false;
      window.clearInterval(t1);
      window.clearInterval(t2);
    };
  }, []);

  if (!settings) return null;
  const changeTab = (t: Tab) => { lastTab = t; setTab(t); };
  const setS = setSettings as any;

  const onButton = (e: any) => {
    const b = e?.detail?.button;
    if (b !== GamepadButton.BUMPER_LEFT && b !== GamepadButton.BUMPER_RIGHT) return;
    const i = TAB_ORDER.indexOf(tab);
    const n = TAB_ORDER[(i + (b === GamepadButton.BUMPER_RIGHT ? 1 : TAB_ORDER.length - 1)) % TAB_ORDER.length];
    changeTab(n);
  };

  return (
    <Focusable onButtonDown={onButton} style={{ width: "100%" }}>
    <PanelSection>
      {/* Tabs first: the controller focuses the first focusable element, so the
          panel opens scrolled to the very top with the summary visible below. */}
      <PanelSectionRow>
        <TabBar tab={tab} onChange={changeTab} updateDot={!!upd?.available} />
      </PanelSectionRow>
      <PanelSectionRow>
        <Summary s={settings} st={status} />
      </PanelSectionRow>
      {status?.legacy_plugin && status.legacy_plugin.length > 0 && (
        <Warn label="⚠ 이전 버전 플러그인 발견" desc={`${status.legacy_plugin.join(", ")} 플러그인이 아직 설치되어 있습니다. 동시에 팬을 제어하므로 Decky에서 삭제하세요.`} />
      )}
      {status && !status.is_root && <Warn label="⚠ root 권한 없음" desc="플러그인이 root로 실행되지 않아 팬·TDP를 제어할 수 없습니다." />}
      {tab === "fan" && <FanTab s={settings} st={status} history={history} setS={setS} />}
      {tab === "tdp" && <TdpTab s={settings} st={status} history={history} setS={setS} />}
      {tab === "settings" && <SettingsTab s={settings} st={status} setS={setS} upd={upd} setUpd={setUpd} />}
    </PanelSection>
    </Focusable>
  );
}

// ---------------- game tracking ----------------

const pushRunningGame = () => {
  try {
    const app = Router.MainRunningApp;
    setGame(app ? Number(app.appid) : 0, app?.display_name ?? "").catch(() => {});
  } catch {}
};

let lastToast: { dismiss: () => void } | null = null;
const onHotkey = (res: { watts: number; scope: string; at_limit: boolean; toast_ms?: number }) => {
  const where = res.scope === "game" ? "게임 설정" : res.scope === "ac" ? "충전 중 설정" : "기본 설정";
  // replace the previous toast instead of queueing behind it
  try { lastToast?.dismiss(); } catch {}
  lastToast = toaster.toast({
    title: `TDP ${res.watts}W${res.at_limit ? " (한계)" : ""}`,
    body: where,
    duration: res.toast_ms ?? 1000,
    playSound: false,
    showNewIndicator: false,
    icon: <FaFan />,
  });
};

const onUpdate = (u: { current: string; latest: string }) => {
  toaster.toast({ title: `GPD TDP Fan v${u.latest} 업데이트`, body: "··· → GPD TDP·팬 제어 → 설정 탭에서 설치할 수 있습니다.", duration: 6000, icon: <FaFan /> });
};

const announceUpdated = async () => {
  try {
    const u = await getUpdate();
    if (u.just_updated_from) {
      toaster.toast({ title: `GPD TDP Fan v${u.current} 업데이트 완료`, body: `v${u.just_updated_from} → v${u.current} · 설정 탭에서 변경 내용을 볼 수 있습니다.`, duration: 6000, icon: <FaFan /> });
      await ackUpdated();
    }
  } catch {}
};

export default definePlugin(() => {
  pushRunningGame();
  window.setTimeout(announceUpdated, 3000);
  addEventListener("tdp_hotkey", onHotkey);
  addEventListener("update_available", onUpdate);
  let reg: { unregister: () => void } | undefined;
  try {
    reg = SteamClient.GameSessions.RegisterForAppLifetimeNotifications(() => {
      window.setTimeout(pushRunningGame, 1500);
    });
  } catch {}
  return {
    name: "GPD TDP·팬 제어",
    titleView: <div className={staticClasses.Title}>GPD TDP·팬 제어</div>,
    content: <Content />,
    icon: <FaFan />,
    onDismount() {
      reg?.unregister();
      removeEventListener("tdp_hotkey", onHotkey);
      removeEventListener("update_available", onUpdate);
    },
  };
});
