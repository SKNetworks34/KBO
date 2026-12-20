"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError, apiRequest } from "@/lib/api/client";
import { memberFetch } from "@/lib/member-auth-request";
import { useMemberAuth } from "@/lib/member-auth";
import styles from "./page.module.css";

type Tab = "overview" | "traces" | "logs" | "prompts";
type Overview = {
  traces: number; llm_calls: number; input_tokens: number; output_tokens: number; total_tokens: number;
  cache_tokens: number; cache_creation_tokens: number; cache_ratio: number; cost: number; latency_p50_ms: number | null; latency_p95_ms: number | null;
  errors: number; models: { model: string; cost: number; tokens: number; calls: number }[];
  jev_reject_rate: number | null; jev_total: number; jev_rejected: number;
  jev_capabilities: { name: string; count: number }[]; thumbs_up: number; thumbs_down: number;
  review_queue_pending: number; truncated: boolean; langfuse_url: string;
};
type TraceRow = {
  trace_id: string; start_time: string; question: string; latency_ms: number | null; tokens: number; cost: number;
  cache_tokens: number; models: string[]; jev_allowed: boolean | null; error: boolean; feedback: string | null; langfuse_url: string;
};
type Node = {
  id: string; type: string; name: string; start_time: string; end_time: string; latency_ms: number | null;
  model: string | null; input_tokens: number; output_tokens: number; cache_tokens: number; cost: number;
  level: string; status_message: string | null; input: unknown; output: unknown;
  prompt_name: string | null; prompt_version: number | string | null; truncated?: boolean; children: Node[];
};
type TraceDetail = TraceRow & { tree: Node[]; scores: { id: string; name: string; value: unknown; comment?: string }[]; latency_ms: number | null; truncated?: boolean };
type LogRow = { id: string; trace_id: string; name: string; level: string; status_message: string | null; start_time: string; langfuse_url: string };
type PromptRow = { name: string; labels: string[]; langfuse_url: string; versions: { version: number | string | null; labels: string[]; calls: number; avg_latency_ms: number | null; cost: number; thumbs_down: number }[] };

const today = () => new Date().toISOString().slice(0, 10);
const daysAgo = (n: number) => new Date(Date.now() - n * 86400000).toISOString().slice(0, 10);
const show = (value: unknown) => value == null ? "" : typeof value === "string" ? value : JSON.stringify(value, null, 2);
const pct = (value: number | null) => value == null ? "—" : `${Math.round(value * 1000) / 10}%`;

async function load<T>(path: string, signal: AbortSignal): Promise<T> {
  const value = await apiRequest<T>(path, { cache: "no-store", signal }, memberFetch);
  if (value == null) throw new ApiError("응답이 비어 있어요.", 502);
  return value;
}

function Bars({ rows }: { rows: { name: string; count: number }[] }) {
  const max = Math.max(1, ...rows.map(row => row.count));
  if (!rows.length) return <p className={styles.muted}>분포 데이터가 없어요.</p>;
  return <div>{rows.map(row => <div key={row.name} className={styles.barRow}><span>{row.name}</span><div className={styles.bar}><span style={{ width: `${row.count / max * 100}%` }} /></div><span>{row.count}</span></div>)}</div>;
}

function Tree({ nodes, origin, span }: { nodes: Node[]; origin: number; span: number }) {
  return <ul className={styles.tree}>{nodes.map(node => {
    const start = Date.parse(node.start_time), end = Date.parse(node.end_time || node.start_time);
    const left = span ? Math.max(0, (start - origin) / span * 100) : 0;
    const width = span ? Math.max(1, (end - start) / span * 100) : 1;
    return <li key={node.id}>
      <details>
        <summary>{node.type} · {node.name} · {node.latency_ms ?? "—"}ms · {node.model || "모델 없음"} · 토큰 {node.input_tokens}/{node.output_tokens} (캐시 {node.cache_tokens}) · {node.level}</summary>
        <div className={styles.time}><span style={{ left: `${left}%`, width: `${width}%` }} /></div>
        <p className={styles.muted}>{node.start_time} → {node.end_time} · 비용 {node.cost}{node.status_message ? ` · ${node.status_message}` : ""}{node.prompt_name ? ` · 프롬프트 ${node.prompt_name} v${node.prompt_version ?? "?"}` : ""}{node.truncated ? " · 입출력 잘림" : ""}</p>
        <strong>입력</strong><pre className={styles.io}>{show(node.input) || "없음"}</pre>
        <strong>출력</strong><pre className={styles.io}>{show(node.output) || "없음"}</pre>
      </details>
      {!!node.children?.length && <Tree nodes={node.children} origin={origin} span={span} />}
    </li>;
  })}</ul>;
}

