import { createContext, useCallback, useContext, useState, type CSSProperties, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { daysAgo, today } from "./api";
import styles from "./page.module.css";

export type ChartPoint = { label: string; value: number | null; note?: string; anomaly?: boolean };

// 기간·새로고침 같은 화면 조작은 레이아웃의 제목 줄에 그린다(DOM 순서도 화면과 같게).
export const HeaderSlot = createContext<HTMLElement | null>(null);

const PRESETS = [["오늘", 0], ["7일", 6], ["30일", 29]] as const;

export function PeriodControls({ from, to, busy, onChange, onRefresh }: { from: string; to: string; busy: boolean; onChange: (range: Record<string, string>) => void; onRefresh: () => void }) {
  const slot = useContext(HeaderSlot);
  return slot && createPortal(<>
    <div className={styles.seg} role="group" aria-label="기간">
      {PRESETS.map(([label, days]) => <button key={label} type="button" aria-pressed={from === daysAgo(days) && to === today()} onClick={() => onChange({ from: daysAgo(days), to: today() })}>{label}</button>)}
    </div>
    <label>시작 <input type="date" value={from} onChange={event => onChange({ from: event.target.value })} /></label>
    <label>종료 <input type="date" value={to} onChange={event => onChange({ to: event.target.value })} /></label>
    {/* disabled는 초점을 body로 떨어뜨리므로 aria-disabled로 막는다. */}
    <button type="button" aria-disabled={busy} onClick={() => { if (!busy) onRefresh(); }}>새로고침</button>
  </>, slot);
}

// 글자 폭 추정(ch 단위): 점·쉼표는 좁고 한글은 두 배.
const units = (text: string) => [...text].reduce((sum, char) => sum + (".,".includes(char) ? 0.5 : char > "\u2e7f" ? 2 : 1), 0);

// HTML bar chart shared by overview and ops. Text is HTML (12px) so it never scales with the width;
// hover shows each value, and "표로 보기" gives keyboard and touch users the same numbers.
export function BarChart({ points, format, label }: { points: ChartPoint[]; format: (value: number | null) => string; label: string }) {
  // 값 글자가 겹치는지는 실제 폭으로 판단한다. 재기 전에는 가장 좁은 화면(390px)으로 본다.
  const [width, setWidth] = useState(350);
  const measure = useCallback((node: HTMLDivElement) => {
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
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
  // 최댓값·마지막 값(과 이상 표시)만 자기 막대 바로 위에 적는다.
  const texts = points.map((point, index) =>
    [point.anomaly ? "!" : "", (index === peak && point.value) || index === last ? format(point.value) : ""].filter(Boolean).join(" "));
  // 마지막 값이 더 높은 막대를 덮거나 최댓값 글자와 겹칠 때만 최댓값 위로 올리고, 막대가 촘촘하면 생략한다.
  let lastBottom: string | null = `calc(${height(last)}% + 2px)`;
  if (last !== peak && texts[peak]) {
    const slot = width / count, bar = Math.min(48, slot * 0.6);
    const half = (index: number) => units(texts[index]) * 3.4; // 12px 숫자 폭 약 6.8px의 절반
    const centre = (index: number) => Math.min(Math.max((index + 0.5) * slot, half(index)), width - half(index));
    const above = (index: number) => (height(index) - height(last)) * 1.5; // .plot 높이 150px
    const coversBar = points.some((_, index) => above(index) > 2 && centre(last) - half(last) < (index + 0.5) * slot + bar / 2);
    const hitsPeak = centre(last) - centre(peak) < half(last) + half(peak) + 4 && above(peak) < 18;
    if (coversBar || hitsPeak) lastBottom = slot < 40 ? null : "calc(100% + 20px)";
  }
  const marks = points.flatMap((point, index) => {
    const bottom = index === last ? lastBottom : `calc(${height(index)}% + 2px)`;
    return texts[index] && bottom ? [{ index, text: texts[index], anomaly: point.anomaly, bottom }] : [];
  });
  return <>
    <div ref={measure} className={styles.plot} role="img" aria-label={label}>
      {points.map((point, index) => <div key={point.label + index} className={styles.slot} title={describe(point)}>
        {!!point.value && <span className={point.anomaly ? styles.barAnomaly : styles.barFill} style={{ height: `${height(index)}%` }} />}
      </div>)}
      {marks.map(mark => <span key={mark.index} className={mark.anomaly ? `${styles.chartValue} ${styles.warn}` : styles.chartValue} style={{ ...place(mark.index, mark.text), bottom: mark.bottom }}>{mark.text}</span>)}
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

// Horizontally scrolling table, keyboard-reachable like the /admin member table.
export function Table({ label, children }: { label: string; children: ReactNode }) {
  return <div className={styles.table} role="region" aria-label={label} tabIndex={0}><table>{children}</table></div>;
}
