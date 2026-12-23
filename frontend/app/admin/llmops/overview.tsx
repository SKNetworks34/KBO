"use client";

import Link from "next/link";
import { useState } from "react";
import { dayLabel, fmtCost, fmtMs, fmtNum } from "./api";
import { BarChart, Table, width } from "./ui";
import { agentLabel, capabilityLabel, toolLabel } from "@/lib/tool-labels";
import styles from "./page.module.css";

type SpanStat = { name: string; label: string; calls: number; cost: number; p50_latency_ms: number | null; p95_latency_ms: number | null };
type Series = { t: string; traces: number; cost: number; tokens: number; errors: number; p95_latency_ms?: number; cache_ratio?: number | null };
export type Overview = {
  traces: number; llm_calls: number; input_tokens: number; output_tokens: number; total_tokens: number;
  cache_tokens: number; cache_creation_tokens: number; cache_ratio: number; cost: number; latency_p50_ms: number | null; latency_p95_ms: number | null;
  cache_saving?: { saved: number | null; calls: number; skipped: number } | null;
  errors: number; models: { model: string; cost: number; tokens: number; calls: number }[];
  jev_reject_rate: number | null; jev_total: number; jev_rejected: number;
  jev_capabilities: { name: string; calls: number; rejected: number }[]; thumbs_up: number; thumbs_down: number;
  review_queue_pending: number; truncated: boolean; langfuse_url: string;
  series?: Series[];
  agents?: SpanStat[];
  tools?: SpanStat[];
  course_paths?: { direct_key: string; request_key: string; direct: { count: number; p50_ms: number | null }; general: { count: number; p50_ms: number | null } };
};

export const pct = (value: number | null) => value == null ? "—" : `${Math.round(value * 1000) / 10}%`;
const TRENDS = {
  cost: { label: "비용", chart: "비용", format: fmtCost, pick: (point: Series) => point.cost },
  traces: { label: "대화", chart: "대화", format: fmtNum, pick: (point: Series) => point.traces },
  latency: { label: "응답 시간", chart: "느릴 때(20번 중 1번)", format: fmtMs, pick: (point: Series) => point.p95_latency_ms },
  cache: { label: "캐시", chart: "캐시 적중률", format: pct, pick: (point: Series) => point.cache_ratio },
};
const TOOL_LIMIT = 6;
export const share = (cost: number, total: number) => !total ? "—" : cost && cost / total < 0.005 ? "<1%" : `${Math.round(cost / total * 100)}%`;
// Series timestamps carry a +09:00 offset; daily buckets start at 00:00 so only the date is shown.
const seriesLabel = (t: string, daily: boolean) => daily ? dayLabel(t) : `${+t.slice(8, 10)}일 ${t.slice(11, 13)}시`;

