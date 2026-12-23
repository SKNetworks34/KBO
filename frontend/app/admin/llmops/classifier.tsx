"use client";

import Link from "next/link";
import { fmtMs, fmtNum, kstDay } from "./api";
import { COURSES } from "./dataset-form";
import { pct } from "./overview";
import { Counts, Table, width } from "./ui";
import { capabilityLabel } from "@/lib/tool-labels";
import styles from "./page.module.css";

type Ratio = [number, number];
type Wrong = { id: string; question: string; guard?: [string, string]; capabilities?: [string[], string[]]; course_request?: [string, string] };
export type Classifier = {
  truncated: boolean;
  classifier: {
    runs: number; p50_ms: number | null; p95_ms: number | null; allowed: number; rejected: number;
    capabilities: { name: string; calls: number }[];
    course_requests: { name: string; calls: number }[];
    borderline: { trace_id: string; question: string; judgments: { name: string; score: number; chosen: boolean }[] }[];
  };
  scores: {
    measured_at: string; count: number; errors: number; total: number; guard: Ratio; false_allow: Ratio; false_deny: Ratio;
    precision: Ratio; recall: Ratio; exact: Ratio; course: Ratio; wrong: Wrong[];
  } | null;
  gold_questions: number;
};

const GUARD: Record<string, string> = { PASS: "허용", NON_PASS: "거절" };
const ratio = ([hit, total]: Ratio) => `${fmtNum(hit)}/${fmtNum(total)}`;
// 오답 표는 값이 하나라도 있는 칸만 그린다(390px에서 빈 칸이 첫 화면을 차지한다).
const WRONG_COLUMNS = [
  ["guard", "허용·거절(정답 → 판정)", (row: Wrong) => row.guard?.map(value => GUARD[value] ?? value).join(" → ")],
  ["capabilities", "질문 종류(정답 → 판정)", (row: Wrong) => row.capabilities?.map(names => names.map(capabilityLabel).join(", ") || "없음").join(" → ")],
  ["course_request", "코스 요청(정답 → 판정)", (row: Wrong) => row.course_request?.map(value => COURSES[value] ?? value).join(" → ")],
] as const;
const judged = (item: { name: string; score: number; chosen: boolean }) => item.name === "guard"
  ? `답변 허용 ${item.score.toFixed(2)} · ${item.chosen ? "허용" : "거절"}`
  : `${capabilityLabel(item.name)} ${item.score.toFixed(2)} · ${item.chosen ? "고름" : "고르지 않음"}`;

// 못 맞힌 만큼을 주황으로 남겨 만점과 약한 것이 구분되게 한다.
function Scores({ scores }: { scores: NonNullable<Classifier["scores"]> }) {
  const [leaked, blockTotal] = scores.false_allow;
  const extra = scores.precision[1] - scores.precision[0], missed = scores.recall[1] - scores.recall[0];
  const blocked = blockTotal ? `거절해야 할 질문 ${ratio([blockTotal - leaked, blockTotal])} · ` : "";
  const rows: [string, Ratio, string][] = [
    ["허용·거절", scores.guard, `${blocked}잘못 거절 ${ratio(scores.false_deny)}`],
    ["질문 종류", scores.exact, extra || missed ? `과다 선택 ${fmtNum(extra)} · 누락 ${fmtNum(missed)}` : ""],
    ["코스 요청", scores.course, ""],
  ];
  return <ul className={`${styles.rows} ${styles.scores}`}>{rows.map(([label, [hit, total], note]) => <li key={label}>
    <span>{label}</span>
    <div className={styles.bar}><span style={width(hit, total)} />{hit < total && <span className={styles.barMiss} style={width(total - hit, total)} />}</div>
    <span className={hit < total ? styles.warnText : undefined}>{ratio([hit, total])}</span>
    {note && <small>{note}</small>}
  </li>)}</ul>;
}

