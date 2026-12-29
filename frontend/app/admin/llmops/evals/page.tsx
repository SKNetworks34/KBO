"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "@/lib/api/client";
import { failText, fmtCost, fmtMs, keyBlocked, load, send, show } from "../api";
import { Table } from "../ui";
import { DatasetForm, PURPOSES, SPLITS } from "../dataset-form";
import { RELEASE_LABELS, VERDICT, jevReasonLabel, releaseLabel, ruleLabel, toolLabel } from "@/lib/tool-labels";
import shared from "../page.module.css";
import styles from "./page.module.css";

type Tab = "review" | "datasets" | "experiments" | "judge";
type Queue = { pending: number; completed: number; total: number; progress: number; results: { id: string; trace_id: string; locked: boolean; locked_by_me: boolean }[]; rules: Record<string, { enabled: boolean; sample_rate: number }>; jev_check?: { reviewed: number; missed: number; truncated: boolean } | null };
type Item = { id: string; trace_id: string; question: string; answer: string; tools: string[]; latency_ms?: number | null; feedback?: "up" | "down" | null; jev?: { reasons: string[]; check: boolean } | null };
type Verdict = keyof typeof VERDICT;
type Last = { id: string; title: string; verdict: Verdict; memo: string };
type Dataset = { name: string };
type DatasetItem = { id: string; input: unknown; metadata: Record<string, unknown>; source_trace_id: string | null };
type Run = { run_name: string; dataset: string; prompt_label: string; score: number | null };
type CompareRow = { item_id: string; score_delta: number | null; cost_delta: number | null; latency_delta: number | null; regressed: boolean };
type Judge = { enabled: boolean; sample_rate: number; daily_budget: number; spent: number; agreement: number | null; paired: number; agree: number };

const DATASET_NAMES: Record<string, string> = { "kbo-user-classifier": "분류 모델용 (직접 추가)", "kbo-user-answer": "답변용 (직접 추가)", "kbo-feedback-reviewed": "검수 데이터셋" };
const datasetLabel = (name: string) => DATASET_NAMES[name] ?? name;
// 분류 모델용 데이터셋은 답변 실험 대상이 아니다.
const answerable = (rows: Dataset[]) => rows.filter(row => row.name !== "kbo-user-classifier");

// 새 항목의 input 은 {question, history}. 예전 항목은 질문 글 그대로다.
function datasetInput(value: unknown) {
  const row = value as { question?: unknown; history?: { role: string; content: string }[] } | null;
  if (typeof row?.question !== "string") return show(value);
  return <>
    {!!row.history?.length && <details><summary>앞 대화 {row.history.length}개</summary>
      {row.history.map((turn, index) => <p key={index} className={shared.muted}>{turn.role === "ai" ? "AI" : "사용자"}: {turn.content}</p>)}
    </details>}
    {row.question}
  </>;
}

const num = (value: number | null) => value == null ? "—" : value;
const tone = (value: number | null, invert = false) => value == null ? shared.muted : (invert ? value > 0 : value < 0) ? styles.down : value === 0 ? shared.muted : styles.up;

const post = <T,>(path: string, body?: unknown) => send<T>(path, "POST", body);
const claim = (id: string) => post<Item>(`/api/admin/llmops/evals/queue/${encodeURIComponent(id)}/`);
const review = (id: string, body: { verdict: Verdict; memo: string; change?: boolean }) =>
  post<{ next_id: string | null }>(`/api/admin/llmops/evals/queue/${encodeURIComponent(id)}/review/`, body);
const release = (id: string) => send(`/api/admin/llmops/evals/queue/${encodeURIComponent(id)}/`, "DELETE");
// 잠기지 않았거나 내 것인 첫 항목. 건너뛴 항목은 뺀다.
const openable = (data: Queue, skipped: string[] = []) => data.results.find(row => (!row.locked || row.locked_by_me) && !skipped.includes(row.id));
const FEEDBACK = { up: "좋아요", down: "아쉬워요" };
// 대화를 보러 나갔다 와도 남게 메모를 이 탭에 둔다. 읽지 못하거나 깨진 값은 빈 메모다.
const MEMO_KEY = "kbo-llmops-eval-memo";
const NO_MEMO = { id: "", text: "" };
function storedMemo(): typeof NO_MEMO {
  try {
    const saved = JSON.parse(sessionStorage.getItem(MEMO_KEY) || "null");
    if (typeof saved?.id === "string" && typeof saved.text === "string") return saved;
  } catch { /* 빈 메모 */ }
  return NO_MEMO;
}