export default function LlmopsAdminPage() {
  const { status, user } = useMemberAuth();
  const allowed = status === "authenticated" && user?.is_superuser === true;
  const [tab, setTab] = useState<Tab>("overview");
  const [from, setFrom] = useState(daysAgo(7));
  const [to, setTo] = useState(today());
  const [level, setLevel] = useState("");
  const [jev, setJev] = useState("");
  const [userFilter, setUserFilter] = useState("");
  const [session, setSession] = useState("");
  const [reload, setReload] = useState(0);
  const [busy, setBusy] = useState(false);
  const [kind, setKind] = useState<"idle" | "unconfigured" | "error" | "empty" | "ok">("idle");
  const [error, setError] = useState("");
  const [overview, setOverview] = useState<Overview | null>(null);
  const [traces, setTraces] = useState<TraceRow[] | null>(null);
  const [traceCursor, setTraceCursor] = useState<string | null>(null);
  const [detail, setDetail] = useState<TraceDetail | null>(null);
  const [logs, setLogs] = useState<LogRow[] | null>(null);
  const [logCursor, setLogCursor] = useState<string | null>(null);
  const [prompts, setPrompts] = useState<PromptRow[] | null>(null);
  const [truncated, setTruncated] = useState(false);
  const query = useMemo(() => new URLSearchParams({ from, to }).toString(), [from, to]);

  const fail = useCallback((cause: unknown) => {
    if (cause instanceof ApiError && cause.status === 503) { setKind("unconfigured"); setError(""); return; }
    setKind("error");
    setError(cause instanceof Error ? cause.message : "조회에 실패했어요.");
  }, []);

  useEffect(() => {
    if (!allowed) return;
    const controller = new AbortController();
    queueMicrotask(() => { if (!controller.signal.aborted) { setBusy(true); setError(""); setKind("idle"); setDetail(null); } });
    const run = async () => {
      try {
        if (tab === "overview") {
          const data = await load<Overview>(`/api/admin/llmops/overview/?${query}`, controller.signal);
          if (controller.signal.aborted) return;
          setOverview(data); setTruncated(Boolean(data.truncated)); setKind(data.traces || data.llm_calls ? "ok" : "empty");
        } else if (tab === "traces") {
          const params = new URLSearchParams({ from, to, user: userFilter, session, level, jev_allowed: jev });
          const data = await load<{ results: TraceRow[]; next_cursor: string | null; truncated: boolean }>(`/api/admin/llmops/traces/?${params}`, controller.signal);
          if (controller.signal.aborted) return;
          setTraces(data.results); setTraceCursor(data.next_cursor); setTruncated(Boolean(data.truncated)); setKind(data.results.length ? "ok" : "empty");
        } else if (tab === "logs") {
          const params = new URLSearchParams({ from, to, level });
          const data = await load<{ results: LogRow[]; next_cursor: string | null; truncated: boolean }>(`/api/admin/llmops/logs/?${params}`, controller.signal);
          if (controller.signal.aborted) return;
          setLogs(data.results); setLogCursor(data.next_cursor); setTruncated(Boolean(data.truncated)); setKind(data.results.length ? "ok" : "empty");
        } else {
          const data = await load<{ results: PromptRow[]; truncated: boolean }>(`/api/admin/llmops/prompts/?${query}`, controller.signal);
          if (controller.signal.aborted) return;
          setPrompts(data.results); setTruncated(Boolean(data.truncated)); setKind(data.results.length ? "ok" : "empty");
        }
      } catch (cause) {
        if (!controller.signal.aborted) fail(cause);
      } finally {
        if (!controller.signal.aborted) setBusy(false);
      }
    };
    void run();
    return () => controller.abort();
  }, [allowed, tab, from, to, level, jev, userFilter, session, reload, query, fail]);

  const openTrace = async (id: string) => {
    setBusy(true); setError("");
    try {
      const data = await load<TraceDetail>(`/api/admin/llmops/traces/${encodeURIComponent(id)}/`, new AbortController().signal);
      setDetail(data); setTruncated(Boolean(data.truncated)); setKind("ok");
    }
    catch (cause) { fail(cause); }
    finally { setBusy(false); }
  };

  if (status === "loading") return <main className={`container ${styles.page}`}><p role="status">관리자 권한을 확인하고 있어요.</p></main>;
  if (!allowed) return <main className={`container ${styles.page}`}><h1>접근 권한이 없습니다</h1><p>최고 관리자만 LLMOps를 볼 수 있어요.</p><Link href="/admin">관리자 대시보드</Link></main>;

  const more = async (kind: "traces" | "logs") => {
    const cursor = kind === "traces" ? traceCursor : logCursor;
    if (!cursor) return;
    setBusy(true); setError("");
    try {
      if (kind === "traces") {
        const params = new URLSearchParams({ from, to, user: userFilter, session, level, jev_allowed: jev, cursor });
        const data = await load<{ results: TraceRow[]; next_cursor: string | null; truncated: boolean }>(`/api/admin/llmops/traces/?${params}`, new AbortController().signal);
        setTraces(rows => [...(rows || []), ...data.results]); setTraceCursor(data.next_cursor); setTruncated(flag => flag || data.truncated);
      } else {
        const params = new URLSearchParams({ from, to, level, cursor });
        const data = await load<{ results: LogRow[]; next_cursor: string | null; truncated: boolean }>(`/api/admin/llmops/logs/?${params}`, new AbortController().signal);
        setLogs(rows => [...(rows || []), ...data.results]); setLogCursor(data.next_cursor); setTruncated(flag => flag || data.truncated);
      }
    } catch (cause) { fail(cause); }
    finally { setBusy(false); }
  };

  const starts = detail ? detail.tree.map(node => Date.parse(node.start_time)).filter(Number.isFinite) : [];
  const origin = starts.length ? Math.min(...starts) : 0;
  const span = detail ? Math.max(1, detail.latency_ms || 1) : 1;

  return <main className={`container ${styles.page}`}>
    <Link href="/admin" className={styles.back}>← 관리자 대시보드</Link>
    <header className={styles.header}><h1>LLMOps</h1><p>Langfuse에 쌓인 턴·호출·입출력·비용을 관리자 화면에서 확인합니다.</p></header>
    <div className={styles.tabs} role="tablist" aria-label="LLMOps 탭">
      {([["overview", "개요"], ["traces", "추적"], ["logs", "로그"], ["prompts", "프롬프트"]] as const).map(([id, label]) =>
        <button key={id} type="button" role="tab" aria-selected={tab === id} onClick={() => { setTab(id); setDetail(null); }}>{label}</button>)}
    </div>
    <div className={styles.filters}>
      <label>시작 <input type="date" value={from} onChange={event => setFrom(event.target.value)} /></label>
      <label>종료 <input type="date" value={to} onChange={event => setTo(event.target.value)} /></label>
      {tab === "traces" && <>
        <label>사용자 <input value={userFilter} onChange={event => setUserFilter(event.target.value)} /></label>
        <label>세션 <input value={session} onChange={event => setSession(event.target.value)} /></label>
        <label>레벨 <select value={level} onChange={event => setLevel(event.target.value)}><option value="">전체</option><option>WARNING</option><option>ERROR</option></select></label>
        <label>JEV <select value={jev} onChange={event => setJev(event.target.value)}><option value="">전체</option><option value="true">허용</option><option value="false">거절</option></select></label>
      </>}
      {tab === "logs" && <label>레벨 <select value={level} onChange={event => setLevel(event.target.value)}><option value="">WARNING·ERROR</option><option>WARNING</option><option>ERROR</option></select></label>}
      <button type="button" disabled={busy} onClick={() => setReload(value => value + 1)}>새로고침</button>
    </div>
    {kind === "unconfigured" && <p className={styles.error} role="alert">Langfuse가 설정되지 않았어요. 서버의 LANGFUSE 키와 호스트를 확인해 주세요.</p>}
    {kind === "error" && <p className={styles.error} role="alert">{error}</p>}
    {busy && <p role="status">불러오는 중…</p>}
    {kind === "empty" && !busy && <div className={styles.empty}><p>이 기간에 표시할 결과가 없어요.</p></div>}
    {truncated && kind !== "unconfigured" && kind !== "error" && <p className={styles.muted}>페이지 상한에 도달해 일부만 표시했어요.</p>}
    {tab === "overview" && overview && kind !== "unconfigured" && kind !== "error" && <>
      <div className={styles.cards}>
        {[["턴", overview.traces], ["LLM 호출", overview.llm_calls], ["총 토큰", overview.total_tokens], ["캐시 토큰", overview.cache_tokens], ["캐시 생성", overview.cache_creation_tokens], ["캐시 비율", pct(overview.cache_ratio)], ["비용", overview.cost], ["지연 p50", overview.latency_p50_ms ?? "—"], ["지연 p95", overview.latency_p95_ms ?? "—"], ["오류", overview.errors], ["JEV 거절률", pct(overview.jev_reject_rate)], ["좋아요", overview.thumbs_up], ["아쉬워요", overview.thumbs_down], ["검수 대기", overview.review_queue_pending]].map(([label, value]) =>
          <div key={String(label)} className={styles.card}><strong>{String(value)}</strong><span>{label}</span></div>)}
      </div>
      <p><a href={overview.langfuse_url} target="_blank" rel="noopener noreferrer">Langfuse 원본 화면</a></p>
      <div className={styles.table}><table><thead><tr><th>모델</th><th>호출</th><th>토큰</th><th>비용</th></tr></thead><tbody>
        {overview.models.map(row => <tr key={row.model}><td>{row.model}</td><td>{row.calls}</td><td>{row.tokens}</td><td>{row.cost}</td></tr>)}
      </tbody></table></div>
      <h2>JEV 기능 분포</h2>
      <Bars rows={overview.jev_capabilities} />
    </>}
    {tab === "traces" && !detail && traces && kind !== "error" && kind !== "unconfigured" && <ul className={styles.list}>
      {traces.map(row => <li key={row.trace_id}><button type="button" onClick={() => void openTrace(row.trace_id)}>
        <strong>{row.question || row.trace_id}</strong>
        <div className={styles.muted}>{row.start_time} · {row.latency_ms ?? "—"}ms · 토큰 {row.tokens} · 캐시 {row.cache_tokens} · {row.models.join(", ") || "모델 없음"} · JEV {row.jev_allowed == null ? "없음" : row.jev_allowed ? "허용" : "거절"} · {row.error ? "오류" : "정상"} · {row.feedback === "up" ? "좋아요" : row.feedback === "down" ? "아쉬워요" : "평가 없음"}</div>
      </button></li>)}
    </ul>}
    {tab === "traces" && !detail && traces && traceCursor && <button type="button" disabled={busy} onClick={() => void more("traces")}>더 보기</button>}
    {tab === "traces" && detail && <section>
      <button type="button" onClick={() => setDetail(null)}>목록으로</button>
      <h2>{detail.question || detail.trace_id}</h2>
      <p className={styles.muted}>{detail.trace_id} · {detail.latency_ms ?? "—"}ms · 토큰 {detail.tokens} · 비용 {detail.cost}</p>
      <p><a href={detail.langfuse_url} target="_blank" rel="noopener noreferrer">Langfuse에서 이 추적 열기</a></p>
      {!!detail.scores.length && <p>점수: {detail.scores.map(score => `${score.name}=${String(score.value)}`).join(", ")}</p>}
      <Tree nodes={detail.tree} origin={origin} span={Math.max(span, 1)} />
    </section>}
    {tab === "logs" && logs && kind !== "error" && kind !== "unconfigured" && <div className={styles.table}><table><thead><tr><th>시각</th><th>레벨</th><th>이름</th><th>메시지</th><th>추적</th></tr></thead><tbody>
      {logs.map(row => <tr key={row.id}><td>{row.start_time}</td><td>{row.level}</td><td>{row.name}</td><td>{row.status_message || "—"}</td><td><a href={row.langfuse_url} target="_blank" rel="noopener noreferrer">{row.trace_id}</a></td></tr>)}
    </tbody></table></div>}
    {tab === "logs" && logs && logCursor && <button type="button" disabled={busy} onClick={() => void more("logs")}>더 보기</button>}
    {tab === "prompts" && prompts && kind !== "error" && kind !== "unconfigured" && <div className={styles.table}><table><thead><tr><th>프롬프트</th><th>버전</th><th>호출</th><th>평균 지연</th><th>비용</th><th>아쉬워요</th></tr></thead><tbody>
      {prompts.flatMap(prompt => prompt.versions.map(version => <tr key={`${prompt.name}-${String(version.version)}`}><td><a href={prompt.langfuse_url} target="_blank" rel="noopener noreferrer">{prompt.name}</a></td><td>{String(version.version ?? "—")} {version.labels.join(", ")}</td><td>{version.calls}</td><td>{version.avg_latency_ms ?? "—"}</td><td>{version.cost}</td><td>{version.thumbs_down}</td></tr>))}
    </tbody></table></div>}
  </main>;
}