export function ClassifierPanel({ data, from, to }: { data: Classifier; from: string; to: string }) {
  const { classifier, scores } = data;
  const range = `from=${from}&to=${to}`;
  const judgedCount = classifier.allowed + classifier.rejected;
  const used = classifier.capabilities.filter(row => row.calls > 0);
  const unused = classifier.capabilities.filter(row => !row.calls);
  const courseTotal = classifier.course_requests.reduce((sum, row) => sum + row.calls, 0);
  const measured = scores && kstDay(Date.parse(scores.measured_at)).split("-").map(Number);
  const columns = WRONG_COLUMNS.filter(([key]) => scores?.wrong.some(row => row[key]));

  return <>
    <h2>분류 모델 사용</h2>
    <dl className={styles.stats}>
      <div><dt>실행</dt><dd>{fmtNum(classifier.runs)}</dd></div>
      <div><dt>보통 응답 시간</dt><dd>{fmtMs(classifier.p50_ms)}<small>느린 응답 {fmtMs(classifier.p95_ms)}</small></dd></div>
      <div><dt>답변 허용</dt><dd>{judgedCount ? ratio([classifier.allowed, judgedCount]) : "—"}<small>{judgedCount ? pct(classifier.allowed / judgedCount) : ""}</small></dd></div>
      <div><dt>답변 거절</dt><dd>{judgedCount ? ratio([classifier.rejected, judgedCount]) : "—"}<small>{judgedCount ? pct(classifier.rejected / judgedCount) : ""}</small></dd></div>
      {/* ponytail: 분류 모델 호출은 추적에 토큰·비용이 없다. 기록하게 되면 관측에서 합산한다. */}
      <div><dt>비용</dt><dd>기록 안 됨</dd></div>
    </dl>
    <div className={styles.dash}>
      <section aria-label="판정이 애매한 질문">
        <h2>판정이 애매한 질문</h2>
        <p className={styles.muted}>점수 0.4~0.6</p>
        {!classifier.borderline.length ? <p className={styles.muted}>판정이 애매한 질문이 없어요.</p> : <ul className={styles.list}>
          {classifier.borderline.map(row => <li key={row.trace_id}>
            <Link href={`/admin/llmops?tab=traces&trace_ids=${encodeURIComponent(row.trace_id)}&open=1&${range}`}>
              <strong>{row.question || row.trace_id}</strong>
              <div className={styles.muted}>{row.judgments.map(judged).join(" / ")}</div>
            </Link>
          </li>)}
        </ul>}
      </section>
      <section aria-label="질문 종류별 횟수">
        <h2>질문 종류별 횟수</h2>
        {used.length ? <Counts rows={used} label={capabilityLabel} /> : <p className={styles.muted}>고른 질문 종류가 없어요.</p>}
        {unused.length > 0 && <details className={styles.asTable}><summary>안 나온 종류 {fmtNum(unused.length)}개</summary>
          <p className={styles.muted}>{unused.map(row => capabilityLabel(row.name)).join(", ")}</p>
        </details>}
        <h2>코스 요청</h2>
        {courseTotal ? <Counts rows={classifier.course_requests} label={name => COURSES[name] ?? name} total={courseTotal} /> : <p className={styles.muted}>코스 요청 판정이 없어요.</p>}
      </section>
    </div>

    <h2>정답률{scores && measured && <small className={styles.muted}> · {measured[1]}월 {measured[2]}일 · {scores.count === scores.total ? fmtNum(scores.total) : ratio([scores.count, scores.total])}문항{scores.errors ? ` · 실행 오류 ${fmtNum(scores.errors)}` : ""}</small>}</h2>
    {!scores ? <p className={styles.muted}>아직 측정 안 함 · 정답 문항 {fmtNum(data.gold_questions)}개</p> : <>
      <Scores scores={scores} />
      {scores.wrong.length > 0 && <details className={styles.asTable}>
        <summary>오답 {fmtNum(scores.wrong.length)}개</summary>
        <Table label="오답"><thead><tr><th>질문</th>{columns.map(([key, title]) => <th key={key}>{title}</th>)}</tr></thead><tbody>
          {scores.wrong.map(row => <tr key={row.id}>
            <td><div className={styles.question}>{row.question}</div></td>
            {columns.map(([key, , value]) => <td key={key}>{value(row) ?? "—"}</td>)}
          </tr>)}
        </tbody></Table>
      </details>}
    </>}
  </>;
}