export function OverviewPanel({ data, from, to }: { data: Overview; from: string; to: string }) {
  const [trend, setTrend] = useState<keyof typeof TRENDS>("cost");
  const range = `from=${from}&to=${to}`;
  const saving = data.cache_saving;
  // 단가를 알 수 없는 호출은 빼고 센다. 캐시를 쓴 호출이 없으면 적지 않는다.
  const saved = !saving ? "" : saving.saved == null ? "아낀 금액 계산 안 함(단가 없음)"
    : `아낀 금액(추정) ${saving.saved < 0 ? "-" : ""}${fmtCost(Math.abs(saving.saved))}${saving.skipped ? ` · ${fmtNum(saving.skipped)}건 제외` : ""}`;
  const series = data.series || [];
  const daily = series.every(point => point.t.slice(11, 13) === "00");
  const { chart, format, pick } = TRENDS[trend];
  const agents = [...(data.agents || [])].sort((a, b) => b.cost - a.cost);
  const spent = agents.reduce((sum, row) => sum + row.cost, 0);
  const agentNames = new Set(agents.map(row => row.name));
  const tools = (data.tools || []).filter(row => !agentNames.has(row.name));
  const mostCalls = Math.max(0, ...tools.map(row => row.calls));
  // 거절한 대화는 질문 종류를 고르지 않아 "(없음)"에 모이므로 그 몫은 "답변 거절"로 부른다.
  const kinds = data.jev_capabilities.flatMap(row => row.name !== "(없음)" ? [row]
    : [{ name: "답변 거절", calls: row.rejected, rejected: row.rejected }, { ...row, calls: row.calls - row.rejected, rejected: 0 }].filter(item => item.calls > 0));
  const mostAsked = Math.max(0, ...kinds.map(row => row.calls));
  // 좋고 나쁨의 기준은 정한 것이 없어 건수가 있는지만 말한다. 건수는 겹칠 수 있어 합치지 않는다.
  const review = data.review_queue_pending > 0 || data.thumbs_down > 0;
  const verdict = !data.traces ? "이 기간에는 대화가 없어요."
    : `${data.errors ? "오류가 있어요." : data.truncated ? "확인한 범위에는 오류가 없어요." : "오류는 없어요."}${review ? " 확인할 대화가 있어요." : data.errors ? "" : " 지금 할 일도 없어요."}`;
  const todos = [
    [data.errors, `/admin/llmops?tab=traces&error=true&${range}`, `오류 ${fmtNum(data.errors)}건 보기`],
    [data.review_queue_pending, "/admin/llmops/evals", `검수 ${fmtNum(data.review_queue_pending)}건`],
    [data.thumbs_down, `/admin/llmops?tab=traces&feedback=down&${range}`, `아쉬워요 ${fmtNum(data.thumbs_down)}건 보기`],
  ] as const;
  const toolRow = (row: SpanStat) => <li key={row.name}>
    <span>{toolLabel(row.name)}</span>
    <div className={styles.bar}><span style={width(row.calls, mostCalls)} /></div>
    <span>{fmtNum(row.calls)}회</span>
    <small>보통 {fmtMs(row.p50_latency_ms)} · 느릴 때 {fmtMs(row.p95_latency_ms)}{row.cost > 0 ? ` · ${fmtCost(row.cost)}` : ""}</small>
  </li>;

  return <>
    <section className={styles.todo} aria-label="할 일">
      <h2>{verdict}</h2>
      {todos.filter(([count]) => count > 0).map(([, href, label]) => <Link key={href} href={href} className={styles.btn}>{label}</Link>)}
    </section>
    <dl className={styles.stats}>
      <div><dt>대화</dt><dd>{fmtNum(data.traces)}</dd></div>
      <div><dt>비용</dt><dd>{fmtCost(data.cost)}</dd></div>
      <div><dt>캐시 적중률</dt><dd>{data.input_tokens ? pct(data.cache_ratio) : "—"}<small>다시 쓴 입력 비율</small>{saved && <small>{saved}</small>}</dd></div>
      <div><dt>보통 응답 시간</dt><dd>{fmtMs(data.latency_p50_ms)}<small>느릴 때(20번 중 1번) {fmtMs(data.latency_p95_ms)}</small></dd></div>
      <div><dt>답변 거절</dt><dd>{data.jev_total ? `${fmtNum(data.jev_rejected)}/${fmtNum(data.jev_total)}` : "—"}<small>{pct(data.jev_reject_rate)}</small></dd></div>
    </dl>
    <div className={styles.dash}>
      <section aria-label="추이">
        <div className={styles.sectionHead}>
          <h2>{daily ? "날짜별" : "시간대별"} 추이</h2>
          <div className={styles.seg} role="group" aria-label="추이 지표">
            {(Object.keys(TRENDS) as (keyof typeof TRENDS)[]).map(key => <button key={key} type="button" aria-pressed={trend === key} onClick={() => setTrend(key)}>{TRENDS[key].label}</button>)}
          </div>
        </div>
        {trend === "latency" && <p className={styles.muted}>{chart} 기준</p>}
        <BarChart points={series.map(point => ({ label: seriesLabel(point.t, daily), value: pick(point) ?? null }))} format={format} label={`${daily ? "날짜별" : "시간대별"} ${chart}`} />
      </section>
      <section aria-label="돈이 쓰인 곳">
        <div className={styles.sectionHead}><h2>돈이 쓰인 곳</h2><Link href={`/admin/llmops?tab=agents&${range}`}>에이전트에서 보기</Link></div>
        {!agents.length && <p className={styles.muted}>비용 데이터가 없어요.</p>}
        {agents.map(row => <div key={row.name} className={styles.share}>
          <div><span>{agentLabel(row.name)}</span><span>{share(row.cost, spent)} · {fmtCost(row.cost)}</span></div>
          <div className={styles.bar}><span style={width(row.cost, spent)} /></div>
          <p className={styles.muted}>호출 {fmtNum(row.calls)} · 보통 {fmtMs(row.p50_latency_ms)} · 느릴 때 {fmtMs(row.p95_latency_ms)}</p>
        </div>)}
      </section>
      <section aria-label="도구별 사용">
        <h2>도구별 사용</h2>
        {!tools.length && <p className={styles.muted}>도구 호출이 없어요.</p>}
        <ul className={styles.rows}>{tools.slice(0, TOOL_LIMIT).map(toolRow)}</ul>
        {tools.length > TOOL_LIMIT && <details><summary>도구 {tools.length - TOOL_LIMIT}개 더 보기</summary><ul className={styles.rows}>{tools.slice(TOOL_LIMIT).map(toolRow)}</ul></details>}
      </section>
      <section aria-label="질문 종류별 허용·거절">
        <div className={styles.sectionHead}><h2>질문 종류별 허용·거절</h2><Link href={`/admin/llmops?tab=classifier&${range}`}>질문 분류에서 보기</Link></div>
        {!kinds.length && <p className={styles.muted}>판정 데이터가 없어요.</p>}
        <ul className={styles.rows}>{kinds.map(row => <li key={row.name}>
          <span>{capabilityLabel(row.name)}</span>
          <div className={styles.bar}><span style={width(row.calls - row.rejected, mostAsked)} /><span className={styles.barReject} style={width(row.rejected, mostAsked)} /></div>
          <span>허용 {fmtNum(row.calls - row.rejected)} · 거절 {fmtNum(row.rejected)}</span>
        </li>)}</ul>
      </section>
    </div>
    <div className={styles.extras}>
      <details><summary>사용량 자세히</summary>
        <dl className={styles.facts}>
          {[["모델 호출", fmtNum(data.llm_calls)], ["총 토큰", fmtNum(data.total_tokens)], ["캐시 토큰", fmtNum(data.cache_tokens)], ["캐시 생성(쓰기 비용)", fmtNum(data.cache_creation_tokens)], ["좋아요", fmtNum(data.thumbs_up)]]
            .map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}
        </dl>
        {!data.models.length ? <p className={styles.muted}>이 기간에 모델 호출이 없어요.</p> : <Table label="모델별 호출·비용"><thead><tr><th>모델</th><th>모델 호출</th><th>토큰</th><th>비용</th></tr></thead><tbody>
          {data.models.map(row => <tr key={row.model}><td>{row.model}</td><td>{fmtNum(row.calls)}</td><td>{fmtNum(row.tokens)}</td><td>{fmtCost(row.cost)}</td></tr>)}
        </tbody></Table>}
      </details>
      {data.course_paths && <details><summary>코스 답변 경로</summary>
        {!data.course_paths.direct.count && !data.course_paths.general.count ? <p className={styles.muted}>이 기간에 코스 답변이 없어요.</p> : <Table label="코스 직접 반환 vs 일반 경로"><thead><tr><th>경로</th><th>건수</th><th>보통 응답 시간</th></tr></thead><tbody>
          <tr><td>직접 반환</td><td>{fmtNum(data.course_paths.direct.count)}</td><td>{fmtMs(data.course_paths.direct.p50_ms)}</td></tr>
          <tr><td>일반</td><td>{fmtNum(data.course_paths.general.count)}</td><td>{fmtMs(data.course_paths.general.p50_ms)}</td></tr>
        </tbody></Table>}
      </details>}
      <a href={data.langfuse_url} target="_blank" rel="noopener noreferrer">Langfuse에서 보기</a>
    </div>
  </>;
}
