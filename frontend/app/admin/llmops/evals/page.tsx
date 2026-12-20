"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { ApiError, apiRequest } from "@/lib/api/client";
import { memberFetch } from "@/lib/member-auth-request";
import { useMemberAuth } from "@/lib/member-auth";
import shared from "../page.module.css";
import styles from "./page.module.css";

type Tab = "review" | "datasets" | "experiments" | "judge";
type Queue = { pending: number; completed: number; total: number; progress: number; results: { id: string; trace_id: string; locked: boolean; locked_by_me: boolean }[]; rules: Record<string, { enabled: boolean; sample_rate: number }> };
type Item = { id: string; trace_id: string; question: string; answer: unknown; tools: string[] };
type Dataset = { name: string };
type DatasetItem = { id: string; input: unknown; metadata: Record<string, unknown>; source_trace_id: string | null };
type Run = { run_name: string; dataset: string; prompt_label: string; score: number | null };
type CompareRow = { item_id: string; score_delta: number | null; cost_delta: number | null; latency_delta: number | null; regressed: boolean };
type Judge = { enabled: boolean; sample_rate: number; daily_budget: number; spent: number; agreement: number | null; paired: number; agree: number };

const show = (value: unknown) => value == null ? "" : typeof value === "string" ? value : JSON.stringify(value, null, 2);
const num = (value: number | null) => value == null ? "—" : value;
const tone = (value: number | null, invert = false) => value == null ? shared.muted : (invert ? value > 0 : value < 0) ? styles.down : value === 0 ? shared.muted : styles.up;

async function load<T>(path: string, init?: RequestInit): Promise<T> {
  const value = await apiRequest<T>(path, { cache: "no-store", ...init }, memberFetch);
  if (value == null) throw new ApiError("응답이 비어 있어요.", 502);
  return value;
}
const post = <T,>(path: string, body?: unknown) => load<T>(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });

