import { createContext, useContext, type CSSProperties, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { daysAgo, today } from "./api";
import styles from "./page.module.css";

export type ChartPoint = { label: string; value: number | null; note?: string; anomaly?: boolean };

// 기간·새로고침 같은 화면 조작은 레이아웃의 제목 줄에 그린다(DOM 순서도 화면과 같게).
export const HeaderSlot = createContext<HTMLElement | null>(null);
export function HeaderActions({ children }: { children: ReactNode }) {
  const slot = useContext(HeaderSlot);
  return slot ? createPortal(children, slot) : null;
}

const PRESETS = [["오늘", 0], ["7일", 6], ["30일", 29]] as const;

export function PeriodControls({ from, to, busy, onChange, onRefresh }: { from: string; to: string; busy: boolean; onChange: (range: Record<string, string>) => void; onRefresh: () => void }) {
  return <HeaderActions>
    <div className={styles.seg} role="group" aria-label="기간">
      {PRESETS.map(([label, days]) => <button key={label} type="button" aria-pressed={from === daysAgo(days) && to === today()} onClick={() => onChange({ from: daysAgo(days), to: today() })}>{label}</button>)}
    </div>
    <label>시작 <input type="date" value={from} onChange={event => onChange({ from: event.target.value })} /></label>
    <label>종료 <input type="date" value={to} onChange={event => onChange({ to: event.target.value })} /></label>
    <button type="button" disabled={busy} onClick={onRefresh}>새로고침</button>
  </HeaderActions>;
}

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
  const place = (index: number): CSSProperties => {
    const middle = (index + 0.5) / count;
    if (middle < 0.1) return { left: `${index / count * 100}%` };
    if (middle > 0.9) return { right: `${(count - 1 - index) / count * 100}%` };
    return { left: `${middle * 100}%`, transform: "translateX(-50%)" };
  };
  // 최댓값·마지막 값(과 이상 표시)만 막대 위에 적는다. 둘이 가까우면 마지막 값을 한 줄 위로 올린다.
  const marks = points.flatMap((point, index) => {
    const value = (index === peak && point.value) || index === last ? format(point.value) : "";
    const text = [point.anomaly ? "!" : "", value].filter(Boolean).join(" ");
    const lifted = index === last && last !== peak && Math.abs(last - peak) <= every;
    return text ? [{ index, text, anomaly: point.anomaly, bottom: lifted ? "calc(100% + 18px)" : `calc(${height(index)}% + 2px)` }] : [];
  });
  return <>
    <div className={styles.chart}>
      <div className={styles.plot} role="img" aria-label={label}>
        {points.map((point, index) => <div key={point.label + index} className={styles.slot} title={describe(point)}>
          {!!point.value && <span className={point.anomaly ? styles.barAnomaly : styles.barFill} style={{ height: `${height(index)}%` }} />}
        </div>)}
        {marks.map(mark => <span key={mark.index} className={mark.anomaly ? `${styles.chartValue} ${styles.warn}` : styles.chartValue} style={{ ...place(mark.index), bottom: mark.bottom }}>{mark.text}</span>)}
      </div>
      <div className={styles.axis} aria-hidden="true">
        {points.map((point, index) => index % every === 0 && <span key={point.label + index} style={place(index)}>{point.label}</span>)}
      </div>
    </div>
    <details className={styles.asTable}>
      <summary>표로 보기</summary>
      <Table label={label}><thead><tr><th>구간</th><th>값</th><th>비고</th></tr></thead><tbody>
        {points.map((point, index) => <tr key={point.label + index}><td>{point.label}</td><td>{format(point.value)}</td><td>{point.note || (point.anomaly ? "이상" : "")}</td></tr>)}
      </tbody></Table>
    </details>
  </>;
}

// Horizontally scrolling table, keyboard-reachable like the /admin member table.
export function Table({ label, children }: { label: string; children: ReactNode }) {
  return <div className={styles.table} role="region" aria-label={label} tabIndex={0}><table>{children}</table></div>;
}
