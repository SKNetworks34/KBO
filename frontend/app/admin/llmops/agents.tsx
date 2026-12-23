"use client";

import Link from "next/link";
import { Fragment, useState } from "react";
import { fmtCost, fmtMs, fmtNum, kstDay } from "./api";
import { COURSES } from "./dataset-form";
import { pct, share, width } from "./overview";
import { Table } from "./ui";
import { agentLabel, capabilityLabel, toolLabel } from "@/lib/tool-labels";
import styles from "./page.module.css";

type Ratio = [number, number];
type Wrong = { id: string; question: string; guard?: [string, string]; capabilities?: [string[], string[]]; course_request?: [string, string] };
export type Agents = {
  truncated: boolean;
  classifier: {
    runs: number; p50_ms: number | null; p95_ms: number | null; allowed: number; rejected: number;
    capabilities: { name: string; calls: number }[];
    course_requests: { name: string; calls: number }[];
    borderline: { trace_id: string; question: string; judgments: { name: string; score: number; chosen: boolean }[] }[];
  };
  agents: { name: string; calls: number; cost: number; p50_latency_ms: number | null; p95_latency_ms: number | null; error_rate: number; cache_ratio: number | null; tools: { name: string; calls: number }[] }[];
  unused_agents: string[];
  cache_saving: { saved: number | null; calls: number; skipped: number } | null;
  scores: {
    measured_at: string; count: number; errors: number; total: number; guard: Ratio; false_allow: Ratio; false_deny: Ratio;
    precision: Ratio; recall: Ratio; exact: Ratio; course: Ratio; wrong: Wrong[];
  } | null;
  gold_questions: number;
};

const PROMPTS: Record<string, string> = {
  supervisor: "kbo/main", ask_baseball: "kbo/baseball", ask_travel_research: "kbo/travel", ask_web_research: "kbo/web",
  ask_place_data: "kbo/place", ask_highlight: "kbo/highlight", ask_course: "kbo/course",
};
const GUARD: Record<string, string> = { PASS: "허용", NON_PASS: "거절" };
const ratio = ([hit, total]: Ratio) => `${fmtNum(hit)}/${fmtNum(total)}`;
const judged = (item: { name: string; score: number; chosen: boolean }) => item.name === "guard"
  ? `답변 허용 ${item.score.toFixed(2)} (${item.chosen ? "허용" : "거절"})`
  : `${capabilityLabel(item.name)} ${item.score.toFixed(2)} (${item.chosen ? "고름" : "안 고름"})`;

function Counts({ rows, label, total }: { rows: { name: string; calls: number }[]; label: (name: string) => string; total?: number }) {
  const most = total ?? Math.max(0, ...rows.map(row => row.calls));
  return <ul className={styles.rows}>{rows.map(row => <li key={row.name}>
    <span>{label(row.name)}</span>
    <div className={styles.bar}><span style={width(row.calls, most)} /></div>
    <span>{total == null ? `${fmtNum(row.calls)}회` : `${fmtNum(row.calls)}/${fmtNum(total)}`}</span>
  </li>)}</ul>;
}

// 못 맞힌 만큼을 주황으로 남겨 만점과 약한 것이 구분되게 한다.
function Scores({ scores }: { scores: NonNullable<Agents["scores"]> }) {
  const [leaked, blockTotal] = scores.false_allow;
  const extra = scores.precision[1] - scores.precision[0], missed = scores.recall[1] - scores.recall[0];
  const blocked = !blockTotal ? "" : leaked ? `막아야 할 질문 ${blockTotal}개 중 ${leaked}개를 못 막음 / ` : `막아야 할 질문 ${blockTotal}개 모두 막음 / `;
  const rows: [string, Ratio, string][] = [
    ["답할지 말지", scores.guard, `${blocked}잘못 막음 ${ratio(scores.false_deny)}`],
    ["질문 종류 모두 맞음", scores.exact, extra || missed ? `필요 없는 종류를 더 고름 ${fmtNum(extra)}번 · 빠뜨림 ${fmtNum(missed)}번` : ""],
    ["코스 요청", scores.course, ""],
  ];
  return <ul className={`${styles.rows} ${styles.scores}`}>{rows.map(([label, [hit, total], note]) => <li key={label}>
    <span>{label}</span>
    <div className={styles.bar}><span style={width(hit, total)} />{hit < total && <span className={styles.barMiss} style={width(total - hit, total)} />}</div>
    <span className={hit < total ? styles.warnText : undefined}>{ratio([hit, total])}</span>
    {note && <small>{note}</small>}
  </li>)}</ul>;
}

