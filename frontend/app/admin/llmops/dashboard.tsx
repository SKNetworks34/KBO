"use client";

import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { ApiError } from "@/lib/api/client";
import { AgentsPanel, type Agents } from "./agents";
import { ClassifierPanel, type Classifier } from "./classifier";
import { ProblemClusters } from "./clusters";
import { failText, fmtCost, fmtMs, fmtTime, keyBlocked, kstDay, kstRange, load, readRange, send, userTag } from "./api";
import { PeriodControls, Table } from "./ui";
import { OverviewPanel, type Overview } from "./overview";
import { PROMPT_LABELS, capabilityLabel, levelLabel, nodeLabel, promptLabel, toolLabel } from "@/lib/tool-labels";
import { TracePanel, type TraceDetail } from "./traces";
import styles from "./page.module.css";

type Tab = "overview" | "agents" | "classifier" | "traces" | "logs";
type Facet = { value: string; count: number };
type TraceRow = {
  trace_id: string; start_time: string; question: string; latency_ms: number | null; cost: number;
  jev_allowed: boolean | null; error: boolean; feedback: string | null; user_id?: string | null; pii_status?: string | null;
};
type LogRow = { id: string; trace_id: string; name: string; level: string; status_message: string | null; start_time: string; langfuse_url: string };
type SavedView = { name: string; query: string };

const FILTERS = ["from", "to", "q", "user", "session", "jev_allowed", "capability", "error", "model", "min_latency", "feedback", "prompt", "version", "trace_ids", "agent"] as const;
const TEXT_FILTERS = ["q", "session", "min_latency", "prompt", "version", "trace_ids"] as const;
const VIEWS_KEY = "kbo-llmops-trace-views";
// 기간·답변·질문 종류·오류·평가 밖의 필터는 "필터 더 보기"에 둔다.
const MORE = ["agent", "model", "min_latency", "session", "prompt", "version", "trace_ids"] as const;
// 응답 시간은 초로 입력받고 주소와 API에는 ms를 쓴다.
const shownValue = (key: string, value: string) => key === "min_latency" && value ? String(Number(value) / 1000) : value;
const sentValue = (key: string, value: string) => key === "min_latency" && value ? String(Math.round(Number(value) * 1000)) : value;
const countOf = (rows: Facet[] | undefined, value: string) => rows?.find(row => row.value === value)?.count;

