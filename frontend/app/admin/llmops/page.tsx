"use client";

import Link from "next/link";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { ApiError, apiRequest } from "@/lib/api/client";
import { memberFetch } from "@/lib/member-auth-request";
import { useMemberAuth } from "@/lib/member-auth";
import { TracePanel, type TraceDetail } from "./traces";
import styles from "./page.module.css";

type Tab = "overview" | "traces" | "logs";
type Facet = { value: string; count: number };
type Overview = {
  traces: number; llm_calls: number; input_tokens: number; output_tokens: number; total_tokens: number;
  cache_tokens: number; cache_creation_tokens: number; cache_ratio: number; cost: number; latency_p50_ms: number | null; latency_p95_ms: number | null;
  errors: number; models: { model: string; cost: number; tokens: number; calls: number }[];
  jev_reject_rate: number | null; jev_total: number; jev_rejected: number;
  jev_capabilities: { name: string; count: number; calls?: number; rejected?: number }[]; thumbs_up: number; thumbs_down: number;
  review_queue_pending: number; truncated: boolean; langfuse_url: string;
  agents?: { name: string; label: string; calls: number; cost: number; avg_latency_ms: number | null; p95_latency_ms: number | null }[];
  tools?: { name: string; label: string; calls: number; cost: number; avg_latency_ms: number | null; p95_latency_ms: number | null }[];
  course_paths?: { direct_key: string; request_key: string; direct: { count: number; p50_ms: number | null; avg_ms: number | null }; general: { count: number; p50_ms: number | null; avg_ms: number | null } };
};
type TraceRow = {
  trace_id: string; start_time: string; question: string; latency_ms: number | null; tokens: number; cost: number;
  cost_input?: number; cost_cache?: number; cost_output?: number; cost_reasoning?: number;
  cache_tokens: number; models: string[]; jev_allowed: boolean | null; error: boolean; feedback: string | null; langfuse_url: string;
};
type LogRow = { id: string; trace_id: string; name: string; level: string; status_message: string | null; start_time: string; langfuse_url: string };
type SavedView = { name: string; query: string };

const FILTERS = ["from", "to", "user", "session", "jev_allowed", "capability", "error", "model", "min_latency", "feedback", "prompt", "version", "trace_ids"] as const;
const TEXT_FILTERS = ["user", "session", "min_latency", "prompt", "version", "trace_ids"] as const;
const VIEWS_KEY = "kbo-llmops-trace-views";
const today = () => new Date().toISOString().slice(0, 10);
const daysAgo = (n: number) => new Date(Date.now() - n * 86400000).toISOString().slice(0, 10);
const pct = (value: number | null) => value == null ? "—" : `${Math.round(value * 1000) / 10}%`;
const countOf = (rows: Facet[] | undefined, value: string) => rows?.find(row => row.value === value)?.count;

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

