import { createContext, useContext, useState, type CSSProperties, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { daysAgo, fmtNum, rangeProblem, today, validRange } from "./api";
import { PROMPT_LABELS, promptLabel } from "@/lib/tool-labels";
import styles from "./page.module.css";

export type ChartPoint = { label: string; value: number | null; note?: string; anomaly?: boolean; muted?: boolean };

// 기간·새로고침 같은 화면 조작은 레이아웃의 제목 줄에 그린다(DOM 순서도 화면과 같게).
export const HeaderSlot = createContext<HTMLElement | null>(null);

const PRESETS = [["오늘", 0], ["7일", 6], ["30일", 29]] as const;

export function PeriodControls({ from, to, busy, onChange, onRefresh, inline }: {
  from: string; to: string; busy: boolean; onChange: (range: Record<string, string>) => void; onRefresh: () => void; inline?: boolean;
}) {
  const slot = useContext(HeaderSlot);
  // 좁은 화면에서는 날짜 칸을 접고, 직접 고른 기간일 때만 펼쳐 둔다.
  const [datesOpen, setDatesOpen] = useState<boolean | null>(null);
  // 날짜 칸은 치는 중에도 값을 낸다. 치는 값은 따로 들고 있다가 서버가 받는 기간일 때만 적용한다.
  const [draft, setDraft] = useState({ from, to });
  const [seen, setSeen] = useState(`${from}~${to}`);
  if (seen !== `${from}~${to}`) { setSeen(`${from}~${to}`); setDraft({ from, to }); }
  // 안 먹는 값은 날짜 칸을 벗어난 뒤에 안내한다. 연도를 치는 중에 깜빡이지 않게.
  const [left, setLeft] = useState(false);
  const problem = left ? rangeProblem(draft.from, draft.to) : "";
  const described = problem ? "period-problem" : undefined;
  const showDates = datesOpen ?? !PRESETS.some(([, days]) => from === daysAgo(days) && to === today());
  const type = (patch: Partial<typeof draft>) => {
    const range = { ...draft, ...patch };
    setDatesOpen(true); setDraft(range); setLeft(false);
    if (validRange(range.from, range.to)) onChange(range);
  };
  const preset = (days: number) => { const range = { from: daysAgo(days), to: today() }; setDraft(range); onChange(range); };
  const picker = <>
    <div className={styles.seg} role="group" aria-label="기간">
      {PRESETS.map(([label, days]) => <button key={label} type="button" aria-pressed={from === daysAgo(days) && to === today()} onClick={() => preset(days)}>{label}</button>)}
    </div>
    <button type="button" className={styles.dateToggle} aria-expanded={showDates} onClick={() => setDatesOpen(!showDates)}>날짜 지정</button>
    <div className={showDates ? styles.dates : styles.datesFolded}>
      <label>시작 <input type="date" min="2020-01-01" max={today()} value={draft.from} aria-describedby={described} onBlur={() => setLeft(true)} onChange={event => type({ from: event.target.value })} /></label>
      <label>종료 <input type="date" min="2020-01-01" max={today()} value={draft.to} aria-describedby={described} onBlur={() => setLeft(true)} onChange={event => type({ to: event.target.value })} /></label>
      {problem && <span id="period-problem" role="alert" className={styles.dateProblem}>{problem}</span>}
    </div>
  </>;
  // disabled는 초점을 body로 떨어뜨리므로 aria-disabled로 막는다.
  const refresh = <button type="button" aria-disabled={busy} onClick={() => { if (!busy) onRefresh(); }}>새로고침</button>;
  // 알림 탭은 기간을 그래프 옆에 두고 새로고침만 제목 줄에 둔다.
  if (inline) return <>{slot && createPortal(refresh, slot)}<div className={styles.headerActions}>{picker}</div></>;
  return slot && createPortal(<>{picker}{refresh}</>, slot);
}

export const width = (value: number, max: number) => ({ width: `${max ? value / max * 100 : 0}%` });

export function Counts({ rows, label, total }: { rows: { name: string; calls: number }[]; label: (name: string) => string; total?: number }) {
  const most = total ?? Math.max(0, ...rows.map(row => row.calls));
  return <ul className={styles.rows}>{rows.map(row => <li key={row.name}>
    <span>{label(row.name)}</span>
    <div className={styles.bar}><span style={width(row.calls, most)} /></div>
    <span>{total == null ? `${fmtNum(row.calls)}회` : `${fmtNum(row.calls)}/${fmtNum(total)}`}</span>
  </li>)}</ul>;
}

// 글자 폭 추정(ch 단위): 점·쉼표는 좁고 한글은 두 배.
const units = (text: string) => [...text].reduce((sum, char) => sum + (".,".includes(char) ? 0.5 : char > "\u2e7f" ? 2 : 1), 0);

// HTML bar chart shared by overview and ops. Text is HTML (12px) so it never scales with the width;
// hover shows each value, and "표로 보기" gives keyboard and touch users the same numbers.
export function BarChart({ points, format, label }: { points: ChartPoint[]; format: (value: number | null) => string; label: string }) {
  if (!points.some(point => point.value != null)) return <p className={styles.muted}>표시할 데이터가 없어요.</p>;
  const count = points.length, every = Math.ceil(count / 4);
  const max = Math.max(0, ...points.map(point => point.value ?? 0)) || 1;
  const peak = points.reduce((best, point, index) => (point.value ?? 0) > (points[best].value ?? 0) ? index : best, 0);
  const last = points.reduce((found, point, index) => point.value != null ? index : found, -1);
  const height = (index: number) => (points[index].value ?? 0) / max * 100;
  const describe = (point: ChartPoint) => `${point.label} · ${format(point.value)}${point.note ? ` · ${point.note}` : ""}`;
  // 막대 중심에 두되 그림 밖으로 나가지 않게 양 끝에서만 안쪽으로 민다.
  const place = (index: number, text: string): CSSProperties => {
    const half = units(text) / 2;
    return { left: `clamp(${half}ch, ${(index + 0.5) / count * 100}%, 100% - ${half}ch)`, transform: "translateX(-50%)" };
  };
  // 값은 자기 막대 바로 위에 적는다. 최댓값·이상 표시는 늘, 마지막 값은 7개 이하일 때만(390px에서 칸 50px, 글자 47px).
  // ponytail: 겹침을 재지 않는다. 글자가 칸보다 넓으면(긴 값, 촘촘한 이상 표시) 이웃과 겹칠 수 있고, 값은 "표로 보기"에 있다.
  const marks = points.flatMap((point, index) => {
    const value = (index === peak && point.value) || (index === last && count <= 7) ? format(point.value) : "";
    const text = [point.anomaly ? "!" : "", value].filter(Boolean).join(" ");
    return text ? [{ index, text, anomaly: point.anomaly }] : [];
  });
  return <>
    <div className={styles.plot} role="img" aria-label={label}>
      {points.map((point, index) => <div key={point.label + index} className={styles.slot} title={describe(point)}>
        {point.value != null && <span className={point.anomaly ? styles.barAnomaly : point.muted ? styles.barMuted : styles.barFill} style={{ height: `${height(index)}%` }} />}
      </div>)}
      {marks.map(mark => <span key={mark.index} className={mark.anomaly ? `${styles.chartValue} ${styles.warn}` : styles.chartValue} style={{ ...place(mark.index, mark.text), bottom: `calc(${height(mark.index)}% + 2px)` }}>{mark.text}</span>)}
    </div>
    <div className={styles.axis} aria-hidden="true">
      {points.map((point, index) => index % every === 0 && <span key={point.label + index} style={place(index, point.label)}>{point.label}</span>)}
    </div>
    <details className={styles.asTable}>
      <summary>표로 보기</summary>
      <Table label={label}><thead><tr><th>구간</th><th>값</th><th>비고</th></tr></thead><tbody>
        {points.map((point, index) => <tr key={point.label + index}><td>{point.label}</td><td>{format(point.value)}</td><td>{point.note || (point.anomaly ? "이상" : "")}</td></tr>)}
      </tbody></Table>
    </details>
  </>;
}

// 한국어 이름을 먼저, 원래 이름은 아래 작은 글자로. 모르는 이름은 원래 이름만. short 는 에이전트 이름을 뺀다(묶음 제목이 있을 때).
export function PromptName({ name, suffix, short }: { name: string; suffix?: string; short?: boolean }) {
  const label = short ? PROMPT_LABELS[name]?.title ?? name : promptLabel(name);
  return <>{label}{suffix}{label !== name && <small className={styles.promptId}>{name}</small>}</>;
}

// Horizontally scrolling table, keyboard-reachable like the /admin member table.
export function Table({ label, children }: { label: string; children: ReactNode }) {
  return <div className={styles.table} role="region" aria-label={label} tabIndex={0}><table>{children}</table></div>;
}