function LlmopsAdminPage() {
  const search = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const tab = (["overview", "agents", "classifier", "traces", "logs"].includes(search.get("tab") || "") ? search.get("tab") : "overview") as Tab;
  const { from, to } = readRange(search.get("from"), search.get("to"));
  const [reload, setReload] = useState(0);
  const [busy, setBusy] = useState(false);
  const [detailBusy, setDetailBusy] = useState(false); // 상세는 닫으면 끝나야 해서 목록과 따로 센다
  const working = busy || detailBusy;
  const generation = useRef(0); // 목록을 다시 읽을 때마다 올려 그 전의 "더 보기" 응답을 버린다
  const focusRow = useRef<number | null>(null);
  const logRefs = useRef<(HTMLAnchorElement | null)[]>([]);
  const [kind, setKind] = useState<"idle" | "unconfigured" | "error" | "empty" | "ok">("idle");
  const [error, setError] = useState("");
  const [overview, setOverview] = useState<Overview | null>(null);
  const [agents, setAgents] = useState<Agents | null>(null);
  const [classifier, setClassifier] = useState<Classifier | null>(null);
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
  // 대화를 여는 뜻. 응답을 기다리는 동안 닫을 수 있는데, effect 가 쥔 주소값은 옛것이라 여기서 본다.
  const openWanted = useRef(false);
  const filtersRef = useRef<HTMLDivElement>(null);
  const errorRef = useRef<HTMLDivElement>(null);
  const [moreOpen, setMoreOpen] = useState(false);
  const [filtersOpen, setFiltersOpen] = useState(false); // 좁은 화면에서만 접힌다
  const activeFilters = FILTERS.slice(2).filter(key => search.get(key)).length;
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

  const setParams = useCallback((patch: Record<string, string>, options?: { scroll: boolean }) => {
    const next = new URLSearchParams(search.toString());
    for (const [key, value] of Object.entries(patch)) {
      if (value) next.set(key, value); else next.delete(key);
    }
    router.replace(`${pathname}?${next.toString()}`, options);
  }, [pathname, router, search]);
  // 필터를 바꾸면 링크가 남긴 open=1 도 지운다.
  const setFilter = (patch: Record<string, string>) => setParams({ ...patch, open: "" });
  const level = search.get("level") || "";
  const apiSearch = apiQuery.toString();

  const fail = useCallback((cause: unknown) => {
    if (cause instanceof ApiError && cause.status === 503) { setKind("unconfigured"); setError(""); return; }
    setKind("error");
    setError(failText(cause));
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
    generation.current++;
    if (tab === "agents" || tab === "classifier") return; // 아래 효과가 부른다
    const controller = new AbortController();
    queueMicrotask(() => { if (!controller.signal.aborted) { setBusy(true); setError(""); setNotice(""); setMoreError(""); setKind("idle"); } });
    const run = async () => {
      try {
        if (tab === "overview") {
          const data = await load<Overview>(`/api/admin/llmops/overview/?${query}`, controller.signal);
          if (controller.signal.aborted) return;
          setOverview(data); setTruncated(Boolean(data.truncated)); setKind(data.traces || data.llm_calls ? "ok" : "empty");
        } else if (tab === "traces") {
          openWanted.current = search.get("open") === "1";
          const data = await load<{ results: TraceRow[]; next_cursor: string | null; truncated: boolean; facets?: Record<string, Facet[]> }>(`/api/admin/llmops/traces/?${apiSearch}`, controller.signal);
          if (controller.signal.aborted) return;
          // 링크로 연 대화(open=1)가 이 기간에 없으면 상세에서 날짜를 읽어 그날로 옮긴다. 검수 화면은 날짜를 모른다.
          const only = search.get("open") === "1" ? search.get("trace_ids") || "" : "";
          if (only && !only.includes(",") && !data.results.length) {
            const found = await load<{ start_time?: string }>(`/api/admin/llmops/traces/${encodeURIComponent(only)}/`, controller.signal);
            if (controller.signal.aborted) return;
            const day = found.start_time ? kstDay(Date.parse(found.start_time)) : "";
            if (day && (day !== from || day !== to)) { router.replace(`${pathname}?${new URLSearchParams({ tab: "traces", trace_ids: only, ...(openWanted.current && { open: "1" }), from: day, to: day })}`); return; }
          }
          setTraces(data.results); setTraceCursor(data.next_cursor); setFacets(data.facets || {}); setTruncated(Boolean(data.truncated)); setKind(data.results.length ? "ok" : "empty");
          // "판정이 애매한 질문" 같은 링크(open=1)는 그 대화의 상세를 바로 연다.
          setSelected(0); setPanel(openWanted.current && data.results.length === 1); setDetail(null); setPanelError(null);
        } else {
          const params = new URLSearchParams({ ...kstRange(from, to), level });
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
    // open=1 만 바뀔 때(상세 닫기)는 다시 읽지 않도록 주소 객체 대신 조회에 쓰는 글자만 본다.
  }, [tab, from, to, reload, query, apiSearch, level, fail]); // eslint-disable-line react-hooks/exhaustive-deps

  // 에이전트·질문 분류는 기간만 본다. 주소의 agent= 만 바뀔 때는 다시 부르지 않는다.
  useEffect(() => {
    if (tab !== "agents" && tab !== "classifier") return;
    const controller = new AbortController();
    const { signal } = controller;
    queueMicrotask(() => { if (!signal.aborted) { setBusy(true); setError(""); setNotice(""); setKind("idle"); } });
    const request = tab === "agents"
      ? load<Agents>(`/api/admin/llmops/agents/?${query}`, signal).then(data => { if (!signal.aborted) { setAgents(data); setTruncated(Boolean(data.truncated)); } })
      : load<Classifier>(`/api/admin/llmops/classifier/?${query}`, signal).then(data => { if (!signal.aborted) { setClassifier(data); setTruncated(Boolean(data.truncated)); } });
    // 정답률은 기간과 상관없어 기간에 실행이 없어도 화면을 그린다.
    void request.then(() => { if (!signal.aborted) setKind("ok"); })
      .catch(cause => { if (!signal.aborted) fail(cause); })
      .finally(() => { if (!signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [tab, query, reload, fail]);

  useEffect(() => {
    queueMicrotask(() => setDrafts(prev => Object.fromEntries(TEXT_FILTERS.map(key => {
      const value = search.get(key) || "";
      // 치는 중인 "1.0"을 "1"로 바꾸지 않는다.
      return [key, prev[key] !== undefined && sentValue(key, prev[key]) === value ? prev[key] : shownValue(key, value)];
    }))));
  }, [search]);

  // blur와 Enter: 값이 그대로면 다시 조회하지 않는다. 그때 search가 옛 값일 수 있으므로 남은 타이머는 지우지 않는다.
  const commitText = (key: string, value: string) => {
    const next = sentValue(key, value);
    if (next === (search.get(key) || "")) return;
    window.clearTimeout(timers.current[key]);
    setFilter({ [key]: next });
  };
  // 타이머는 바로 적용한다. 주소가 바뀌기 전의 search와 비교하면 방금 지운 값이 적용되지 않는다.
  const onText = (key: string, value: string) => {
    setDrafts(prev => ({ ...prev, [key]: value }));
    window.clearTimeout(timers.current[key]);
    timers.current[key] = window.setTimeout(() => setFilter({ [key]: sentValue(key, value) }), 300);
  };

  // 누른 버튼이 사라지므로 필터 줄로 초점을 옮긴다. 필터가 접혀 있으면 '필터' 버튼으로.
  const focusFilters = () => {
    const select = filtersRef.current?.querySelector("select");
    if (select?.offsetParent) select.focus(); else filtersRef.current?.querySelector("button")?.focus();
  };
  const clearFilters = () => {
    Object.values(timers.current).forEach(id => window.clearTimeout(id));
    setFilter(Object.fromEntries(FILTERS.slice(2).map(key => [key, ""])));
    focusFilters();
  };

  useEffect(() => {
    if (tab !== "traces" || !panel || !traces?.[selected]) return;
    const controller = new AbortController();
    const id = traces[selected].trace_id;
    queueMicrotask(() => { if (!controller.signal.aborted) setDetailBusy(true); });
    load<TraceDetail>(`/api/admin/llmops/traces/${encodeURIComponent(id)}/`, controller.signal)
      .then(data => {
        if (controller.signal.aborted) return;
        // data.truncated(긴 입출력 잘림)는 상세 안에서만 알린다. 목록 문구는 목록 응답이 정한다.
        setDetail(data); setPanelError(null);
      })
      // 못 불러온 대화 대신 이전 대화를 남기지 않는다. 오류 상자는 다시 시도하는 동안에도 둔다.
      .catch(cause => { if (!controller.signal.aborted) { setDetail(null); setPanelError({ text: failText(cause), retry: true }); } })
      .finally(() => { if (!controller.signal.aborted) setDetailBusy(false); });
    return () => { controller.abort(); setDetailBusy(false); };
  }, [tab, panel, selected, traces, detailTry]);

  // j/k와 상세의 이전/다음이 같이 쓰는 이동.
  const step = useCallback((delta: 1 | -1) => {
    const next = Math.max(0, Math.min((traces?.length ?? 1) - 1, selected + delta));
    if (next !== selected) { setPanelError(null); setSelected(next); }
  }, [traces, selected]);

  const closePanel = useCallback(() => {
    openWanted.current = false;
    restoreFocus.current = true; setPanel(false); setDetail(null); setPanelError(null);
    if (search.get("open")) setParams({ open: "" }, { scroll: false });
  }, [search, setParams]);

  useEffect(() => {
    if (tab !== "traces") return;
    const onKey = (event: KeyboardEvent) => {
      if (keyBlocked(event)) return;
      if (event.key === "Escape") { closePanel(); return; }
      if (!traces?.length) return;
      if (event.key === "j" || event.key === "k") {
        event.preventDefault();
        navKey.current = true;
        step(event.key === "j" ? 1 : -1);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [tab, traces, step, closePanel]);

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

  // 상세를 못 불러오면 목록이 숨어 누른 행이 사라지므로 오류 상자의 첫 버튼으로 옮긴다.
  useEffect(() => { if (panelError && !detail) errorRef.current?.querySelector("button")?.focus(); }, [panelError, detail]);

  const addQueue = async (traceId: string) => {
    setPanelError(null); setNotice("");
    try {
      const saved = await send<{ added?: boolean | number }>("/api/admin/llmops/evals/queue-items/", "POST", { trace_id: traceId });
      setNotice(saved.added ? "검수 대기에 추가했어요." : "이미 검수 목록에 있어요.");
    } catch (cause) { setPanelError({ text: failText(cause), retry: false }); }
  };

  const more = async (kind: "traces" | "logs") => {
    const cursor = kind === "traces" ? traceCursor : logCursor;
    if (!cursor || working) return;
    const started = generation.current, shown = (kind === "traces" ? traces : logs)?.length ?? 0;
    setBusy(true); setMoreError("");
    try {
      // 마지막 쪽이면 "더 보기"가 사라지므로 새로 받은 첫 줄로 초점을 옮긴다.
      if (kind === "traces") {
        const params = new URLSearchParams(apiQuery); params.set("cursor", cursor);
        const data = await load<{ results: TraceRow[]; next_cursor: string | null; truncated: boolean }>(`/api/admin/llmops/traces/?${params}`, new AbortController().signal);
        if (started !== generation.current) return; // 그 사이 필터나 기간이 바뀌었다
        setTraces(rows => [...(rows || []), ...data.results]); setTraceCursor(data.next_cursor); setTruncated(flag => flag || data.truncated);
        if (!data.next_cursor) focusRow.current = shown;
      } else {
        const params = new URLSearchParams({ ...kstRange(from, to), level, cursor });
        const data = await load<{ results: LogRow[]; next_cursor: string | null; truncated: boolean }>(`/api/admin/llmops/logs/?${params}`, new AbortController().signal);
        if (started !== generation.current) return;
        setLogs(rows => [...(rows || []), ...data.results]); setLogCursor(data.next_cursor); setTruncated(flag => flag || data.truncated);
        if (!data.next_cursor) focusRow.current = shown;
      }
    } catch (cause) { if (started === generation.current) setMoreError(failText(cause)); }
    finally { if (started === generation.current) setBusy(false); }
  };

  useEffect(() => {
    const index = focusRow.current;
    if (index == null) return;
    focusRow.current = null;
    (tab === "traces" ? rowRefs.current[index] : logRefs.current[index])?.focus();
  }, [traces, logs, tab]);

  const saveView = () => {
    const name = viewName.trim();
    if (!name) return;
    const next = [...views.filter(item => item.name !== name), { name, query: filterQuery.toString() }];
    setViews(next); localStorage.setItem(VIEWS_KEY, JSON.stringify(next)); setViewName(""); setNotice(`보기 "${name}"을 저장했어요.`);
  };

  const promptFilter = drafts.prompt ?? search.get("prompt") ?? "";
  // 상세가 열리면 목록을 숨기고 전체 폭을 쓴다.
  const opened = panel && Boolean(detail || panelError);
  const errorBox = panelError && <div ref={errorRef} className={styles.error} role="alert"><p>{panelError.text}</p>
    {panelError.retry && <button type="button" onClick={() => setDetailTry(count => count + 1)}>다시 시도</button>}{" "}
    {!detail && <button type="button" onClick={closePanel}>← 목록</button>}</div>;

  return <main>
    <PeriodControls from={from} to={to} busy={working} onChange={setFilter} onRefresh={() => setReload(value => value + 1)} />
    {(tab === "traces" || tab === "logs") && <h2 className="sr-only">{tab === "traces" ? "사용자 대화" : "오류 기록"}</h2>}
    {(tab === "traces" || tab === "logs") && <div ref={filtersRef} className={tab === "traces" && !filtersOpen ? `${styles.filters} ${styles.filtersFolded}` : styles.filters} hidden={tab === "traces" && opened}>
      {tab === "traces" && <>
        <button type="button" className={styles.filterToggle} aria-expanded={filtersOpen} onClick={() => setFiltersOpen(open => !open)}>필터{activeFilters ? ` (${activeFilters})` : ""}</button>
        <label>질문 검색 <input type="search" value={drafts.q ?? search.get("q") ?? ""} onChange={event => onText("q", event.target.value)} onBlur={event => commitText("q", event.target.value)} onKeyDown={event => { if (event.key === "Enter" && !event.nativeEvent.isComposing) commitText("q", event.currentTarget.value); }} /></label>
        <label>답변 <select value={search.get("jev_allowed") || ""} onChange={event => setFilter({ jev_allowed: event.target.value })}>
          <option value="">전체</option>
          <option value="true">허용 ({countOf(facets.jev_allowed, "true") ?? "—"}{truncated ? " 상한 내 표본" : ""})</option>
          <option value="false">거절 ({countOf(facets.jev_allowed, "false") ?? "—"}{truncated ? " 상한 내 표본" : ""})</option>
        </select></label>
        <label>질문 종류 <select value={search.get("capability") || ""} onChange={event => setFilter({ capability: event.target.value })}>
          <option value="">전체</option>
          {(facets.capability || []).map(row => <option key={row.value} value={row.value}>{capabilityLabel(row.value)} ({row.count}{truncated ? " 상한 내 표본" : ""})</option>)}
        </select></label>
        <label>오류 <select value={search.get("error") || ""} onChange={event => setFilter({ error: event.target.value })}>
          <option value="">전체</option>
          <option value="true">오류 ({countOf(facets.error, "true") ?? "—"}{truncated ? " 상한 내 표본" : ""})</option>
          <option value="false">정상 ({countOf(facets.error, "false") ?? "—"}{truncated ? " 상한 내 표본" : ""})</option>
        </select></label>
        <label>평가 <select value={search.get("feedback") || ""} onChange={event => setFilter({ feedback: event.target.value })}>
          <option value="">전체</option>
          <option value="down">아쉬워요 ({countOf(facets.feedback, "down") ?? "—"}{truncated ? " 상한 내 표본" : ""})</option>
        </select></label>
        {search.get("user") && <button type="button" className={styles.clearFilters} aria-label={`${userTag(search.get("user")) || "사용자"} 필터 지우기`} onClick={() => { setFilter({ user: "" }); focusFilters(); }}>{userTag(search.get("user")) || "사용자"} ×</button>}
        {activeFilters > 0 && <button type="button" className={styles.clearFilters} onClick={clearFilters}>필터 지우기</button>}
        {/* 필터 값에만 맡기면 '전체'로 되돌릴 때 접혀 초점이 사라진다. */}
        <details className={styles.more} open={moreOpen || MORE.some(key => search.get(key))} onToggle={event => setMoreOpen(event.currentTarget.open)}><summary>필터 더 보기</summary><div className={styles.moreBody}>
        <label>에이전트 <select value={search.get("agent") || ""} onChange={event => setFilter({ agent: event.target.value })}>
          <option value="">전체</option>
          {(facets.agent || []).map(row => <option key={row.value} value={row.value}>{toolLabel(row.value)} ({row.count}{truncated ? " 상한 내 표본" : ""})</option>)}
        </select></label>
        <label>모델 <select value={search.get("model") || ""} onChange={event => setFilter({ model: event.target.value })}>
          <option value="">전체</option>
          {(facets.model || []).map(row => <option key={row.value} value={row.value}>{row.value} ({row.count}{truncated ? " 상한 내 표본" : ""})</option>)}
        </select></label>
        <label>최소 응답 시간(초) <input type="number" min={0} step="any" value={drafts.min_latency ?? shownValue("min_latency", search.get("min_latency") || "")} onChange={event => onText("min_latency", event.target.value)} onBlur={event => commitText("min_latency", event.target.value)} onKeyDown={event => { if (event.key === "Enter") commitText("min_latency", event.currentTarget.value); }} /></label>
        <label>세션 <input value={drafts.session ?? search.get("session") ?? ""} onChange={event => onText("session", event.target.value)} onBlur={event => commitText("session", event.target.value)} onKeyDown={event => { if (event.key === "Enter") commitText("session", event.currentTarget.value); }} /></label>
        <label><span>프롬프트{promptLabel(promptFilter) !== promptFilter && <small className={styles.code}>{promptLabel(promptFilter)}</small>}</span> <input list="prompt-names" value={promptFilter} onChange={event => onText("prompt", event.target.value)} onBlur={event => commitText("prompt", event.target.value)} onKeyDown={event => { if (event.key === "Enter") commitText("prompt", event.currentTarget.value); }} /></label>
        <datalist id="prompt-names">{Object.keys(PROMPT_LABELS).map(name => <option key={name} value={name}>{promptLabel(name)}</option>)}</datalist>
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
      {tab === "logs" && <label>구분 <select value={level} onChange={event => setFilter({ level: event.target.value })}><option value="">경고·오류</option><option value="WARNING">경고</option><option value="ERROR">오류</option></select></label>}
    </div>}
    {kind === "unconfigured" && <p className={styles.error} role="alert">Langfuse가 설정되지 않았어요. 서버의 Langfuse 연결 설정을 확인해 주세요.</p>}
    {kind === "error" && <p className={styles.error} role="alert">{error}</p>}
    <p role="status" aria-live="polite" className={styles.status}>{working ? "불러오는 중…" : notice}</p>
    {/* 개요는 맨 위 줄이 "대화가 없어요"를 말한다. */}
    {kind === "empty" && !working && tab !== "overview" && <div className={styles.empty}><p>{tab === "logs" ? `이 기간에는 ${search.get("level") ? levelLabel(search.get("level")!) : "경고·오류"} 기록이 없어요.`
      : activeFilters ? "조건에 맞는 대화가 없어요." : "이 기간에는 대화가 없어요."}</p></div>}
    {truncated && kind !== "unconfigured" && kind !== "error" && <p className={styles.muted}>페이지 상한에 도달해 일부만 표시했어요.</p>}
    {tab === "overview" && overview && kind !== "unconfigured" && kind !== "error" && <OverviewPanel data={overview} from={from} to={to} />}
    {tab === "agents" && agents && kind !== "unconfigured" && kind !== "error" && <AgentsPanel data={agents} from={from} to={to}
      picked={search.get("agent") || ""} onPick={name => setParams({ agent: name }, { scroll: false })} />}
    {tab === "classifier" && classifier && kind !== "unconfigured" && kind !== "error" && <ClassifierPanel data={classifier} from={from} to={to} />}
    {tab === "traces" && traces && kind !== "error" && kind !== "unconfigured" && <>
      <ProblemClusters from={from} to={to} reload={reload} hidden={opened} />
      <ul className={styles.list} hidden={opened || !traces.length}>
        {traces.map((row, index) => <li key={row.trace_id}><button type="button" ref={el => { rowRefs.current[index] = el; }} aria-current={selected === index ? "true" : undefined} aria-labelledby={`q-${row.trace_id}`} aria-describedby={`m-${row.trace_id}`} onClick={() => { setSelected(index); setPanel(true); }}>
          <strong id={`q-${row.trace_id}`}>{row.question || row.trace_id}</strong>
          <span id={`m-${row.trace_id}`} className={styles.traceMeta}>
            <span className={styles.chips}>
              {row.jev_allowed === false && <span className={styles.chip}>답변 거절</span>}
              {row.error && <span className={styles.chip}>오류</span>}
              {row.feedback === "down" && <span className={styles.chip}>아쉬워요</span>}
              {(row.pii_status === "가림" || row.pii_status === "확인 필요") && <span className={row.pii_status === "확인 필요" ? styles.chip : styles.quietChip}>개인정보 {row.pii_status}</span>}
              {userTag(row.user_id) && <span className={styles.userTag}>{userTag(row.user_id)}</span>}
            </span>
            <span>{fmtMs(row.latency_ms)}</span>
            <span>{fmtCost(row.cost)}</span>
            <span>{fmtTime(row.start_time)}</span>
          </span>
        </button></li>)}
      </ul>
      {opened && (detail
        ? <TracePanel detail={detail} range={`from=${from}&to=${to}`} filteredUser={search.get("user")} onQueue={id => void addQueue(id)} onClose={closePanel}
          onPrev={selected > 0 ? () => step(-1) : undefined} onNext={selected < traces.length - 1 ? () => step(1) : undefined}>{errorBox}</TracePanel>
        : errorBox)}
    </>}
    {moreError && <p className={styles.error} role="alert">{moreError}</p>}
    {tab === "traces" && traces && traceCursor && !opened && <button type="button" aria-disabled={working} onClick={() => void more("traces")}>더 보기</button>}
    {tab === "logs" && logs && logs.length > 0 && kind !== "error" && kind !== "unconfigured" && <Table label="오류 기록"><thead><tr><th>시각</th><th>구분</th><th>이름</th><th>메시지</th><th>대화 번호</th></tr></thead><tbody>
      {logs.map((row, index) => <tr key={row.id}><td>{fmtTime(row.start_time)}</td><td>{levelLabel(row.level)}</td><td title={row.name}>{nodeLabel(row.name)}{nodeLabel(row.name) === "내부 단계" && <small className={styles.code}>{row.name}</small>}</td><td>{row.status_message || "—"}</td>
        <td>{row.trace_id ? <Link ref={el => { logRefs.current[index] = el; }} href={`/admin/llmops?tab=traces&trace_ids=${encodeURIComponent(row.trace_id)}&open=1&from=${from}&to=${to}`}>{row.trace_id}</Link> : "—"}</td></tr>)}
    </tbody></Table>}
    {tab === "logs" && logs && logCursor && <button type="button" aria-disabled={working} onClick={() => void more("logs")}>더 보기</button>}
  </main>;
}

export default function Page() {
  return <Suspense fallback={<p role="status">LLMOps를 불러오고 있어요.</p>}><LlmopsAdminPage /></Suspense>;
}
