export type Response = "step" | "linear" | "instant";
export interface Point { temp: number; speed: number }
export interface Sample { t: number; edge: number | null; tctl: number | null; pct: number | null; rpm: number | null; soc?: number | null }

// ---------------- charts ----------------

export const C_TEMP = "#ff9f43";
export const C_FAN = "#1a9fff";
export const C_GRID = "rgba(255,255,255,0.12)";
export const C_TEXT = "rgba(255,255,255,0.55)";

export function CurveGraph({ points, response, temp, pct }: {
  points: Point[]; response: Response; temp?: number | null; pct?: number | null;
}) {
  const W = 260, H = 120, L = 26, R = 6, T = 6, B = 18;
  const tMin = 30, tMax = 100;
  const x = (t: number) => L + ((Math.min(tMax, Math.max(tMin, t)) - tMin) / (tMax - tMin)) * (W - L - R);
  const y = (v: number) => T + (1 - v / 100) * (H - T - B);
  const pts = [...points].sort((a, b) => a.temp - b.temp);
  let d = `M ${x(tMin)} ${y(pts[0].speed)} L ${x(pts[0].temp)} ${y(pts[0].speed)}`;
  for (let i = 1; i < pts.length; i++) {
    if (response === "step") d += ` L ${x(pts[i].temp)} ${y(pts[i - 1].speed)}`;
    d += ` L ${x(pts[i].temp)} ${y(pts[i].speed)}`;
  }
  d += ` L ${x(tMax)} ${y(pts[pts.length - 1].speed)}`;
  return (
    <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", display: "block" }}>
      {[0, 50, 100].map((v) => (
        <g key={v}>
          <line x1={L} x2={W - R} y1={y(v)} y2={y(v)} stroke={C_GRID} strokeWidth={1} />
          <text x={L - 4} y={y(v) + 3} fontSize={8} fill={C_TEXT} textAnchor="end">{v}%</text>
        </g>
      ))}
      {[40, 60, 80, 100].map((t) => (
        <text key={t} x={x(t)} y={H - 5} fontSize={8} fill={C_TEXT} textAnchor={t === tMax ? "end" : "middle"}>{t}°</text>
      ))}
      <path d={d} fill="none" stroke={C_FAN} strokeWidth={2} />
      {pts.map((p) => <circle key={p.temp} cx={x(p.temp)} cy={y(p.speed)} r={2.5} fill={C_FAN} />)}
      {temp != null && (
        <>
          <line x1={x(temp)} x2={x(temp)} y1={T} y2={H - B} stroke={C_TEMP} strokeWidth={1} strokeDasharray="3 2" />
          {pct != null && <circle cx={x(temp)} cy={y(pct)} r={4} fill={C_TEMP} stroke="#000" strokeWidth={1} />}
        </>
      )}
    </svg>
  );
}

export function HistoryGraph({ samples, junction }: { samples: Sample[]; junction: boolean }) {
  const W = 260, H = 110, L = 26, R = 26, T = 6, B = 16;
  if (samples.length < 2) {
    return <div style={{ fontSize: 12, color: C_TEXT }}>기록을 모으는 중입니다…</div>;
  }
  const t1 = samples[samples.length - 1].t, t0 = t1 - 300;
  const x = (t: number) => L + ((t - t0) / 300) * (W - L - R);
  const yT = (v: number) => T + (1 - (Math.min(100, Math.max(30, v)) - 30) / 70) * (H - T - B);
  const maxRpm = Math.max(6500, ...samples.map((s) => s.rpm ?? 0));
  const yF = (v: number) => T + (1 - Math.min(1, Math.max(0, v / maxRpm))) * (H - T - B);
  const line = (get: (s: Sample) => number | null, f: (v: number) => number) => {
    let d = "", pen = false;
    for (const s of samples) {
      if (s.t < t0) continue;
      const v = get(s);
      if (v == null) { pen = false; continue; }
      d += `${pen ? "L" : "M"} ${x(s.t).toFixed(1)} ${f(v).toFixed(1)} `;
      pen = true;
    }
    return d;
  };
  return (
    <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", display: "block" }}>
      {[40, 70, 100].map((v) => (
        <g key={v}>
          <line x1={L} x2={W - R} y1={yT(v)} y2={yT(v)} stroke={C_GRID} strokeWidth={1} />
          <text x={L - 4} y={yT(v) + 3} fontSize={8} fill={C_TEMP} textAnchor="end">{v}°</text>
        </g>
      ))}
      {[0, maxRpm / 2, maxRpm].map((v) => (
        <text key={v} x={W - R + 3} y={yF(v) + 3} fontSize={7} fill={C_FAN}>{(v / 1000).toFixed(1)}k</text>
      ))}
      <path d={line((s) => (junction ? s.tctl ?? s.edge : s.edge), yT)} fill="none" stroke={C_TEMP} strokeWidth={1.5} />
      <path d={line((s) => s.rpm, yF)} fill="none" stroke={C_FAN} strokeWidth={1.5} />
      <text x={L} y={H - 3} fontSize={8} fill={C_TEXT}>5분 전</text>
      <text x={W - R} y={H - 3} fontSize={8} fill={C_TEXT} textAnchor="end">지금</text>
    </svg>
  );
}


export const C_POWER = "#7bd88f";

/** SoC power over the last 5 minutes, with the applied TDP as a dashed line. */
export function PowerGraph({ samples, tdp, max }: { samples: Sample[]; tdp?: number | null; max: number }) {
  const W = 260, H = 100, L = 26, R = 6, T = 6, B = 16;
  if (samples.length < 2) {
    return <div style={{ fontSize: 12, color: C_TEXT }}>기록을 모으는 중입니다…</div>;
  }
  const t1 = samples[samples.length - 1].t, t0 = t1 - 300;
  const top = Math.max(max, ...samples.map((s) => s.soc ?? 0));
  const yMax = Math.ceil(top / 10) * 10;
  const x = (t: number) => L + ((t - t0) / 300) * (W - L - R);
  const y = (v: number) => T + (1 - Math.min(1, Math.max(0, v / yMax))) * (H - T - B);
  let d = "", pen = false;
  for (const s of samples) {
    if (s.t < t0) continue;
    if (s.soc == null) { pen = false; continue; }
    d += `${pen ? "L" : "M"} ${x(s.t).toFixed(1)} ${y(s.soc).toFixed(1)} `;
    pen = true;
  }
  const ticks = [0, yMax / 2, yMax];
  return (
    <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", display: "block" }}>
      {ticks.map((v) => (
        <g key={v}>
          <line x1={L} x2={W - R} y1={y(v)} y2={y(v)} stroke={C_GRID} strokeWidth={1} />
          <text x={L - 4} y={y(v) + 3} fontSize={8} fill={C_TEXT} textAnchor="end">{v}W</text>
        </g>
      ))}
      {tdp != null && (
        <>
          <line x1={L} x2={W - R} y1={y(tdp)} y2={y(tdp)} stroke={C_TEMP} strokeWidth={1} strokeDasharray="4 3" />
          <text x={W - R} y={y(tdp) - 3} fontSize={8} fill={C_TEMP} textAnchor="end">TDP {tdp}W</text>
        </>
      )}
      <path d={d} fill="none" stroke={C_POWER} strokeWidth={1.5} />
      <text x={L} y={H - 3} fontSize={8} fill={C_TEXT}>5분 전</text>
      <text x={W - R} y={H - 3} fontSize={8} fill={C_TEXT} textAnchor="end">지금</text>
    </svg>
  );
}
