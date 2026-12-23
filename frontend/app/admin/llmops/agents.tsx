"use client";

import Link from "next/link";
import { useState } from "react";
import { dayLabel, fmtCost, fmtMs, fmtNum, fmtTime, fmtUsage, usageUnit } from "./api";
import { pct, share } from "./overview";
import { BarChart, Counts } from "./ui";
import { AGENT_PROMPTS, PROMPT_LABELS, toolLabel } from "@/lib/tool-labels";
import styles from "./page.module.css";

type Agent = {
  name: string; calls: number; cost: number; p50_latency_ms: number | null; error_rate: number | null; cache_ratio: number | null;
  tools: { name: string; calls: number }[];
  days: { date: string; calls: number; cost: number }[];
  recent: { trace_id: string; question: string; start_time: string; latency_ms: number; error: boolean }[];
};
export type Agents = { truncated: boolean; agents: Agent[] };

const TRENDS = { calls: fmtNum, cost: fmtCost };

// from~to(KST 날짜)를 하루씩. 기록이 없는 날은 0, 상한까지만 읽었으면(truncated) 못 읽은 날일 수 있어 값 없음.
function daily(days: Agent["days"], from: string, to: string, key: keyof typeof TRENDS, truncated: boolean) {
  const found = new Map(days.map(day => [day.date, day[key]]));
  const points = [];
  for (let at = Date.parse(from); at <= Date.parse(to); at += 86400000) {
    const date = new Date(at).toISOString().slice(0, 10);
    points.push({ label: dayLabel(date), value: found.get(date) ?? (truncated ? null : 0) });
  }
  return points;
}

// 그 에이전트의 프롬프트 전부: AGENT_PROMPTS 의 대표 프롬프트와 같은 에이전트 이름을 쓰는 것.
const promptsOf = (name: string) => Object.keys(PROMPT_LABELS).filter(prompt => PROMPT_LABELS[prompt].agent === PROMPT_LABELS[AGENT_PROMPTS[name]]?.agent);

export function AgentsPanel({ data, from, to, picked, onPick }: { data: Agents; from: string; to: string; picked: string; onPick: (name: string) => void }) {
  const [trend, setTrend] = useState<keyof typeof TRENDS>("cost");
  const range = `from=${from}&to=${to}`;
  const spent = data.agents.reduce((sum, item) => sum + item.cost, 0);
  // 주소에 없으면 비용이 가장 큰 에이전트.
  const row = data.agents.find(item => item.name === picked) ?? data.agents.reduce((best, item) => item.cost > best.cost ? item : best);
  const name = toolLabel(row.name);
  const trendName = (key: keyof typeof TRENDS) => key === "cost" ? "비용" : usageUnit(row.name);

  return <div className={styles.agents}>
    <label className={styles.agentPick}>에이전트 <select value={row.name} onChange={event => onPick(event.target.value)}>
      {data.agents.map(item => <option key={item.name} value={item.name}>{toolLabel(item.name)} · {fmtUsage(item.name, item.calls)}{item.calls ? ` · ${fmtCost(item.cost)}` : ""}</option>)}
    </select></label>
    <div className={styles.agentList}>
      <p className={styles.agentHead} aria-hidden="true"><span>에이전트</span><span>사용</span><span>비용</span></p>
      <ul className={styles.list} aria-label="에이전트">
        {data.agents.map(item => <li key={item.name}>
          <button type="button" aria-current={item.name === row.name ? "true" : undefined} className={item.calls ? undefined : styles.unused} onClick={() => onPick(item.name)}>
            <span>{toolLabel(item.name)}</span>
            <span>{fmtUsage(item.name, item.calls)}</span>
            <span>{item.calls > 0 && <><span className="sr-only">비용 </span>{fmtCost(item.cost)}</>}</span>
          </button>
        </li>)}
      </ul>
    </div>
    <section className={styles.agentDetail} aria-label={`${name} 상세`}>
      {/* 총괄의 호출·응답 시간은 모델 호출 1번, 하위 에이전트는 실행 1번 단위라 서로 비교하지 않는다. */}
      <h2>{name}</h2>
      <p className={styles.meta}>
        <span>{fmtUsage(row.name, row.calls)}</span>
        {row.calls > 0 && <>
          <span>보통 응답 {fmtMs(row.p50_latency_ms)}</span>
          <span>비용 {fmtCost(row.cost)}({share(row.cost, spent)})</span>
          <span>오류율 {pct(row.error_rate)}</span>
          <span>캐시 적중률 {pct(row.cache_ratio)}</span>
        </>}
      </p>
      {!row.calls ? <p className={styles.muted}>이 기간에 호출이 없어요.</p> : <>
        <div className={styles.sectionHead}>
          <h3>날짜별 {trendName(trend)}</h3>
          <div className={styles.seg} role="group" aria-label="날짜별 지표">
            {(Object.keys(TRENDS) as (keyof typeof TRENDS)[]).map(key => <button key={key} type="button" aria-pressed={trend === key} onClick={() => setTrend(key)}>{trendName(key)}</button>)}
          </div>
        </div>
        <BarChart points={daily(row.days, from, to, trend, data.truncated)} format={TRENDS[trend]} label={`${name} 날짜별 ${trendName(trend)}`} />
        <h3>사용한 도구</h3>
        {row.tools.length ? <Counts rows={row.tools} label={toolLabel} /> : <p className={styles.muted}>도구 호출이 없어요.</p>}
        <div className={styles.sectionHead}><h3>최근 대화</h3><Link href={`/admin/llmops?tab=traces&agent=${row.name}&${range}`}>대화 전체 보기</Link></div>
        <ul className={styles.list}>{row.recent.map(item => <li key={item.trace_id}>
          <Link href={`/admin/llmops?tab=traces&trace_ids=${encodeURIComponent(item.trace_id)}&open=1&${range}`}>
            <strong>{item.question || item.trace_id}</strong>
            <div className={styles.muted}>{fmtTime(item.start_time)} · 이 에이전트 {fmtMs(item.latency_ms)}{item.error && <> <span className={styles.chip}>오류</span></>}</div>
          </Link>
        </li>)}</ul>
      </>}
      {promptsOf(row.name).length > 0 && <>
        <h3>프롬프트</h3>
        <ul className={styles.list}>{promptsOf(row.name).map(prompt => <li key={prompt}>
          <Link href={`/admin/llmops/prompts/detail?name=${encodeURIComponent(prompt)}`}>
            <strong>{PROMPT_LABELS[prompt].title}</strong><span className={styles.promptId}>{prompt}</span>
          </Link>
        </li>)}</ul>
      </>}
    </section>
  </div>;
}