function LlmopsAdminPage() {
  const { status, user } = useMemberAuth();
  const allowed = status === "authenticated" && user?.is_superuser === true;
  const search = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const tab = (["overview", "traces", "logs"].includes(search.get("tab") || "") ? search.get("tab") : "overview") as Tab;
  const from = search.get("from") || daysAgo(7);
  const to = search.get("to") || today();
  const [reload, setReload] = useState(0);
  const [busy, setBusy] = useState(false);
  const [kind, setKind] = useState<"idle" | "unconfigured" | "error" | "empty" | "ok">("idle");
  const [error, setError] = useState("");
  const [overview, setOverview] = useState<Overview | null>(null);
  const [traces, setTraces] = useState<TraceRow[] | null>(null);
  const [traceCursor, setTraceCursor] = useState<string | null>(null);
  const [facets, setFacets] = useState<Record<string, Facet[]>>({});
  const [detail, setDetail] = useState<TraceDetail | null>(null);
  const [selected, setSelected] = useState(0);
  const [logs, setLogs] = useState<LogRow[] | null>(null);
  const [logCursor, setLogCursor] = useState<string | null>(null);
  const [truncated, setTruncated] = useState(false);
  const [queue, setQueue] = useState(true);
  const [views, setViews] = useState<SavedView[]>([]);
  const [viewName, setViewName] = useState("");
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [panel, setPanel] = useState(false);
  const timers = useRef<Record<string, number>>({});
  const query = useMemo(() => new URLSearchParams({ from, to }).toString(), [from, to]);
  const filterQuery = useMemo(() => {
    const params = new URLSearchParams({ from, to });
    for (const key of FILTERS) {
      const value = search.get(key);
      if (value) params.set(key, value);
    }
    return params;
  }, [from, to, search]);

  const setParams = useCallback((patch: Record<string, string>) => {
    const next = new URLSearchParams(search.toString());
    for (const [key, value] of Object.entries(patch)) {
      if (value) next.set(key, value); else next.delete(key);
    }
    router.replace(`${pathname}?${next.toString()}`);
  }, [pathname, router, search]);

  const fail = useCallback((cause: unknown) => {
    if (cause instanceof ApiError && cause.status === 503) { setKind("unconfigured"); setError(""); return; }
    setKind("error");
    setError(cause instanceof Error ? cause.message : "조회에 실패했어요.");
  }, []);

  useEffect(() => {
    queueMicrotask(() => {
      try {
        const parsed = JSON.parse(localStorage.getItem(VIEWS_KEY) || "[]");
        setViews(Array.isArray(parsed) ? parsed : []);
      } catch { setViews([]); }
    });
  }, []);

  useEffect(() => {
    if (!allowed) return;
    const controller = new AbortController();
    memberFetch("/api/v2/chat/admin/llmops/evals/queue-items/", { signal: controller.signal })
      .then(response => { if (response.status === 404) setQueue(false); })
      .catch(() => {});
    return () => controller.abort();
  }, [allowed]);

  useEffect(() => {
    if (!allowed) return;
    const controller = new AbortController();
    queueMicrotask(() => { if (!controller.signal.aborted) { setBusy(true); setError(""); setKind("idle"); } });
    const run = async () => {
      try {
        if (tab === "overview") {
          const data = await load<Overview>(`/api/admin/llmops/overview/?${query}`, controller.signal);
          if (controller.signal.aborted) return;
          setOverview(data); setTruncated(Boolean(data.truncated)); setKind(data.traces || data.llm_calls ? "ok" : "empty");
        } else if (tab === "traces") {
          const data = await load<{ results: TraceRow[]; next_cursor: string | null; truncated: boolean; facets?: Record<string, Facet[]> }>(`/api/admin/llmops/traces/?${filterQuery}`, controller.signal);
          if (controller.signal.aborted) return;
          setTraces(data.results); setTraceCursor(data.next_cursor); setFacets(data.facets || {}); setTruncated(Boolean(data.truncated)); setKind(data.results.length ? "ok" : "empty");
          setSelected(0); setPanel(false); setDetail(null);
        } else {
          const params = new URLSearchParams({ from, to, level: search.get("level") || "" });
          const data = await load<{ results: LogRow[]; next_cursor: string | null; truncated: boolean }>(`/api/admin/llmops/logs/?${params}`, controller.signal);
          if (controller.signal.aborted) return;
          setLogs(data.results); setLogCursor(data.next_cursor); setTruncated(Boolean(data.truncated)); setKind(data.results.length ? "ok" : "empty");
        }
      } catch (cause) {
        if (!controller.signal.aborted) fail(cause);
      } finally {
        if (!controller.signal.aborted) setBusy(false);
      }
    };
    void run();
    return () => controller.abort();
  }, [allowed, tab, from, to, reload, query, filterQuery, search, fail]);

  useEffect(() => {
    queueMicrotask(() => setDrafts(Object.fromEntries(TEXT_FILTERS.map(key => [key, search.get(key) || ""]))));
  }, [search]);

  const commitText = (key: string, value: string) => {
    window.clearTimeout(timers.current[key]);
    setParams({ [key]: value });
  };
  const onText = (key: string, value: string) => {
    setDrafts(prev => ({ ...prev, [key]: value }));
    window.clearTimeout(timers.current[key]);
    timers.current[key] = window.setTimeout(() => setParams({ [key]: value }), 300);
  };

  useEffect(() => {
    if (tab !== "traces" || !panel || !traces?.[selected]) return;
    const controller = new AbortController();
    const id = traces[selected].trace_id;
    queueMicrotask(() => { if (!controller.signal.aborted) { setBusy(true); setError(""); } });
    load<TraceDetail>(`/api/admin/llmops/traces/${encodeURIComponent(id)}/`, controller.signal)
      .then(data => {
        if (controller.signal.aborted) return;
        setDetail(data); setTruncated(Boolean(data.truncated)); setKind("ok");
      })
      .catch(cause => { if (!controller.signal.aborted) fail(cause); })
      .finally(() => { if (!controller.signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [tab, panel, selected, traces, fail]);

  useEffect(() => {
    if (tab !== "traces") return;
    const onKey = (event: KeyboardEvent) => {
      if (event.ctrlKey || event.metaKey || event.altKey || event.isComposing) return;
      const target = event.target instanceof HTMLElement ? event.target : null;
      const tag = target?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target?.isContentEditable) return;
      if (event.key === "Escape") { setPanel(false); setDetail(null); return; }
      if (!traces?.length) return;
      if (event.key === "j" || event.key === "k") {
        event.preventDefault();
        setSelected(index => event.key === "j" ? Math.min(traces.length - 1, index + 1) : Math.max(0, index - 1));
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [tab, traces]);

  const addQueue = async (traceId: string, obsId?: string) => {
    try {
      await apiRequest("/api/v2/chat/admin/llmops/evals/queue-items/", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ trace_id: traceId, observation_id: obsId || undefined }),
      }, memberFetch);
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 404) { setQueue(false); return; }
      fail(cause);
    }
  };

  if (status === "loading") return <main><p role="status">관리자 권한을 확인하고 있어요.</p></main>;
  if (!allowed) return <main><h1>접근 권한이 없습니다</h1><p>최고 관리자만 LLMOps를 볼 수 있어요.</p><Link href="/admin">관리자 대시보드</Link></main>;

  const more = async (kind: "traces" | "logs") => {
    const cursor = kind === "traces" ? traceCursor : logCursor;
    if (!cursor) return;
    setBusy(true); setError("");
    try {
      if (kind === "traces") {
        const params = new URLSearchParams(filterQuery); params.set("cursor", cursor);
        const data = await load<{ results: TraceRow[]; next_cursor: string | null; truncated: boolean }>(`/api/admin/llmops/traces/?${params}`, new AbortController().signal);
        setTraces(rows => [...(rows || []), ...data.results]); setTraceCursor(data.next_cursor); setTruncated(flag => flag || data.truncated);
      } else {
        const params = new URLSearchParams({ from, to, level: search.get("level") || "", cursor });
        const data = await load<{ results: LogRow[]; next_cursor: string | null; truncated: boolean }>(`/api/admin/llmops/logs/?${params}`, new AbortController().signal);
        setLogs(rows => [...(rows || []), ...data.results]); setLogCursor(data.next_cursor); setTruncated(flag => flag || data.truncated);
      }
    } catch (cause) { fail(cause); }
    finally { setBusy(false); }
  };

  const saveView = () => {
    const name = viewName.trim();
    if (!name) return;
    const next = [...views.filter(item => item.name !== name), { name, query: filterQuery.toString() }];
    setViews(next); localStorage.setItem(VIEWS_KEY, JSON.stringify(next)); setViewName("");
  };

  return <main>
    <div className={styles.filters}>
      <label>시작 <input type="date" value={from} onChange={event => setParams({ from: event.target.value })} /></label>
      <label>종료 <input type="date" value={to} onChange={event => setParams({ to: event.target.value })} /></label>
      {tab === "traces" && <>
        <label>사용자 해시 <input value={drafts.user ?? search.get("user") ?? ""} onChange={event => onText("user", event.target.value)} onBlur={event => commitText("user", event.target.value)} onKeyDown={event => { if (event.key === "Enter") commitText("user", event.currentTarget.value); }} /></label>
        <label>세션 <input value={drafts.session ?? search.get("session") ?? ""} onChange={event => onText("session", event.target.value)} onBlur={event => commitText("session", event.target.value)} onKeyDown={event => { if (event.key === "Enter") commitText("session", event.currentTarget.value); }} /></label>
        <label>JEV <select value={search.get("jev_allowed") || ""} onChange={event => setParams({ jev_allowed: event.target.value })}>
          <option value="">전체</option>
          <option value="true">허용 ({countOf(facets.jev_allowed, "true") ?? "—"}{truncated ? " 상한 내 표본" : ""})</option>
          <option value="false">거절 ({countOf(facets.jev_allowed, "false") ?? "—"}{truncated ? " 상한 내 표본" : ""})</option>
        </select></label>
        <label>기능 <select value={search.get("capability") || ""} onChange={event => setParams({ capability: event.target.value })}>
          <option value="">전체</option>
          {(facets.capability || []).map(row => <option key={row.value} value={row.value}>{row.value} ({row.count}{truncated ? " 상한 내 표본" : ""})</option>)}
        </select></label>
        <label>오류 <select value={search.get("error") || ""} onChange={event => setParams({ error: event.target.value })}>
          <option value="">전체</option>
          <option value="true">오류 ({countOf(facets.error, "true") ?? "—"}{truncated ? " 상한 내 표본" : ""})</option>
          <option value="false">정상 ({countOf(facets.error, "false") ?? "—"}{truncated ? " 상한 내 표본" : ""})</option>
        </select></label>
        <label>모델 <select value={search.get("model") || ""} onChange={event => setParams({ model: event.target.value })}>
          <option value="">전체</option>
          {(facets.model || []).map(row => <option key={row.value} value={row.value}>{row.value} ({row.count}{truncated ? " 상한 내 표본" : ""})</option>)}
        </select></label>
        <label>최소 지연(ms) <input type="number" min={0} value={drafts.min_latency ?? search.get("min_latency") ?? ""} onChange={event => onText("min_latency", event.target.value)} onBlur={event => commitText("min_latency", event.target.value)} onKeyDown={event => { if (event.key === "Enter") commitText("min_latency", event.currentTarget.value); }} /></label>
        <label>평가 <select value={search.get("feedback") || ""} onChange={event => setParams({ feedback: event.target.value })}>
          <option value="">전체</option>
          <option value="down">아쉬워요 ({countOf(facets.feedback, "down") ?? "—"}{truncated ? " 상한 내 표본" : ""})</option>
        </select></label>
        <label>프롬프트 <input value={drafts.prompt ?? search.get("prompt") ?? ""} onChange={event => onText("prompt", event.target.value)} onBlur={event => commitText("prompt", event.target.value)} onKeyDown={event => { if (event.key === "Enter") commitText("prompt", event.currentTarget.value); }} /></label>
        <label>버전 <input value={drafts.version ?? search.get("version") ?? ""} onChange={event => onText("version", event.target.value)} onBlur={event => commitText("version", event.target.value)} onKeyDown={event => { if (event.key === "Enter") commitText("version", event.currentTarget.value); }} /></label>
        <label>trace_ids <input value={drafts.trace_ids ?? search.get("trace_ids") ?? ""} onChange={event => onText("trace_ids", event.target.value)} onBlur={event => commitText("trace_ids", event.target.value)} onKeyDown={event => { if (event.key === "Enter") commitText("trace_ids", event.currentTarget.value); }} /></label>
        <label>저장된 보기 <select value="" onChange={event => { const view = views.find(item => item.name === event.target.value); if (view) router.replace(`${pathname}?tab=traces&${view.query}`); }}>
          <option value="">불러오기</option>
          {views.map(item => <option key={item.name}>{item.name}</option>)}
        </select></label>
        <label>보기 이름 <input value={viewName} onChange={event => setViewName(event.target.value)} /></label>
        <button type="button" onClick={saveView}>보기 저장</button>
      </>}
      {tab === "logs" && <label>레벨 <select value={search.get("level") || ""} onChange={event => setParams({ level: event.target.value })}><option value="">WARNING·ERROR</option><option>WARNING</option><option>ERROR</option></select></label>}
      <button type="button" disabled={busy} onClick={() => setReload(value => value + 1)}>새로고침</button>
      <Link href="/admin/llmops/prompts">프롬프트 관리</Link>
    </div>
    {kind === "unconfigured" && <p className={styles.error} role="alert">Langfuse가 설정되지 않았어요. 서버의 LANGFUSE 키와 호스트를 확인해 주세요.</p>}
    {kind === "error" && <p className={styles.error} role="alert">{error}</p>}
    {busy && <p role="status">불러오는 중…</p>}
    {kind === "empty" && !busy && <div className={styles.empty}><p>이 기간에 표시할 결과가 없어요.</p></div>}
    {truncated && kind !== "unconfigured" && kind !== "error" && <p className={styles.muted}>페이지 상한에 도달해 일부만 표시했어요.</p>}
    {tab === "overview" && overview && kind !== "unconfigured" && kind !== "error" && <>
      <div className={styles.cards}>
        {[["턴", overview.traces], ["LLM 호출", overview.llm_calls], ["총 토큰", overview.total_tokens], ["캐시 토큰", overview.cache_tokens], ["캐시 생성", overview.cache_creation_tokens], ["캐시 적중률", pct(overview.cache_ratio)], ["비용", overview.cost], ["지연 p50", overview.latency_p50_ms ?? "—"], ["지연 p95", overview.latency_p95_ms ?? "—"], ["오류", overview.errors], ["JEV 거절률", pct(overview.jev_reject_rate)], ["좋아요", overview.thumbs_up], ["아쉬워요", overview.thumbs_down], ["검수 대기", overview.review_queue_pending]].map(([label, value]) =>
          <div key={String(label)} className={styles.card}><strong>{String(value)}</strong><span>{label}</span></div>)}
      </div>
      <p><a href={overview.langfuse_url} target="_blank" rel="noopener noreferrer">Langfuse 원본 화면</a></p>
      <div className={styles.table}><table><thead><tr><th>모델</th><th>호출</th><th>토큰</th><th>비용</th></tr></thead><tbody>
        {overview.models.map(row => <tr key={row.model}><td>{row.model}</td><td>{row.calls}</td><td>{row.tokens}</td><td>{row.cost}</td></tr>)}
      </tbody></table></div>
      <h2>JEV 기능별 호출·거절</h2>
      <div className={styles.table}><table><thead><tr><th>기능</th><th>호출</th><th>거절</th></tr></thead><tbody>
        {overview.jev_capabilities.map(row => <tr key={row.name}><td>{row.name}</td><td>{row.calls ?? row.count}</td><td>{row.rejected ?? 0}</td></tr>)}
      </tbody></table></div>
      <Bars rows={overview.jev_capabilities.map(row => ({ name: row.name, count: row.calls ?? row.count }))} />
      <h2>에이전트별 비용·지연</h2>
      <div className={styles.table}><table><thead><tr><th>에이전트</th><th>호출</th><th>비용</th><th>평균 지연</th><th>p95</th></tr></thead><tbody>
        {(overview.agents || []).map(row => <tr key={row.name}><td>{row.label}</td><td>{row.calls}</td><td>{row.cost}</td><td>{row.avg_latency_ms ?? "—"}</td><td>{row.p95_latency_ms ?? "—"}</td></tr>)}
      </tbody></table></div>
      <h2>도구별 비용·지연</h2>
      <div className={styles.table}><table><thead><tr><th>도구</th><th>호출</th><th>비용</th><th>평균 지연</th><th>p95</th></tr></thead><tbody>
        {(overview.tools || []).map(row => <tr key={row.name}><td>{row.name}</td><td>{row.calls}</td><td>{row.cost}</td><td>{row.avg_latency_ms ?? "—"}</td><td>{row.p95_latency_ms ?? "—"}</td></tr>)}
      </tbody></table></div>
      {overview.course_paths && <><h2>코스 직접 반환 vs 일반 경로</h2>
        <p className={styles.muted}>직접 반환 키 {overview.course_paths.direct_key} · 요청 키 {overview.course_paths.request_key}</p>
        <div className={styles.table}><table><thead><tr><th>경로</th><th>건수</th><th>평균 지연</th><th>p50</th></tr></thead><tbody>
          <tr><td>직접 반환</td><td>{overview.course_paths.direct.count}</td><td>{overview.course_paths.direct.avg_ms ?? "—"}</td><td>{overview.course_paths.direct.p50_ms ?? "—"}</td></tr>
          <tr><td>일반</td><td>{overview.course_paths.general.count}</td><td>{overview.course_paths.general.avg_ms ?? "—"}</td><td>{overview.course_paths.general.p50_ms ?? "—"}</td></tr>
        </tbody></table></div></>}
    </>}
    {tab === "traces" && traces && kind !== "error" && kind !== "unconfigured" && <div className={detail ? styles.split : undefined}>
      <ul className={styles.list}>
        {traces.map((row, index) => <li key={row.trace_id}><button type="button" aria-current={selected === index ? "true" : undefined} onClick={() => { setSelected(index); setPanel(true); }}>
          <strong>{row.question || row.trace_id}</strong>
          <div className={styles.muted}>{row.start_time} · {row.latency_ms ?? "—"}ms · 토큰 {row.tokens} · 캐시 {row.cache_tokens} · <span title={`입력 ${row.cost_input ?? 0} · 캐시 ${row.cost_cache ?? 0} · 출력 ${row.cost_output ?? 0} · 추론 ${row.cost_reasoning ?? 0}`}>비용 {row.cost}</span> · {row.models.join(", ") || "모델 없음"} · JEV {row.jev_allowed == null ? "없음" : row.jev_allowed ? "허용" : "거절"} · {row.error ? "오류" : "정상"} · {row.feedback === "up" ? "좋아요" : row.feedback === "down" ? "아쉬워요" : "평가 없음"}</div>
        </button></li>)}
      </ul>
      {detail && <TracePanel detail={detail} queue={queue} onQueue={(id, obs) => void addQueue(id, obs)} onClose={() => { setPanel(false); setDetail(null); }} />}
    </div>}
    {tab === "traces" && traces && traceCursor && <button type="button" disabled={busy} onClick={() => void more("traces")}>더 보기</button>}
    {tab === "logs" && logs && kind !== "error" && kind !== "unconfigured" && <div className={styles.table}><table><thead><tr><th>시각</th><th>레벨</th><th>이름</th><th>메시지</th><th>추적</th></tr></thead><tbody>
      {logs.map(row => <tr key={row.id}><td>{row.start_time}</td><td>{row.level}</td><td>{row.name}</td><td>{row.status_message || "—"}</td><td><a href={row.langfuse_url} target="_blank" rel="noopener noreferrer">{row.trace_id}</a></td></tr>)}
    </tbody></table></div>}
    {tab === "logs" && logs && logCursor && <button type="button" disabled={busy} onClick={() => void more("logs")}>더 보기</button>}
  </main>;
}

export default function Page() {
  return <Suspense fallback={<p role="status">LLMOps를 불러오고 있어요.</p>}><LlmopsAdminPage /></Suspense>;
}