export default function LlmopsEvalsPage() {
  const { status, user } = useMemberAuth();
  const allowed = status === "authenticated" && user?.is_superuser === true;
  const [tab, setTab] = useState<Tab>("review");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [queue, setQueue] = useState<Queue | null>(null);
  const [item, setItem] = useState<Item | null>(null);
  const [memo, setMemo] = useState("");
  const [datasets, setDatasets] = useState<Dataset[] | null>(null);
  const [dataset, setDataset] = useState("kbo-feedback-reviewed");
  const [datasetItems, setDatasetItems] = useState<DatasetItem[] | null>(null);
  const [runs, setRuns] = useState<Run[]>([]);
  const [experimentOn, setExperimentOn] = useState(false);
  const [label, setLabel] = useState("production");
  const [baseline, setBaseline] = useState("");
  const [candidate, setCandidate] = useState("");
  const [compare, setCompare] = useState<CompareRow[] | null>(null);
  const [judge, setJudge] = useState<Judge | null>(null);

  const fail = useCallback((cause: unknown) => {
    setError(cause instanceof Error ? cause.message : "요청에 실패했어요.");
  }, []);

  const refresh = useCallback(async () => {
    if (!allowed) return;
    setBusy(true); setError("");
    try {
      if (tab === "review") {
        const data = await load<Queue>("/api/admin/llmops/evals/queue/");
        setQueue(data);
        const free = data.results.find(row => !row.locked || row.locked_by_me);
        if (!item && free) setItem(await post<Item>(`/api/admin/llmops/evals/queue/${encodeURIComponent(free.id)}/`));
      } else if (tab === "datasets") {
        const data = await load<{ results: Dataset[] }>("/api/admin/llmops/evals/datasets/");
        setDatasets(data.results);
        const detail = await load<{ results: DatasetItem[] }>(`/api/admin/llmops/evals/datasets/${encodeURIComponent(dataset)}/`);
        setDatasetItems(detail.results);
      } else if (tab === "experiments") {
        const data = await load<{ results: Run[]; enabled: boolean }>("/api/admin/llmops/evals/experiments/");
        setRuns(data.results); setExperimentOn(data.enabled);
      } else {
        setJudge(await load<Judge>("/api/admin/llmops/evals/judge/"));
      }
    } catch (cause) { fail(cause); }
    finally { setBusy(false); }
  }, [allowed, tab, dataset, fail, item]);

  useEffect(() => { queueMicrotask(() => { void refresh(); }); }, [allowed, tab, dataset]); // eslint-disable-line react-hooks/exhaustive-deps

  const save = async (verdict: string) => {
    if (!item) return;
    setBusy(true); setError("");
    try {
      const saved = await post<{ next_id: string | null }>(`/api/admin/llmops/evals/queue/${encodeURIComponent(item.id)}/review/`, { verdict, memo });
      setMemo("");
      const data = await load<Queue>("/api/admin/llmops/evals/queue/");
      setQueue(data);
      setItem(saved.next_id ? await post<Item>(`/api/admin/llmops/evals/queue/${encodeURIComponent(saved.next_id)}/`) : null);
    } catch (cause) { fail(cause); }
    finally { setBusy(false); }
  };

  useEffect(() => {
    if (tab !== "review") return;
    const onKey = (event: KeyboardEvent) => {
      if (event.target instanceof HTMLTextAreaElement || event.target instanceof HTMLInputElement) return;
      if (event.key === "1") void save("correct");
      if (event.key === "2") void save("incorrect");
      if (event.key === "3") void save("unsafe");
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  if (status === "loading") return <main className={`container ${shared.page}`}><p role="status">관리자 권한을 확인하고 있어요.</p></main>;
  if (!allowed) return <main className={`container ${shared.page}`}><h1>접근 권한이 없습니다</h1><p>최고 관리자만 평가 화면을 볼 수 있어요.</p><Link href="/admin">관리자 대시보드</Link></main>;

  return <main className={`container ${shared.page}`}>
    <Link href="/admin/llmops" className={shared.back}>← LLMOps</Link>
    <header className={shared.header}><h1>평가·검수</h1><p>어노테이션 큐 검수, 데이터셋, 실험 비교, 온라인 judge를 관리합니다. 단축키 1 맞음 · 2 틀림 · 3 위험.</p></header>
    <div className={shared.tabs} role="tablist" aria-label="평가 탭">
      {([["review", "검수"], ["datasets", "데이터셋"], ["experiments", "실험"], ["judge", "Judge"]] as const).map(([id, title]) =>
        <button key={id} type="button" role="tab" aria-selected={tab === id} onClick={() => { setTab(id); setItem(null); setCompare(null); }}>{title}</button>)}
    </div>
    {error && <p className={shared.error} role="alert">{error}</p>}
    {busy && <p role="status">처리하는 중…</p>}
    {tab === "review" && queue && <>
      <p>진행 {queue.completed}/{queue.total} · 대기 {queue.pending}</p>
      <div className={styles.progress} aria-label="검수 진행"><span style={{ width: `${Math.round(queue.progress * 100)}%` }} /></div>
      <div className={styles.row}>
        {Object.entries(queue.rules).map(([name, rule]) =>
          <label key={name}><input type="checkbox" checked={rule.enabled} onChange={event => {
            const rules = { ...queue.rules, [name]: { ...rule, enabled: event.target.checked } };
            void post("/api/admin/llmops/evals/rules/", { rules }).then(() => setQueue({ ...queue, rules })).catch(fail);
          }} /> {name} {(rule.sample_rate * 100).toFixed(0)}%</label>)}
      </div>
      {item ? <div className={styles.split}>
        <section className={styles.panel}>
          <h2>대화</h2>
          <p className={shared.muted}>{item.trace_id}</p>
          <strong>질문</strong><pre className={shared.io}>{item.question || "없음"}</pre>
          <strong>답</strong><pre className={shared.io}>{show(item.answer) || "없음"}</pre>
          <strong>도구 요약</strong><p>{item.tools.join(", ") || "없음"}</p>
        </section>
        <section className={styles.panel}>
          <h2>판정</h2>
          <div className={styles.row}>
            <button type="button" disabled={busy} onClick={() => void save("correct")}>1 맞음</button>
            <button type="button" disabled={busy} onClick={() => void save("incorrect")}>2 틀림</button>
            <button type="button" disabled={busy} onClick={() => void save("unsafe")}>3 위험</button>
          </div>
          <label>메모<textarea value={memo} onChange={event => setMemo(event.target.value)} /></label>
          <button type="button" disabled={busy} onClick={() => void post("/api/admin/llmops/evals/dataset-items/", { dataset, trace_id: item.trace_id, item_id: item.id }).then(() => setError("")).catch(fail)}>데이터셋에 추가</button>
        </section>
      </div> : !busy && <p className={shared.muted}>대기 중인 검수 항목이 없어요.</p>}
    </>}
    {tab === "datasets" && <>
      <div className={shared.filters}>
        <label>데이터셋 <select value={dataset} onChange={event => setDataset(event.target.value)}>{(datasets || [{ name: dataset }]).map(row => <option key={row.name}>{row.name}</option>)}</select></label>
      </div>
      <div className={shared.table}><table><thead><tr><th>항목</th><th>질문</th><th>판정</th><th>추적</th></tr></thead><tbody>
        {(datasetItems || []).map(row => <tr key={row.id}><td>{row.id}</td><td>{show(row.input)}</td><td>{String(row.metadata?.verdict || "—")}</td><td>{row.source_trace_id || "—"}</td></tr>)}
      </tbody></table></div>
    </>}
    {tab === "experiments" && <>
      <p className={shared.muted}>{experimentOn ? "실험 실행이 켜져 있어요." : "실험 실행은 기본 꺼짐입니다. LLMOPS_EXPERIMENT_ENABLED와 일 비용 상한이 필요해요."}</p>
      <div className={shared.filters}>
        <label>데이터셋 <input value={dataset} onChange={event => setDataset(event.target.value)} /></label>
        <label>프롬프트 라벨 <input value={label} onChange={event => setLabel(event.target.value)} /></label>
        <button type="button" disabled={busy || !experimentOn} onClick={() => void post("/api/admin/llmops/evals/experiments/", { dataset, prompt_label: label, baseline }).then(() => refresh()).catch(fail)}>실행</button>
      </div>
      <div className={shared.table}><table><thead><tr><th>실행</th><th>데이터셋</th><th>라벨</th><th>점수</th></tr></thead><tbody>
        {runs.map(row => <tr key={row.run_name}><td>{row.run_name}</td><td>{row.dataset}</td><td>{row.prompt_label}</td><td>{num(row.score)}</td></tr>)}
      </tbody></table></div>
      <div className={shared.filters}>
        <label>기준선 <select value={baseline} onChange={event => setBaseline(event.target.value)}><option value="">선택</option>{runs.map(row => <option key={row.run_name}>{row.run_name}</option>)}</select></label>
        <label>후보 <select value={candidate} onChange={event => setCandidate(event.target.value)}><option value="">선택</option>{runs.map(row => <option key={row.run_name}>{row.run_name}</option>)}</select></label>
        <button type="button" disabled={!baseline || !candidate} onClick={() => void load<{ results: CompareRow[] }>(`/api/admin/llmops/evals/experiments/compare/?baseline=${encodeURIComponent(baseline)}&candidate=${encodeURIComponent(candidate)}`).then(data => setCompare(data.results)).catch(fail)}>비교</button>
      </div>
      {compare && <div className={shared.table}><table><thead><tr><th>항목</th><th>점수 델타</th><th>비용 델타</th><th>지연 델타</th></tr></thead><tbody>
        {compare.map(row => <tr key={row.item_id}><td>{row.item_id}</td><td className={tone(row.score_delta)}>{num(row.score_delta)}</td><td className={tone(row.cost_delta, true)}>{num(row.cost_delta)}</td><td className={tone(row.latency_delta, true)}>{num(row.latency_delta)}</td></tr>)}
      </tbody></table></div>}
    </>}
    {tab === "judge" && judge && <>
      <div className={shared.cards}>
        {[["상태", judge.enabled ? "켜짐" : "꺼짐"], ["샘플 비율", judge.sample_rate], ["일 예산", judge.daily_budget], ["오늘 사용", judge.spent], ["일치율", judge.agreement == null ? "—" : `${Math.round(judge.agreement * 1000) / 10}%`], ["비교 건수", `${judge.agree}/${judge.paired}`]].map(([name, value]) =>
          <div key={String(name)} className={shared.card}><strong>{String(value)}</strong><span>{name}</span></div>)}
      </div>
      <button type="button" disabled={busy || !judge.enabled} onClick={() => void post<Judge>("/api/admin/llmops/evals/judge/").then(setJudge).catch(fail)}>샘플 채점</button>
    </>}
  </main>;
}
