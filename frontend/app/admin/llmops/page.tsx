"use client";

import Link from "next/link";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { ApiError } from "@/lib/api/client";
import { daysAgo, fmtCost, fmtMs, fmtNum, fmtTime, keyBlocked, kstRange, load, send, today } from "./api";
import { BarChart, Table } from "./ui";
import { agentLabel, capabilityLabel, levelLabel, nodeLabel, toolLabel } from "@/lib/tool-labels";
import { TracePanel, type TraceDetail } from "./traces";
import styles from "./page.module.css";

type Tab = "overview" | "traces" | "logs";
type Facet = { value: string; count: number };
type Overview = {
  traces: number; llm_calls: number; input_tokens: number; output_tokens: number; total_tokens: number;
  cache_tokens: number; cache_creation_tokens: number; cache_ratio: number; cost: number; latency_p50_ms: number | null; latency_p95_ms: number | null;
  errors: number; models: { model: string; cost: number; tokens: number; calls: number }[];
  jev_reject_rate: number | null; jev_total: number; jev_rejected: number;
  jev_capabilities: { name: string; calls: number; rejected: number }[]; thumbs_up: number; thumbs_down: number;
  review_queue_pending: number; truncated: boolean; langfuse_url: string;
  series?: { t: string; traces: number; cost: number; tokens: number; errors: number; p95_latency_ms?: number }[];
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
const pct = (value: number | null) => value == null ? "—" : `${Math.round(value * 1000) / 10}%`;
const EXTRA = ["user", "session", "prompt", "version", "trace_ids"] as const;
const countOf = (rows: Facet[] | undefined, value: string) => rows?.find(row => row.value === value)?.count;

const GROUPS: { title: string; cards: (o: Overview) => [string, string, string?, string?][] }[] = [
  { title: "볼륨", cards: o => [["대화", fmtNum(o.traces)], ["모델 호출", fmtNum(o.llm_calls)], ["총 토큰", fmtNum(o.total_tokens)]] },
  { title: "비용", cards: o => [["비용", fmtCost(o.cost)], ["캐시 토큰", fmtNum(o.cache_tokens)], ["캐시 생성", fmtNum(o.cache_creation_tokens), "프롬프트 캐시에 새로 기록한 토큰(쓰기 비용 발생)"], ["캐시 재사용률", pct(o.cache_ratio)]] },
  { title: "품질", cards: o => [["보통 응답 시간", fmtMs(o.latency_p50_ms)], ["느린 응답(상위 5%)", fmtMs(o.latency_p95_ms)], ["오류", fmtNum(o.errors)], ["답변 거절률", pct(o.jev_reject_rate)], ["좋아요", fmtNum(o.thumbs_up)], ["아쉬워요", fmtNum(o.thumbs_down)]] },
  { title: "검수", cards: o => [["검수 대기", fmtNum(o.review_queue_pending), undefined, "/admin/llmops/evals"]] },
];

// Series timestamps carry a +09:00 offset; daily buckets start at 00:00 so only the date is shown.
const seriesLabel = (t: string, daily: boolean) => daily ? `${+t.slice(5, 7)}/${+t.slice(8, 10)}` : `${+t.slice(8, 10)}일 ${t.slice(11, 13)}시`;

function Bars({ rows, format = (value: number) => String(value) }: { rows: { name: string; count: number; rejected?: number }[]; format?: (value: number) => string }) {
  const max = Math.max(0, ...rows.map(row => row.count)) || 1;
  if (!rows.length) return <p className={styles.muted}>분포 데이터가 없어요.</p>;
  return <div>{rows.map(row => {
    const rejected = row.rejected, label = rejected == null ? format(row.count) : `허용 ${fmtNum(row.count - rejected)} · 거절 ${fmtNum(rejected)}`;
    return <div key={row.name} className={styles.barRow}><span>{row.name}</span><div className={styles.bar}>{rejected == null
      ? <span style={{ width: `${row.count / max * 100}%` }} />
      : <span className={styles.barStack} style={{ width: `${row.count / max * 100}%` }}>
          <span style={{ width: `${row.count ? (row.count - rejected) / row.count * 100 : 0}%` }} />
          <span className={styles.barReject} style={{ width: `${row.count ? rejected / row.count * 100 : 0}%` }} />
        </span>}</div><span>{label}</span></div>;
  })}</div>;
}

function LlmopsAdminPage() {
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
  const [views, setViews] = useState<SavedView[]>([]);
  const [viewName, setViewName] = useState("");
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [panel, setPanel] = useState(false);
  const [notice, setNotice] = useState("");
  const [panelError, setPanelError] = useState<{ text: string; retry: boolean } | null>(null);
  const [moreError, setMoreError] = useState("");
  const [detailTry, setDetailTry] = useState(0);
  const rowRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const navKey = useRef(false);
  const restoreFocus = useRef(false);
  const timers = useRef<Record<string, number>>({});
  const query = useMemo(() => new URLSearchParams(kstRange(from, to)).toString(), [from, to]);
  const filterQuery = useMemo(() => {
    const params = new URLSearchParams({ from, to });
    for (const key of FILTERS) {
      const value = search.get(key);
      if (value) params.set(key, value);
    }
    return params;
  }, [from, to, search]);
  const apiQuery = useMemo(() => {
    const params = new URLSearchParams(filterQuery);
    const range = kstRange(from, to);
    params.set("from", range.from); params.set("to", range.to);
    return params;
  }, [filterQuery, from, to]);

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
    const controller = new AbortController();
    queueMicrotask(() => { if (!controller.signal.aborted) { setBusy(true); setError(""); setNotice(""); setKind("idle"); } });
    const run = async () => {
      try {
        if (tab === "overview") {
          const data = await load<Overview>(`/api/admin/llmops/overview/?${query}`, controller.signal);
          if (controller.signal.aborted) return;
          setOverview(data); setTruncated(Boolean(data.truncated)); setKind(data.traces || data.llm_calls ? "ok" : "empty");
        } else if (tab === "traces") {
          const data = await load<{ results: TraceRow[]; next_cursor: string | null; truncated: boolean; facets?: Record<string, Facet[]> }>(`/api/admin/llmops/traces/?${apiQuery}`, controller.signal);
          if (controller.signal.aborted) return;
          setTraces(data.results); setTraceCursor(data.next_cursor); setFacets(data.facets || {}); setTruncated(Boolean(data.truncated)); setKind(data.results.length ? "ok" : "empty");
          setSelected(0); setPanel(false); setDetail(null); setPanelError(null);
        } else {
          const params = new URLSearchParams({ ...kstRange(from, to), level: search.get("level") || "" });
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
  }, [tab, from, to, reload, query, apiQuery, search, fail]);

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
    queueMicrotask(() => { if (!controller.signal.aborted) { setBusy(true); setPanelError(null); } });
    load<TraceDetail>(`/api/admin/llmops/traces/${encodeURIComponent(id)}/`, controller.signal)
      .then(data => {
        if (controller.signal.aborted) return;
        setDetail(data); setTruncated(Boolean(data.truncated));
      })
      .catch(cause => { if (!controller.signal.aborted) setPanelError({ text: cause instanceof Error ? cause.message : "상세를 불러오지 못했어요.", retry: true }); })
      .finally(() => { if (!controller.signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [tab, panel, selected, traces, detailTry]);

  useEffect(() => {
    if (tab !== "traces") return;
    const onKey = (event: KeyboardEvent) => {
      if (keyBlocked(event)) return;
      if (event.key === "Escape") { restoreFocus.current = true; setPanel(false); setDetail(null); setPanelError(null); return; }
      if (!traces?.length) return;
      if (event.key === "j" || event.key === "k") {
        event.preventDefault();
        navKey.current = true;
        setSelected(index => event.key === "j" ? Math.min(traces.length - 1, index + 1) : Math.max(0, index - 1));
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [tab, traces]);

  useEffect(() => {
    if (!navKey.current) return;
    navKey.current = false;
    const row = rowRefs.current[selected];
    row?.scrollIntoView({ block: "nearest" });
    row?.focus();
  }, [selected]);

  useEffect(() => {
    if (panel || !restoreFocus.current) return;
    restoreFocus.current = false;
    rowRefs.current[selected]?.focus();
  }, [panel, selected]);

  const closePanel = () => { restoreFocus.current = true; setPanel(false); setDetail(null); setPanelError(null); };

  const addQueue = async (traceId: string) => {
    setPanelError(null); setNotice("");
    try { await send("/api/admin/llmops/evals/queue-items/", "POST", { trace_id: traceId }); setNotice("검수 대기에 추가했어요."); }
    catch (cause) { setPanelError({ text: cause instanceof Error ? cause.message : "검수 대기에 추가하지 못했어요.", retry: false }); }
  };

  const more = async (kind: "traces" | "logs") => {
    const cursor = kind === "traces" ? traceCursor : logCursor;
    if (!cursor) return;
    setBusy(true); setMoreError("");
    try {
      if (kind === "traces") {
        const params = new URLSearchParams(apiQuery); params.set("cursor", cursor);
        const data = await load<{ results: TraceRow[]; next_cursor: string | null; truncated: boolean }>(`/api/admin/llmops/traces/?${params}`, new AbortController().signal);
        setTraces(rows => [...(rows || []), ...data.results]); setTraceCursor(data.next_cursor); setTruncated(flag => flag || data.truncated);
      } else {
        const params = new URLSearchParams({ ...kstRange(from, to), level: search.get("level") || "", cursor });
        const data = await load<{ results: LogRow[]; next_cursor: string | null; truncated: boolean }>(`/api/admin/llmops/logs/?${params}`, new AbortController().signal);
        setLogs(rows => [...(rows || []), ...data.results]); setLogCursor(data.next_cursor); setTruncated(flag => flag || data.truncated);
      }
    } catch (cause) { setMoreError(cause instanceof Error ? cause.message : "더 불러오지 못했어요."); }
    finally { setBusy(false); }
  };

  const saveView = () => {
    const name = viewName.trim();
    if (!name) return;
    const next = [...views.filter(item => item.name !== name), { name, query: filterQuery.toString() }];
    setViews(next); localStorage.setItem(VIEWS_KEY, JSON.stringify(next)); setViewName(""); setNotice(`보기 "${name}"을 저장했어요.`);
  };

  return <main>
    <div className={styles.filters}>
      <label>시작 <input type="date" value={from} onChange={event => setParams({ from: event.target.value })} /></label>
      <label>종료 <input type="date" value={to} onChange={event => setParams({ to: event.target.value })} /></label>
      {tab === "traces" && <>
        <label>답변 <select value={search.get("jev_allowed") || ""} onChange={event => setParams({ jev_allowed: event.target.value })}>
          <option value="">전체</option>
          <option value="true">허용 ({countOf(facets.jev_allowed, "true") ?? "—"}{truncated ? " 상한 내 표본" : ""})</option>
          <option value="false">거절 ({countOf(facets.jev_allowed, "false") ?? "—"}{truncated ? " 상한 내 표본" : ""})</option>
        </select></label>
        <label>질문 종류 <select value={search.get("capability") || ""} onChange={event => setParams({ capability: event.target.value })}>
          <option value="">전체</option>
          {(facets.capability || []).map(row => <option key={row.value} value={row.value}>{capabilityLabel(row.value)} ({row.count}{truncated ? " 상한 내 표본" : ""})</option>)}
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
        <label>최소 응답 시간(ms) <input type="number" min={0} value={drafts.min_latency ?? search.get("min_latency") ?? ""} onChange={event => onText("min_latency", event.target.value)} onBlur={event => commitText("min_latency", event.target.value)} onKeyDown={event => { if (event.key === "Enter") commitText("min_latency", event.currentTarget.value); }} /></label>
        <label>평가 <select value={search.get("feedback") || ""} onChange={event => setParams({ feedback: event.target.value })}>
          <option value="">전체</option>
          <option value="down">아쉬워요 ({countOf(facets.feedback, "down") ?? "—"}{truncated ? " 상한 내 표본" : ""})</option>
        </select></label>
        <details className={styles.more} open={EXTRA.some(key => search.get(key)) || undefined}><summary>추가 필터</summary><div className={styles.moreBody}>
        <label>사용자 해시 <input value={drafts.user ?? search.get("user") ?? ""} onChange={event => onText("user", event.target.value)} onBlur={event => commitText("user", event.target.value)} onKeyDown={event => { if (event.key === "Enter") commitText("user", event.currentTarget.value); }} /></label>
        <label>세션 <input value={drafts.session ?? search.get("session") ?? ""} onChange={event => onText("session", event.target.value)} onBlur={event => commitText("session", event.target.value)} onKeyDown={event => { if (event.key === "Enter") commitText("session", event.currentTarget.value); }} /></label>
        <label>프롬프트 <input value={drafts.prompt ?? search.get("prompt") ?? ""} onChange={event => onText("prompt", event.target.value)} onBlur={event => commitText("prompt", event.target.value)} onKeyDown={event => { if (event.key === "Enter") commitText("prompt", event.currentTarget.value); }} /></label>
        <label>버전 <input value={drafts.version ?? search.get("version") ?? ""} onChange={event => onText("version", event.target.value)} onBlur={event => commitText("version", event.target.value)} onKeyDown={event => { if (event.key === "Enter") commitText("version", event.currentTarget.value); }} /></label>
        <label>대화 번호 <input value={drafts.trace_ids ?? search.get("trace_ids") ?? ""} onChange={event => onText("trace_ids", event.target.value)} onBlur={event => commitText("trace_ids", event.target.value)} onKeyDown={event => { if (event.key === "Enter") commitText("trace_ids", event.currentTarget.value); }} /></label>
        <label>저장된 보기 <select value="" onChange={event => { const view = views.find(item => item.name === event.target.value); if (view) router.replace(`${pathname}?tab=traces&${view.query}`); }}>
          <option value="">불러오기</option>
          {views.map(item => <option key={item.name}>{item.name}</option>)}
        </select></label>
        <label>보기 이름 <input value={viewName} onChange={event => setViewName(event.target.value)} /></label>
        <button type="button" onClick={saveView}>보기 저장</button>
        </div></details>
      </>}
      {tab === "logs" && <label>레벨 <select value={search.get("level") || ""} onChange={event => setParams({ level: event.target.value })}><option value="">경고·오류</option><option value="WARNING">경고</option><option value="ERROR">오류</option></select></label>}
      <button type="button" disabled={busy} onClick={() => setReload(value => value + 1)}>새로고침</button>
      <Link href="/admin/llmops/prompts" className={styles.btn}>프롬프트 관리</Link>
    </div>
    {kind === "unconfigured" && <p className={styles.error} role="alert">Langfuse가 설정되지 않았어요. 서버의 LANGFUSE 키와 호스트를 확인해 주세요.</p>}
    {kind === "error" && <p className={styles.error} role="alert">{error}</p>}
    <p role="status" aria-live="polite" className={styles.status}>{busy ? "불러오는 중…" : notice}</p>
    {kind === "empty" && !busy && <div className={styles.empty}><p>이 기간에 표시할 결과가 없어요.</p></div>}
    {truncated && kind !== "unconfigured" && kind !== "error" && <p className={styles.muted}>페이지 상한에 도달해 일부만 표시했어요.</p>}
    {tab === "overview" && overview && kind !== "unconfigured" && kind !== "error" && <>
      {GROUPS.map(group => <section key={group.title} aria-label={group.title}>
        <h2 className={styles.group}>{group.title}</h2>
        <div className={styles.cards}>
          {group.cards(overview).map(([label, value, hint, href]) => {
            const inner = <><strong>{value}</strong><span>{label}</span>{hint && <small className={styles.hint}>{hint}</small>}</>;
            return href ? <Link key={label} href={href} className={styles.card}>{inner}</Link> : <div key={label} className={styles.card} title={hint}>{inner}</div>;
          })}
        </div>
      </section>)}
      {overview.series && overview.series.length > 0 && (() => {
        const series = overview.series, daily = series.length > 0 && series[0].t.slice(11, 13) === "00" && series.every(point => point.t.slice(11, 13) === "00");
        const pts = (pick: (point: (typeof series)[number]) => number | undefined) => series.map(point => ({ label: seriesLabel(point.t, daily), value: pick(point) ?? null }));
        const latency = pts(point => point.p95_latency_ms);
        return <div className={styles.charts}>
          <section aria-label="대화 추이"><h2 className={styles.group}>{daily ? "일별" : "시간대별"} 대화</h2><BarChart points={pts(point => point.traces)} format={fmtNum} label={`${daily ? "일별" : "시간대별"} 대화`} /></section>
          <section aria-label="비용 추이"><h2 className={styles.group}>{daily ? "일별" : "시간대별"} 비용</h2><BarChart points={pts(point => point.cost)} format={fmtCost} label={`${daily ? "일별" : "시간대별"} 비용`} /></section>
          {latency.some(point => point.value != null) && <section aria-label="느린 응답 추이"><h2 className={styles.group}>{daily ? "일별" : "시간대별"} 느린 응답(상위 5%)</h2><BarChart points={latency} format={fmtMs} label={`${daily ? "일별" : "시간대별"} 느린 응답(상위 5%)`} /></section>}
        </div>;
      })()}
      <div className={styles.charts}>
        <section aria-label="모델별 비용 비중"><h2 className={styles.group}>모델별 비용</h2><Bars rows={overview.models.map(row => ({ name: row.model, count: row.cost }))} format={fmtCost} /></section>
        <section aria-label="모델별 호출 비중"><h2 className={styles.group}>모델별 호출</h2><Bars rows={overview.models.map(row => ({ name: row.model, count: row.calls }))} format={fmtNum} /></section>
        <section aria-label="구성요소별 비용 비중"><h2 className={styles.group}>구성요소별 비용</h2><Bars rows={[...(overview.agents || []).map(row => ({ name: agentLabel(row.name), count: row.cost })), ...(overview.tools || []).map(row => ({ name: toolLabel(row.name), count: row.cost }))]} format={fmtCost} /></section>
        <section aria-label="구성요소별 호출 비중"><h2 className={styles.group}>구성요소별 호출</h2><Bars rows={[...(overview.agents || []).map(row => ({ name: agentLabel(row.name), count: row.calls })), ...(overview.tools || []).map(row => ({ name: toolLabel(row.name), count: row.calls }))]} format={fmtNum} /></section>
      </div>
      <p><a href={overview.langfuse_url} target="_blank" rel="noopener noreferrer">Langfuse 원본 화면</a></p>
      <Table label="모델별 호출·비용"><thead><tr><th>모델</th><th>모델 호출</th><th>토큰</th><th>비용</th></tr></thead><tbody>
        {overview.models.map(row => <tr key={row.model}><td>{row.model}</td><td>{fmtNum(row.calls)}</td><td>{fmtNum(row.tokens)}</td><td>{fmtCost(row.cost)}</td></tr>)}
      </tbody></Table>
      <h2>질문 종류별 허용·거절</h2>
      <Bars rows={overview.jev_capabilities.map(row => ({ name: capabilityLabel(row.name), count: row.calls, rejected: row.rejected }))} />
      <h2>에이전트별 비용·응답 시간</h2>
      <Table label="에이전트별 비용·응답 시간"><thead><tr><th>에이전트</th><th>호출</th><th>비용</th><th>평균 응답 시간</th><th>느린 응답(상위 5%)</th></tr></thead><tbody>
        {(overview.agents || []).map(row => <tr key={row.name}><td>{agentLabel(row.name)}</td><td>{fmtNum(row.calls)}</td><td>{fmtCost(row.cost)}</td><td>{fmtMs(row.avg_latency_ms)}</td><td>{fmtMs(row.p95_latency_ms)}</td></tr>)}
      </tbody></Table>
      <h2>도구별 비용·응답 시간</h2>
      <Table label="도구별 비용·응답 시간"><thead><tr><th>도구</th><th>호출</th><th>비용</th><th>평균 응답 시간</th><th>느린 응답(상위 5%)</th></tr></thead><tbody>
        {(overview.tools || []).map(row => <tr key={row.name}><td>{toolLabel(row.name)}</td><td>{fmtNum(row.calls)}</td><td>{fmtCost(row.cost)}</td><td>{fmtMs(row.avg_latency_ms)}</td><td>{fmtMs(row.p95_latency_ms)}</td></tr>)}
      </tbody></Table>
      {overview.course_paths && <><h2>코스 직접 반환 vs 일반 경로</h2>
        <Table label="코스 직접 반환 vs 일반 경로"><thead><tr><th>경로</th><th>건수</th><th>평균 응답 시간</th><th>보통 응답 시간</th></tr></thead><tbody>
          <tr><td>직접 반환</td><td>{fmtNum(overview.course_paths.direct.count)}</td><td>{fmtMs(overview.course_paths.direct.avg_ms)}</td><td>{fmtMs(overview.course_paths.direct.p50_ms)}</td></tr>
          <tr><td>일반</td><td>{fmtNum(overview.course_paths.general.count)}</td><td>{fmtMs(overview.course_paths.general.avg_ms)}</td><td>{fmtMs(overview.course_paths.general.p50_ms)}</td></tr>
        </tbody></Table></>}
    </>}
    {tab === "traces" && traces && kind !== "error" && kind !== "unconfigured" && <div className={panel && (detail || panelError) ? styles.split : undefined}>
      <ul className={styles.list}>
        {traces.map((row, index) => <li key={row.trace_id}><button type="button" ref={el => { rowRefs.current[index] = el; }} aria-current={selected === index ? "true" : undefined} aria-labelledby={`q-${row.trace_id}`} aria-describedby={`m-${row.trace_id}`} onClick={() => { setSelected(index); setPanel(true); }}>
          <strong id={`q-${row.trace_id}`}>{row.question || row.trace_id}</strong>
          <span id={`m-${row.trace_id}`}>
            <span className={styles.muted}>{fmtTime(row.start_time)} · {fmtMs(row.latency_ms)} · 토큰 {fmtNum(row.tokens)} · 캐시 {fmtNum(row.cache_tokens)} · <span title={`입력 ${fmtCost(row.cost_input ?? 0)} · 캐시 ${fmtCost(row.cost_cache ?? 0)} · 출력 ${fmtCost(row.cost_output ?? 0)} · 추론 ${fmtCost(row.cost_reasoning ?? 0)}`}>{fmtCost(row.cost)}</span> · {row.models.join(", ") || "모델 없음"}</span>
            {(row.jev_allowed === false || row.error || row.feedback === "down") && <span className={styles.chips}>
              {row.jev_allowed === false && <span className={styles.chip}>답변 거절</span>}
              {row.error && <span className={styles.chip}>오류</span>}
              {row.feedback === "down" && <span className={styles.chip}>아쉬워요</span>}
            </span>}
          </span>
        </button></li>)}
      </ul>
      {panel && (detail || panelError) && <div>
        {panelError && <div className={styles.error} role="alert"><p>{panelError.text}</p>
          {panelError.retry && <button type="button" onClick={() => setDetailTry(count => count + 1)}>다시 시도</button>}{" "}
          {!detail && <button type="button" onClick={closePanel}>닫기</button>}</div>}
        {detail && <TracePanel detail={detail} onQueue={id => void addQueue(id)} onClose={closePanel} />}
      </div>}
    </div>}
    {moreError && <p className={styles.error} role="alert">{moreError}</p>}
    {tab === "traces" && traces && traceCursor && <button type="button" disabled={busy} onClick={() => void more("traces")}>더 보기</button>}
    {tab === "logs" && logs && kind !== "error" && kind !== "unconfigured" && <Table label="오류 기록"><thead><tr><th>시각</th><th>레벨</th><th>이름</th><th>메시지</th><th>대화 번호</th></tr></thead><tbody>
      {logs.map(row => <tr key={row.id}><td>{fmtTime(row.start_time)}</td><td>{levelLabel(row.level)}</td><td title={row.name}>{nodeLabel(row.name)}{nodeLabel(row.name) === "내부 단계" && <small className={styles.code}>{row.name}</small>}</td><td>{row.status_message || "—"}</td><td><a href={row.langfuse_url} target="_blank" rel="noopener noreferrer">{row.trace_id}</a></td></tr>)}
    </tbody></Table>}
    {tab === "logs" && logs && logCursor && <button type="button" disabled={busy} onClick={() => void more("logs")}>더 보기</button>}
  </main>;
}

export default function Page() {
  return <Suspense fallback={<p role="status">LLMOps를 불러오고 있어요.</p>}><LlmopsAdminPage /></Suspense>;
}