export default function LlmopsEvalsPage() {
  const [tab, setTab] = useState<Tab>("review");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const saving = useRef(false);
  const skipped = useRef<string[]>([]); // 이번 검수에서 건너뛴 항목
  const itemRef = useRef<HTMLElement>(null);
  const [busy, setBusy] = useState(false);
  const [queue, setQueue] = useState<Queue | null>(null);
  const [item, setItem] = useState<Item | null>(null);
  // 메모는 항목 id와 묶는다. 다른 항목이 열리면 보이지도 저장되지도 않는다.
  const [memo, setMemo] = useState(NO_MEMO);
  // sessionStorage 는 서버에 없어 그린 뒤에 읽는다.
  useEffect(() => { queueMicrotask(() => setMemo(storedMemo())); }, []);
  const writeMemo = (next: typeof NO_MEMO) => { setMemo(next); sessionStorage.setItem(MEMO_KEY, JSON.stringify(next)); };
  const [expired, setExpired] = useState(""); // 저장할 때 잠금이 만료된 항목
  const [last, setLast] = useState<Last | null>(null);
  const [changing, setChanging] = useState(false);
  const tabRef = useRef(tab);
  useEffect(() => { tabRef.current = tab; }, [tab]);
  const [addingFor, setAddingFor] = useState("");
  const datasetButton = useRef<HTMLButtonElement>(null);
  const [datasets, setDatasets] = useState<Dataset[] | null>(null);
  const [dataset, setDataset] = useState("kbo-feedback-reviewed");
  // 어느 데이터셋의 항목인지 같이 둬서, 바꾸는 동안 앞의 빈 목록을 새 데이터셋의 0건으로 보이지 않는다.
  const [datasetItems, setDatasetItems] = useState<{ name: string; rows: DatasetItem[] } | null>(null);
  const [runs, setRuns] = useState<Run[] | null>(null);
  const [experimentOn, setExperimentOn] = useState(false);
  const [label, setLabel] = useState("production");
  const [baseline, setBaseline] = useState("");
  const [candidate, setCandidate] = useState("");
  const [compare, setCompare] = useState<CompareRow[] | null>(null);
  const [judge, setJudge] = useState<Judge | null>(null);

  const fail = useCallback((cause: unknown) => {
    setError(failText(cause));
  }, []);

  const refresh = useCallback(async (signal?: AbortSignal) => {
    setBusy(true); setError("");
    try {
      if (tab === "review") {
        const data = await load<Queue>("/api/admin/llmops/evals/queue/", signal);
        if (signal?.aborted) return;
        setQueue(data);
      } else if (tab === "datasets" || tab === "experiments") {
        const data = await load<{ results: Dataset[] }>("/api/admin/llmops/evals/datasets/", signal);
        if (signal?.aborted) return;
        setDatasets(data.results);
        const choices = tab === "experiments" ? answerable(data.results) : data.results;
        if (choices.length && !choices.some(row => row.name === dataset)) { setDataset(choices[0].name); return; }
        if (tab === "datasets") {
          if (!choices.length) { setDatasetItems({ name: dataset, rows: [] }); return; }
          const detail = await load<{ results: DatasetItem[] }>(`/api/admin/llmops/evals/datasets/${encodeURIComponent(dataset)}/`, signal);
          if (signal?.aborted) return;
          setDatasetItems({ name: dataset, rows: detail.results });
        } else {
          const experiments = await load<{ results: Run[]; enabled: boolean }>("/api/admin/llmops/evals/experiments/", signal);
          if (signal?.aborted) return;
          setRuns(experiments.results); setExperimentOn(experiments.enabled);
        }
      } else {
        const data = await load<Judge>("/api/admin/llmops/evals/judge/", signal);
        if (!signal?.aborted) setJudge(data);
      }
    } catch (cause) { if (!signal?.aborted) fail(cause); }
    finally { if (!signal?.aborted) setBusy(false); }
  }, [tab, dataset, fail]);

  useEffect(() => {
    const controller = new AbortController();
    queueMicrotask(() => { if (!controller.signal.aborted) void refresh(controller.signal); });
    return () => controller.abort();
  }, [tab, dataset]); // eslint-disable-line react-hooks/exhaustive-deps

  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true); setError(""); setNotice("");
    try { await fn(); } catch (cause) { fail(cause); }
    finally { setBusy(false); }
  };

  const items = datasetItems?.name === dataset ? datasetItems.rows : null;
  const claimable = queue && openable(queue);
  // 첫 잠금은 이 클릭에서, 이후는 판정을 저장한 뒤 다음 항목을 자동으로 잠근다. 탭을 열거나 새로고침할 때는 claim을 보내지 않는다.
  const start = async () => {
    // 저장 중에 다른 항목을 열면 늦게 온 저장 응답이 그 항목과 메모를 지운다.
    if (saving.current) return;
    await act(async () => {
      const data = await load<Queue>("/api/admin/llmops/evals/queue/");
      setQueue(data);
      // 건너뛴 것만 남았을 때 처음부터 다시 연다. 다음 항목 잠금이 실패해도 건너뛴 항목은 다시 열지 않는다.
      let free = openable(data, skipped.current);
      if (!free) { skipped.current = []; free = openable(data); }
      // 부르는 사이 다른 탭으로 갔으면 보지 않는 항목을 잠그지 않는다.
      if (free && tabRef.current === "review") setItem(await claim(free.id));
    });
  };
  useEffect(() => { itemRef.current?.focus(); }, [item?.id]);

  // 다음 항목을 연다. 그 사이 다른 탭으로 갔으면 보지 않는 항목을 잠그지 않는다.
  const openNext = async (id: string | undefined) => {
    if (tabRef.current !== "review") return;
    if (id) setItem(await claim(id)); else setNotice("열 수 있는 항목은 모두 건너뛰었어요.");
  };

  const save = async (verdict: Verdict) => {
    if (busy || saving.current || !item) return;
    saving.current = true;
    setBusy(true); setError(""); setNotice(""); setExpired("");
    const text = memo.id === item.id ? memo.text : "";
    try {
      // 409는 잠금 만료다. 쓴 메모를 둔 채 다시 잠글 수 있게 한다.
      const saved = await review(item.id, { verdict, memo: text }).catch(cause => {
        if (cause instanceof ApiError && cause.status === 409) setExpired(item.id);
        throw cause;
      });
      // 저장한 항목은 바로 비운다. 다음 항목을 못 열어도 저장에 실패한 것처럼 남지 않는다.
      // 저장한 항목의 메모만 지운다.
      if (storedMemo().id === item.id) sessionStorage.removeItem(MEMO_KEY);
      setItem(null); setMemo(current => current.id === item.id ? NO_MEMO : current); setChanging(false);
      setLast({ id: item.id, title: (item.question || item.trace_id).slice(0, 30), verdict, memo: text });
      const data = await load<Queue>("/api/admin/llmops/evals/queue/");
      setQueue(data);
      if (saved.next_id) await openNext(skipped.current.includes(saved.next_id) ? openable(data, skipped.current)?.id : saved.next_id);
    } catch (cause) { fail(cause); }
    finally { saving.current = false; setBusy(false); }
  };
  // 판정 없이 넘긴다. 내 잠금만 풀고 항목은 대기열에 남는다. 못 풀면 항목과 메모를 그대로 둔다.
  const skip = async () => {
    if (busy || saving.current || !item) return;
    saving.current = true;
    setBusy(true); setError(""); setNotice("");
    try {
      await release(item.id);
      skipped.current.push(item.id);
      setItem(null); setExpired("");
      const data = await load<Queue>("/api/admin/llmops/evals/queue/");
      setQueue(data);
      await openNext(openable(data, skipped.current)?.id);
    } catch (cause) { fail(cause); }
    finally { saving.current = false; setBusy(false); }
  };
  const relock = async () => {
    // 저장·건너뛰기와 한 번에 하나만 돈다. 겹치면 방금 건너뛴 항목이 다시 잠겨 열린다.
    if (busy || saving.current) return;
    saving.current = true;
    await act(async () => {
      const claimed = await claim(expired).catch(async cause => {
        // 409는 남이 잠갔거나 끝난 항목이다. 비우고 대기열을 다시 읽는다. 메모는 항목 id에 묶여 남는다.
        if (cause instanceof ApiError && cause.status === 409) {
          setItem(null); setExpired("");
          setQueue(await load<Queue>("/api/admin/llmops/evals/queue/"));
        }
        throw cause;
      });
      setItem(claimed); setExpired("");
      itemRef.current?.focus();
    });
    saving.current = false;
  };
  // 본인이 끝낸 항목은 잠금 없이 다시 판정한다. 다음 항목으로 넘어가지 않는다.
  const changeVerdict = (verdict: Verdict) => act(async () => {
    if (!last) return;
    await review(last.id, { verdict, memo: last.memo, change: true });
    setLast({ ...last, verdict }); setChanging(false);
  });

  // 단축키는 초점이 검수 영역 안에 있을 때만 받는다.
  const onShortcut = ({ nativeEvent: event }: { nativeEvent: KeyboardEvent }) => {
    if (event.repeat || keyBlocked(event)) return;
    if (event.key === "1") void save("correct");
    if (event.key === "2") void save("incorrect");
    if (event.key === "3") void save("unsafe");
  };
  const why = item && [item.feedback && FEEDBACK[item.feedback], item.latency_ms != null && fmtMs(item.latency_ms)].filter(Boolean).join(" · ");
  const choices = answerable(datasets || []);
  const ready = choices.some(row => row.name === dataset);

  return <main>
    <h2 className="sr-only">평가</h2>
    <div className={shared.seg} role="group" aria-label="평가 탭">
      {([["review", "검수"], ["datasets", "데이터셋"], ["experiments", "실험"], ["judge", "자동 채점"]] as const).map(([id, title]) =>
        <button key={id} type="button" aria-pressed={tab === id} onClick={() => { setTab(id); setItem(null); setCompare(null); setNotice(""); setExpired(""); setLast(null); }}>{title}</button>)}
    </div>
    {error && <p className={shared.error} role="alert">{error}</p>}
    <p role="status" aria-live="polite" className={shared.status}>{busy ? "처리하는 중…" : notice}</p>
    {tab === "review" && <div className={styles.row}>
      <span role="status">{last && `직전: ${last.title} → ${VERDICT[last.verdict]}`}</span>
      {last && <button type="button" aria-expanded={changing} onClick={() => setChanging(!changing)}>판정 바꾸기</button>}
      {last && changing && (Object.keys(VERDICT) as Verdict[]).filter(value => value !== last.verdict).map(value =>
        <button key={value} type="button" disabled={busy} onClick={event => {
          // 저장하면 이 버튼이 사라지므로 초점을 먼저 "판정 바꾸기"로 옮긴다.
          event.currentTarget.parentElement?.querySelector("button")?.focus();
          void changeVerdict(value);
        }}>{VERDICT[value]}</button>)}
    </div>}
    {tab === "review" && queue && <>
      {queue.total > 0 && <>
        <p>검수 진행 {queue.completed}/{queue.total} · 대기 {queue.pending}</p>
        <div className={styles.progress} aria-hidden="true"><span style={{ width: `${Math.round(queue.progress * 100)}%` }} /></div>
      </>}
      {queue.jev_check && <p className={shared.muted}>무작위 확인 (최근 30일): 검수 {queue.jev_check.reviewed}건 중 놓침 {queue.jev_check.missed}건{queue.jev_check.reviewed > 0 && ` (${Math.round(queue.jev_check.missed / queue.jev_check.reviewed * 100)}%)`}{queue.jev_check.truncated && " (일부만 셌어요)"}</p>}
      {item ? <div className={styles.split} tabIndex={-1} onKeyDown={onShortcut}>
        <section ref={itemRef} tabIndex={-1} aria-label="검수 항목" className={styles.panel}>
          <h2>대화</h2>
          {why && <p><strong>{why}</strong></p>}
          {item.jev && <p><strong>{item.jev.check ? "무작위 확인 (JEV 미선택)" : `JEV 선별: ${item.jev.reasons.map(jevReasonLabel).join(" · ")}`}</strong></p>}
          <p className={shared.muted}>대화 번호 <Link href={`/admin/llmops?tab=traces&trace_ids=${encodeURIComponent(item.trace_id)}&open=1`}>{item.trace_id}</Link></p>
          <strong>질문</strong><pre className={shared.io}>{item.question || "없음"}</pre>
          <strong>답</strong><pre className={shared.io}>{show(item.answer) || "없음"}</pre>
          <strong>도구 요약</strong><p>{item.tools.map(toolLabel).join(", ") || "없음"}</p>
        </section>
        <section className={styles.panel}>
          <h2>판정</h2>
          <div className={styles.row}>
            <button type="button" disabled={busy} onClick={() => void save("correct")}>1 맞음</button>
            <button type="button" disabled={busy} onClick={() => void save("incorrect")}>2 틀림</button>
            <button type="button" className={shared.danger} disabled={busy} onClick={() => void save("unsafe")}>3 위험</button>
            <button type="button" disabled={busy} onClick={() => void skip()}>건너뛰기</button>
          </div>
          {expired === item.id && <div className={styles.row}><button type="button" disabled={busy} onClick={() => void relock()}>다시 잠그기</button></div>}
          <p className={shared.muted}>단축키 1 맞음 · 2 틀림 · 3 위험</p>
          <label>메모<textarea value={memo.id === item.id ? memo.text : ""} onChange={event => writeMemo({ id: item.id, text: event.target.value })} /></label>
          <button type="button" ref={datasetButton} aria-expanded={addingFor === item.trace_id} onClick={() => setAddingFor(addingFor === item.trace_id ? "" : item.trace_id)}>데이터셋에 추가</button>
        </section>
      </div> : claimable ? <button type="button" className={shared.primary} disabled={busy} onClick={() => void start()}>검수 시작</button>
        : !busy && <p className={shared.muted}>{queue.pending > 0 ? "다른 관리자가 검수 중이에요." : "대기 중인 검수 항목이 없어요."}</p>}
      {item && addingFor === item.trace_id && <DatasetForm key={item.trace_id} traceId={item.trace_id} onClose={() => { setAddingFor(""); datasetButton.current?.focus(); }} />}
      <div className={`${styles.row} ${shared.choices}`} role="group" aria-labelledby="auto-queue">
        <strong id="auto-queue" className={shared.muted}>자동 추가</strong>
        {Object.entries(queue.rules).map(([name, rule]) =>
          <label key={name}><input type="checkbox" checked={rule.enabled} onChange={event => {
            const rules = { ...queue.rules, [name]: { ...rule, enabled: event.target.checked } };
            void post("/api/admin/llmops/evals/rules/", { rules }).then(() => { setQueue({ ...queue, rules }); setNotice("규칙을 저장했어요."); }).catch(fail);
          }} /> {ruleLabel(name)} {name === "jev_pick" ? `(미선택 ${(rule.sample_rate * 100).toFixed(0)}% 확인)` : `${(rule.sample_rate * 100).toFixed(0)}%`}</label>)}
      </div>
    </>}
    {tab === "datasets" && <>
      <div className={shared.filters}>
        <label>데이터셋 <select value={dataset} onChange={event => setDataset(event.target.value)}>{(datasets || [{ name: dataset }]).map(row => <option key={row.name} value={row.name}>{datasetLabel(row.name)}</option>)}</select></label>
      </div>
      {items && (!items.length ? <>
        <p className={`${shared.muted} ${styles.note}`}>아직 추가한 항목이 없어요.</p>
        <Link href="/admin/llmops?tab=traces" className={shared.btn}>대화에서 추가</Link>
      </> : <Table label="데이터셋 항목"><thead><tr><th>항목</th><th>질문</th><th>용도</th><th>구분</th><th>개인정보</th><th>판정</th><th>대화 번호</th></tr></thead><tbody>
        {items.map(row => <tr key={row.id}><td>{row.id}</td><td><div className={shared.question}>{datasetInput(row.input)}</div></td><td>{PURPOSES[String(row.metadata?.purpose)] ?? "—"}</td><td>{SPLITS[String(row.metadata?.split)] ?? "—"}</td><td>{String(row.metadata?.pii_status || "—")}</td><td>{VERDICT[row.metadata?.verdict as keyof typeof VERDICT] ?? String(row.metadata?.verdict || "—")}</td><td>{row.source_trace_id || "—"}</td></tr>)}
      </tbody></Table>)}
    </>}
    {tab === "experiments" && runs && <>
      <p className={`${shared.muted} ${styles.note}`}>{experimentOn ? "실험 실행이 켜져 있어요." : "실험 실행이 꺼져 있어요."}</p>
      {datasets && !choices.length && <p className={shared.muted}>답변용 데이터셋이 없어요.</p>}
      <div className={shared.filters}>
        {experimentOn && <>
          <label>데이터셋 <select value={dataset} onChange={event => setDataset(event.target.value)}>{answerable(datasets || [{ name: dataset }]).map(row => <option key={row.name} value={row.name}>{datasetLabel(row.name)}</option>)}</select></label>
          <label>프롬프트 라벨 <select value={label} onChange={event => setLabel(event.target.value)}>{Object.entries(RELEASE_LABELS).map(([value, text]) => <option key={value} value={value}>{text}</option>)}</select></label>
        </>}
        <button type="button" disabled={busy || !experimentOn || !ready} onClick={() => void act(async () => { await post("/api/admin/llmops/evals/experiments/", { dataset, prompt_label: label, baseline }); await refresh(); })}>실행</button>
      </div>
      {!runs.length ? experimentOn && <p className={shared.muted}>실행한 실험이 없어요.</p> : <>
        <Table label="실험 실행 목록"><thead><tr><th>실행</th><th>데이터셋</th><th>라벨</th><th>점수</th></tr></thead><tbody>
          {runs.map(row => <tr key={row.run_name}><td>{row.run_name}</td><td>{datasetLabel(row.dataset)}</td><td>{releaseLabel(row.prompt_label)}</td><td>{num(row.score)}</td></tr>)}
        </tbody></Table>
        <div className={shared.filters}>
          <label>현재 버전 <select value={baseline} onChange={event => setBaseline(event.target.value)}><option value="">선택</option>{runs.map(row => <option key={row.run_name}>{row.run_name}</option>)}</select></label>
          <label>새 버전 <select value={candidate} onChange={event => setCandidate(event.target.value)}><option value="">선택</option>{runs.map(row => <option key={row.run_name}>{row.run_name}</option>)}</select></label>
          <button type="button" disabled={!baseline || !candidate} onClick={() => void load<{ results: CompareRow[] }>(`/api/admin/llmops/evals/experiments/compare/?baseline=${encodeURIComponent(baseline)}&candidate=${encodeURIComponent(candidate)}`).then(data => setCompare(data.results)).catch(fail)}>비교</button>
        </div>
      </>}
      {compare && <Table label="실험 비교"><thead><tr><th>항목</th><th>점수 차이</th><th>비용 차이</th><th>응답 시간 차이</th></tr></thead><tbody>
        {compare.map(row => <tr key={row.item_id}><td>{row.item_id}</td><td className={tone(row.score_delta)}>{num(row.score_delta)}</td><td className={tone(row.cost_delta, true)}>{num(row.cost_delta)}</td><td className={tone(row.latency_delta, true)}>{num(row.latency_delta)}</td></tr>)}
      </tbody></Table>}
    </>}
    {tab === "judge" && judge && <>
      {!judge.enabled && !judge.paired ? <p className={`${shared.muted} ${styles.note}`}>자동 채점이 꺼져 있어요.</p> : <dl className={shared.facts}>
        {[["상태", judge.enabled ? "켜짐" : "꺼짐"], ["샘플 비율", judge.sample_rate], ["일 예산", fmtCost(judge.daily_budget)], ["오늘 사용", fmtCost(judge.spent)], ["일치율", judge.agreement == null ? "—" : `${Math.round(judge.agreement * 1000) / 10}%`], ["비교 건수", `${judge.agree}/${judge.paired}`]].map(([name, value]) =>
          <div key={String(name)}><dt>{name}</dt><dd>{String(value)}</dd></div>)}
      </dl>}
      <button type="button" disabled={busy || !judge.enabled} onClick={() => void act(async () => setJudge(await post<Judge>("/api/admin/llmops/evals/judge/")))}>샘플 채점</button>
    </>}
  </main>;
}
