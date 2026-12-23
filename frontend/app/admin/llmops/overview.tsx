"use client";

import Link from "next/link";
import { useState } from "react";
import { dayLabel, fmtCost, fmtMs, fmtNum, fmtUsage } from "./api";
import { BarChart, Counts, Table, width } from "./ui";
import { capabilityLabel, toolLabel } from "@/lib/tool-labels";
import styles from "./page.module.css";

type SpanStat = { name: string; calls: number; cost: number; p50_latency_ms: number | null; p95_latency_ms: number | null };
type Series = { t: string; traces: number; cost: number; tokens: number; errors: number; p95_latency_ms?: number; cache_ratio?: number | null };
export type Overview = {
  traces: number; llm_calls: number; input_tokens: number; output_tokens: number; total_tokens: number;
  cache_tokens: number; cache_creation_tokens: number; cache_ratio: number | null; cost: number; latency_p50_ms: number | null; latency_p95_ms: number | null;
  cache_saving?: { saved: number | null; calls: number; skipped: number } | null;
  errors: number; models: { model: string; cost: number; tokens: number; calls: number }[];
  jev_reject_rate: number | null; jev_total: number; jev_rejected: number;
  jev_capabilities: { name: string; calls: number; rejected: number }[]; thumbs_up: number; thumbs_down: number;
  review_queue_pending: number; truncated: boolean; langfuse_url: string;
  series?: Series[];
  agents?: SpanStat[];
  tools?: SpanStat[];
  course_paths?: { direct: { count: number; p50_ms: number | null }; general: { count: number; p50_ms: number | null } };
};

export const pct = (value: number | null) => value == null ? "—" : `${Math.round(value * 1000) / 10}%`;
const TRENDS = {
  cost: { label: "비용", chart: "비용", format: fmtCost, pick: (point: Series) => point.cost },
  traces: { label: "대화", chart: "대화", format: fmtNum, pick: (point: Series) => point.traces },
  latency: { label: "응답 시간", chart: "느린 응답", format: fmtMs, pick: (point: Series) => point.p95_latency_ms },
  cache: { label: "캐시", chart: "캐시 적중률", format: pct, pick: (point: Series) => point.cache_ratio },
};
const TOOL_LIMIT = 6;
export const share = (cost: number, total: number) => !total ? "—" : cost && cost / total < 0.005 ? "<1%" : `${Math.round(cost / total * 100)}%`;
// Series timestamps carry a +09:00 offset; daily buckets start at 00:00 so only the date is shown.
const seriesLabel = (t: string, daily: boolean) => daily ? dayLabel(t) : `${+t.slice(8, 10)}일 ${t.slice(11, 13)}시`;