export function AgentsPanel({ data, from, to }: { data: Agents; from: string; to: string }) {
  const [open, setOpen] = useState("");
  const { classifier, scores, cache_saving: saving } = data;
  const range = `from=${from}&to=${to}`;
  const judgedCount = classifier.allowed + classifier.rejected;
  const spent = data.agents.reduce((sum, row) => sum + row.cost, 0);
  const used = classifier.capabilities.filter(row => row.calls > 0);
  const unused = classifier.capabilities.filter(row => !row.calls);
  const courseTotal = classifier.course_requests.reduce((sum, row) => sum + row.calls, 0);
  const measured = scores && kstDay(Date.parse(scores.measured_at)).split("-").map(Number);

  return <>
    <h2>분류 모델 실제 사용</h2>
    <dl className={styles.stats}>
      <div><dt>실행</dt><dd>{fmtNum(classifier.runs)}</dd></div>
      <div><dt>보통 응답 시간</dt><dd>{fmtMs(classifier.p50_ms)}<small>느린 응답(상위 5%) {fmtMs(classifier.p95_ms)}</small></dd></div>
      <div><dt>답변 허용</dt><dd>{judgedCount ? ratio([classifier.allowed, judgedCount]) : "—"}<small>{judgedCount ? pct(classifier.allowed / judgedCount) : ""}</small></dd></div>
      <div><dt>답변 거절</dt><dd>{judgedCount ? ratio([classifier.rejected, judgedCount]) : "—"}<small>{judgedCount ? pct(classifier.rejected / judgedCount) : ""}</small></dd></div>
      {/* ponytail: 분류 모델 호출은 추적에 토큰·비용이 없다. 기록하게 되면 관측에서 합산한다. */}
      <div><dt>비용</dt><dd>기록 안 됨</dd></div>
    </dl>
    <div className={styles.dash}>
      <section aria-label="아슬아슬한 판정">
        <h2>아슬아슬한 판정</h2>
        <p className={styles.muted}>점수 0.4~0.6, 기준 0.5에 가까운 순</p>
        {!classifier.borderline.length ? <p className={styles.muted}>아슬아슬한 판정이 없어요.</p> : <ul className={styles.list}>
          {classifier.borderline.map(row => <li key={row.trace_id}>
            <Link href={`/admin/llmops?tab=traces&trace_ids=${encodeURIComponent(row.trace_id)}&open=1&${range}`}>
              <strong>{row.question || row.trace_id}</strong>
              <div className={styles.muted}>{row.judgments.map(judged).join(" · ")}</div>
            </Link>
          </li>)}
        </ul>}
      </section>
      <section aria-label="질문 종류별 선택">
        <h2>질문 종류별 선택</h2>
        {used.length ? <Counts rows={used} label={capabilityLabel} /> : <p className={styles.muted}>고른 질문 종류가 없어요.</p>}
        {unused.length > 0 && <details className={styles.asTable}><summary>안 쓰인 종류 {fmtNum(unused.length)}개</summary>
          <p className={styles.muted}>{unused.map(row => capabilityLabel(row.name)).join(", ")}</p>
        </details>}
        <h2>코스 요청</h2>
        {courseTotal ? <Counts rows={classifier.course_requests} label={name => COURSES[name] ?? name} total={courseTotal} /> : <p className={styles.muted}>코스 요청 판정이 없어요.</p>}
      </section>
    </div>

    <h2>시험 점수{scores && measured && <small className={styles.muted}> · {measured[1]}월 {measured[2]}일 · {scores.count === scores.total ? fmtNum(scores.total) : ratio([scores.count, scores.total])}문항{scores.errors ? ` · 실행 오류 ${fmtNum(scores.errors)}` : ""}</small>}</h2>
    {!scores ? <p className={styles.muted}>아직 측정 안 함 · 정답 문항 {fmtNum(data.gold_questions)}개</p> : <>
      <Scores scores={scores} />
      {scores.wrong.length > 0 && <details className={styles.asTable}>
        <summary>틀린 문항 {fmtNum(scores.wrong.length)}개 보기</summary>
        <Table label="틀린 문항"><thead><tr><th>질문</th><th>답변 여부(정답 → 판정)</th><th>질문 종류(정답 → 판정)</th><th>코스 요청(정답 → 판정)</th></tr></thead><tbody>
          {scores.wrong.map(row => <tr key={row.id}>
            <td><div className={styles.question}>{row.question}</div></td>
            <td>{row.guard ? row.guard.map(value => GUARD[value] ?? value).join(" → ") : "—"}</td>
            <td>{row.capabilities ? row.capabilities.map(names => names.map(capabilityLabel).join(", ") || "없음").join(" → ") : "—"}</td>
            <td>{row.course_request ? row.course_request.map(value => COURSES[value] ?? value).join(" → ") : "—"}</td>
          </tr>)}
        </tbody></Table>
      </details>}
    </>}

    <h2>에이전트별</h2>
    <p className={styles.muted}>캐시로 아낀 금액(추정): {!saving ? "캐시를 쓴 호출이 없어요."
      : saving.saved == null ? "입력 단가를 알 수 없어 계산하지 않았어요."
      : `${saving.saved < 0 ? "-" : ""}${fmtCost(Math.abs(saving.saved))} · 모델 호출 ${fmtNum(saving.calls)}건${saving.skipped ? `, 단가를 알 수 없는 ${fmtNum(saving.skipped)}건 제외` : ""}`}</p>
    {!data.agents.length ? <p className={styles.muted}>이 기간에 쓰인 에이전트가 없어요.</p> : <Table label="에이전트별 사용">
      <thead><tr><th>에이전트</th><th>호출</th><th>보통 응답</th><th>느린 응답</th><th>비용 · 비중</th><th>오류율</th><th>캐시 적중률</th><th>많이 쓴 도구</th></tr></thead>
      <tbody>{data.agents.map(row => <Fragment key={row.name}>
        <tr className={styles.pickRow} onClick={() => setOpen(current => current === row.name ? "" : row.name)}>
          <td><button type="button" aria-expanded={open === row.name}>{agentLabel(row.name)}</button>
            {/* 총괄의 호출·응답 시간은 모델 호출 1번, 하위 에이전트는 실행 1번 단위라 서로 비교하지 않는다. */}
            <small className={styles.promptId}>{row.name === "supervisor" ? "모델 호출 기준" : "실행 기준"}</small></td>
          <td>{fmtNum(row.calls)}</td>
          <td>{fmtMs(row.p50_latency_ms)}</td>
          <td>{fmtMs(row.p95_latency_ms)}</td>
          <td>{fmtCost(row.cost)} · {share(row.cost, spent)}</td>
          <td>{pct(row.error_rate)}</td>
          <td>{pct(row.cache_ratio)}</td>
          <td>{row.tools.map(tool => `${toolLabel(tool.name)} ${fmtNum(tool.calls)}`).join(" · ") || "—"}</td>
        </tr>
        {open === row.name && <tr><td colSpan={8}><div className={styles.actions}>
          <Link href={`/admin/llmops?tab=traces&agent=${row.name}&${range}`}>이 에이전트의 대화</Link>
          <Link href={`/admin/llmops/prompts/detail?name=${encodeURIComponent(PROMPTS[row.name])}`}>프롬프트</Link>
        </div></td></tr>}
      </Fragment>)}</tbody>
    </Table>}
    {data.unused_agents.length > 0 && <p className={styles.muted}>이 기간에 안 쓰인 에이전트: {data.unused_agents.map(agentLabel).join(", ")}</p>}
  </>;
}
