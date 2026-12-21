import type { ReactNode } from "react";
import styles from "./page.module.css";

export type ChartPoint = { label: string; value: number | null; note?: string; anomaly?: boolean };

// Minimal SVG bar chart shared by overview and ops: max gridline, sparse x labels, <title> per bar, sr-only table.
export function BarChart({ points, format, label }: { points: ChartPoint[]; format: (value: number | null) => string; label: string }) {
  if (!points.length) return <p className={styles.muted}>표시할 데이터가 없어요.</p>;
  const max = Math.max(0, ...points.map(point => point.value || 0)) || 1;
  const step = 380 / points.length, width = Math.min(16, Math.max(2, step * 0.7)), every = Math.ceil(points.length / 7);
  const x = (index: number) => 16 + index * step + step / 2;
  const describe = (point: ChartPoint) => `${point.label} · ${format(point.value)}${point.note ? ` · ${point.note}` : ""}`;
  return <>
    <svg viewBox="0 0 400 140" role="img" aria-label={label} width="100%" height="160">
      <line x1="16" x2="396" y1="10" y2="10" stroke="#cbd5e1" strokeDasharray="3 3" />
      <text x="16" y="7" fontSize="9" fill="#65758d">{format(max)}</text>
      {points.map((point, index) => {
        const h = point.value == null ? 0 : Math.max(2, (point.value / max) * 100);
        return <g key={point.label + index}>
          <title>{describe(point)}</title>
          <rect x={x(index) - width / 2} y={110 - h} width={width} height={h} style={{ fill: point.anomaly ? "#c2410c" : "var(--blue)" }} />
          {point.anomaly && <text x={x(index)} y={106 - h} textAnchor="middle" fontSize="9" fontWeight="700" fill="#c2410c">!</text>}
          {index % every === 0 && <text x={x(index)} y="126" textAnchor="middle" fontSize="9" fill="#65758d">{point.label}</text>}
        </g>;
      })}
    </svg>
    <table className={styles.srOnly}><caption className={styles.srOnly}>{label}</caption><thead><tr><th>구간</th><th>값</th><th>비고</th></tr></thead><tbody>
      {points.map((point, index) => <tr key={point.label + index}><td>{point.label}</td><td>{format(point.value)}</td><td>{point.note || (point.anomaly ? "이상" : "")}</td></tr>)}
    </tbody></table>
  </>;
}

// Horizontally scrolling table, keyboard-reachable like the /admin member table.
export function Table({ label, children }: { label: string; children: ReactNode }) {
  return <div className={styles.table} role="region" aria-label={label} tabIndex={0}><table>{children}</table></div>;
}