export function OverviewPanel({ data, from, to }: { data: Overview; from: string; to: string }) {
  const [trend, setTrend] = useState<keyof typeof TRENDS>("cost");
  const range = `from=${from}&to=${to}`;
  // 추이·토큰·비용은 전체 집계지만 응답 시간·거절·에이전트·도구·종류는 상한까지 읽은 최근 기록만 센다.
  const sample = data.truncated && <small className={styles.muted}> 최근 기록 기준</small>;
  const saving = data.cache_saving;
  // 단가를 알 수 없는 호출은 빼고 센다. 캐시를 쓴 호출이 없으면 적지 않는다.
  const saved = !saving ? "" : saving.saved == null ? "절감액 계산 안 함(단가 없음)"
    : `절감액(추정) ${saving.saved < 0 ? "-" : ""}${fmtCost(Math.abs(saving.saved))}${saving.skipped ? ` · ${fmtNum(saving.skipped)}건 제외` : ""}${data.truncated ? " · 최근 기록 기준" : ""}`;
  const series = data.series || [];
  // 서버는 이틀을 넘는 기간만 날짜별로 묶는다. 받은 점으로 판단하면 자정 직후의 "오늘"이 날짜별이 된다.
  const daily = Date.parse(to) - Date.parse(from) > 86400000;
  const { chart, format, pick } = TRENDS[trend];
  const agents = [...(data.agents || [])].sort((a, b) => b.cost - a.cost);
  const spent = agents.reduce((sum, row) => sum + row.cost, 0);
  const agentNames = new Set(agents.map(row => row.name));
  const tools = (data.tools || []).filter(row => !agentNames.has(row.name));
  const mostCalls = Math.max(0, ...tools.map(row => row.calls));
  // 거절한 대화는 질문 종류를 고르지 않아 빼고 거절은 아래 한 줄로 적는다. 판정값 없는 대화를 가려낼 수 없어 "허용"이라 적지 않는다.
  const kinds = data.jev_capabilities.map(row => ({ name: row.name, calls: row.calls - row.rejected })).filter(row => row.calls > 0);
  // 건수는 겹칠 수 있어 합치지 않는다.
  const todos = [
    ["검수 대기", data.review_queue_pending, "/admin/llmops/evals"],
    ["아쉬워요", data.thumbs_down, `/admin/llmops?tab=traces&feedback=down&${range}`],
    ["오류", data.errors, `/admin/llmops?tab=traces&error=true&${range}`],
  ] as const;
  const toolRow = (row: SpanStat) => <li key={row.name}>
    <span>{toolLabel(row.name)}</span>
    <div className={styles.bar}><span style={width(row.calls, mostCalls)} /></div>
    <span>{fmtNum(row.calls)}회</span>
    <small>보통 {fmtMs(row.p50_latency_ms)} · 느린 응답 {fmtMs(row.p95_latency_ms)}{row.cost > 0 ? ` · ${fmtCost(row.cost)}` : ""}</small>
  </li>;

  return <>
    <section className={styles.todo} aria-label="할 일">
      {!data.traces && <p className={styles.muted}>이 기간에는 대화가 없어요.</p>}
      {todos.filter(([, count]) => count > 0).map(([name, count, href]) => <Link key={name} href={href} className={styles.btn}>{name} {fmtNum(count)}</Link>)}
      {todos.filter(([, count]) => !count).map(([name]) => <span key={name} className={styles.muted}>{name} 0</span>)}
    </section>
    <dl className={styles.stats}>
      <div><dt>대화</dt><dd>{fmtNum(data.traces)}</dd></div>
      <div><dt>비용</dt><dd>{fmtCost(data.cost)}</dd></div>
      <div><dt>캐시 적중률</dt><dd>{pct(data.cache_ratio)}<small>재사용 입력 비율</small>{saved && <small>{saved}</small>}</dd></div>
      <div><dt>보통 응답 시간{sample}</dt><dd>{fmtMs(data.latency_p50_ms)}<small title="느린 쪽 5%의 시작 값">느린 응답 {fmtMs(data.latency_p95_ms)}</small></dd></div>
      <div><dt>답변 거절{sample}</dt><dd>{data.jev_total ? `${fmtNum(data.jev_rejected)}/${fmtNum(data.jev_total)}` : "—"}<small>{pct(data.jev_reject_rate)}</small></dd></div>
    </dl>
    <div className={styles.dash}>
      <section aria-label="추이">
        <div className={styles.sectionHead}>
          <h2>{daily ? "날짜별" : "시간대별"} 추이</h2>
          <div className={styles.seg} role="group" aria-label="추이 지표">
            {(Object.keys(TRENDS) as (keyof typeof TRENDS)[]).map(key => <button key={key} type="button" aria-pressed={trend === key} onClick={() => setTrend(key)}>{TRENDS[key].label}</button>)}
          </div>
        </div>
        {trend === "latency" && <p className={styles.muted}>{chart} 기준{data.truncated ? " · 최근 기록 기준" : ""}</p>}
        <BarChart points={series.map(point => ({ label: seriesLabel(point.t, daily), value: pick(point) ?? null }))} format={format} label={`${daily ? "날짜별" : "시간대별"} ${chart}`} />
      </section>
      <section aria-label="에이전트별 비용">
        <div className={styles.sectionHead}><h2>에이전트별 비용{sample}</h2><Link href={`/admin/llmops?tab=agents&${range}`}>에이전트에서 보기</Link></div>
        {!agents.length && <p className={styles.muted}>비용 데이터가 없어요.</p>}
        {agents.map(row => <div key={row.name} className={styles.share}>
          <div><span>{toolLabel(row.name)}</span><span>{share(row.cost, spent)} · {fmtCost(row.cost)}</span></div>
          <div className={styles.bar}><span style={width(row.cost, spent)} /></div>
          <p className={styles.muted}>{fmtUsage(row.name, row.calls)} · 보통 {fmtMs(row.p50_latency_ms)} · 느린 응답 {fmtMs(row.p95_latency_ms)}</p>
        </div>)}
      </section>
      <section aria-label="도구별 사용">
        {/* 옆의 "질문 종류"와 제목 높이를 맞춘다. */}
        <div className={styles.sectionHead}><h2>도구별 사용{sample}</h2></div>
        {!tools.length && <p className={styles.muted}>도구 호출이 없어요.</p>}
        <ul className={styles.rows}>{tools.slice(0, TOOL_LIMIT).map(toolRow)}</ul>
        {tools.length > TOOL_LIMIT && <details><summary>도구 {tools.length - TOOL_LIMIT}개 더 보기</summary><ul className={styles.rows}>{tools.slice(TOOL_LIMIT).map(toolRow)}</ul></details>}
      </section>
      <section aria-label="질문 종류">
        <div className={styles.sectionHead}><h2>질문 종류{kinds.length > 0 && <small className={styles.muted}> 거절 제외</small>}{sample}</h2><Link href={`/admin/llmops?tab=classifier&${range}`}>질문 분류에서 보기</Link></div>
        {kinds.length ? <Counts rows={kinds} label={capabilityLabel} /> : !data.jev_total && <p className={styles.muted}>판정 데이터가 없어요.</p>}
        {data.jev_total > 0 && <p className={styles.muted}>답변 거절 {fmtNum(data.jev_rejected)}/{fmtNum(data.jev_total)}</p>}
      </section>
    </div>
    <div className={styles.extras}>
      <details><summary>사용량 상세</summary>
        <dl className={styles.facts}>
          {[["모델 호출", fmtNum(data.llm_calls)], ["총 토큰", fmtNum(data.total_tokens)], ["캐시 토큰", fmtNum(data.cache_tokens)], ["캐시 생성(쓰기 비용)", fmtNum(data.cache_creation_tokens)], ["좋아요", fmtNum(data.thumbs_up)]]
            .map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}
        </dl>
        {!data.models.length ? <p className={styles.muted}>이 기간에 모델 호출이 없어요.</p> : <Table label="모델별 호출·비용"><thead><tr><th>모델</th><th>모델 호출</th><th>토큰</th><th>비용</th></tr></thead><tbody>
          {data.models.map(row => <tr key={row.model}><td>{row.model}</td><td>{fmtNum(row.calls)}</td><td>{fmtNum(row.tokens)}</td><td>{fmtCost(row.cost)}</td></tr>)}
        </tbody></Table>}
      </details>
      {data.course_paths && <details><summary>코스 답변 방식{sample}</summary>
        {!data.course_paths.direct.count && !data.course_paths.general.count ? <p className={styles.muted}>이 기간에 코스 답변이 없어요.</p> : <Table label="코스 바로 답변과 일반 답변"><thead><tr><th>방식</th><th>건수</th><th>보통 응답 시간</th></tr></thead><tbody>
          <tr><td>바로 답변</td><td>{fmtNum(data.course_paths.direct.count)}</td><td>{fmtMs(data.course_paths.direct.p50_ms)}</td></tr>
          <tr><td>일반</td><td>{fmtNum(data.course_paths.general.count)}</td><td>{fmtMs(data.course_paths.general.p50_ms)}</td></tr>
        </tbody></Table>}
      </details>}
      <a href={data.langfuse_url} target="_blank" rel="noopener noreferrer">Langfuse에서 보기</a>
    </div>
  </>;
}
