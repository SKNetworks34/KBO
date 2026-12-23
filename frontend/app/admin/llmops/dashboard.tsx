"use client";

import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { ApiError } from "@/lib/api/client";
import { AgentsPanel, type Agents } from "./agents";
import { ClassifierPanel, type Classifier } from "./classifier";
import { ProblemClusters } from "./clusters";
import { daysAgo, failText, fmtCost, fmtMs, fmtTime, keyBlocked, kstRange, load, send, today, userTag } from "./api";
import { PeriodControls, Table } from "./ui";
import { OverviewPanel, type Overview } from "./overview";
import { PROMPT_LABELS, agentLabel, capabilityLabel, levelLabel, nodeLabel, promptLabel } from "@/lib/tool-labels";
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

const FILTERS = ["from", "to", "user", "session", "jev_allowed", "capability", "error", "model", "min_latency", "feedback", "prompt", "version", "trace_ids", "agent"] as const;
const TEXT_FILTERS = ["user", "session", "min_latency", "prompt", "version", "trace_ids"] as const;
const VIEWS_KEY = "kbo-llmops-trace-views";
// 기간·답변·질문 종류·오류·평가 밖의 필터는 "필터 더 보기"에 둔다.
const MORE = ["agent", "model", "min_latency", "user", "session", "prompt", "version", "trace_ids"] as const;
const countOf = (rows: Facet[] | undefined, value: string) => rows?.find(row => row.value === value)?.count;

function LlmopsAdminPage() {
  const search = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const tab = (["overview", "agents", "classifier", "traces", "logs"].includes(search.get("tab") || "") ? search.get("tab") : "overview") as Tab;
  const from = search.get("from") || daysAgo(6);
  const to = search.get("to") || today();
  const [reload, setReload] = useState(0);
  const [busy, setBusy] = useState(false);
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
    if (tab === "agents" || tab === "classifier") return; // 아래 효과가 부른다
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
          // "판정이 애매한 질문" 링크(open=1)는 그 대화의 상세를 바로 연다.
          setSelected(0); setPanel(search.get("open") === "1" && data.results.length === 1); setDetail(null); setPanelError(null);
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

  const clearFilters = () => {
    Object.values(timers.current).forEach(id => window.clearTimeout(id));
    setParams(Object.fromEntries(FILTERS.slice(2).map(key => [key, ""])));
    // 필터가 접혀 있으면 입력칸 대신 '필터' 버튼으로 옮긴다.
    const select = filtersRef.current?.querySelector("select");
    if (select?.offsetParent) select.focus(); else filtersRef.current?.querySelector("button")?.focus();
  };

  useEffect(() => {
    if (tab !== "traces" || !panel || !traces?.[selected]) return;
    const controller = new AbortController();
    const id = traces[selected].trace_id;
    queueMicrotask(() => { if (!controller.signal.aborted) { setBusy(true); setPanelError(null); } });
    load<TraceDetail>(`/api/admin/llmops/traces/${encodeURIComponent(id)}/`, controller.signal)
      .then(data => {
        if (controller.signal.aborted) return;
        // data.truncated(긴 입출력 잘림)는 상세 안에서만 알린다. 목록 문구는 목록 응답이 정한다.
        setDetail(data);
      })
      .catch(cause => { if (!controller.signal.aborted) setPanelError({ text: failText(cause), retry: true }); })
      .finally(() => { if (!controller.signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [tab, panel, selected, traces, detailTry]);

  // j/k와 상세의 이전/다음이 같이 쓰는 이동.
  const step = useCallback((delta: 1 | -1) => {
    setSelected(index => Math.max(0, Math.min((traces?.length ?? 1) - 1, index + delta)));
  }, [traces]);

  useEffect(() => {
    if (tab !== "traces") return;
    const onKey = (event: KeyboardEvent) => {
      if (keyBlocked(event)) return;
      if (event.key === "Escape") { restoreFocus.current = true; setPanel(false); setDetail(null); setPanelError(null); return; }
      if (!traces?.length) return;
      if (event.key === "j" || event.key === "k") {
        event.preventDefault();
        navKey.current = true;
        step(event.key === "j" ? 1 : -1);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [tab, traces, step]);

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

  const closePanel = () => { restoreFocus.current = true; setPanel(false); setDetail(null); setPanelError(null); };

  const addQueue = async (traceId: string) => {
    setPanelError(null); setNotice("");
    try { await send("/api/admin/llmops/evals/queue-items/", "POST", { trace_id: traceId }); setNotice("검수 대기에 추가했어요."); }
    catch (cause) { setPanelError({ text: failText(cause), retry: false }); }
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
    } catch (cause) { setMoreError(failText(cause)); }
    finally { setBusy(false); }
  };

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
    <PeriodControls from={from} to={to} busy={busy} onChange={setParams} onRefresh={() => setReload(value => value + 1)} />
    {(tab === "traces" || tab === "logs") && <h2 className="sr-only">{tab === "traces" ? "사용자 대화" : "오류 기록"}</h2>}
    {(tab === "traces" || tab === "logs") && <div ref={filtersRef} className={tab === "traces" && !filtersOpen ? `${styles.filters} ${styles.filtersFolded}` : styles.filters} hidden={tab === "traces" && opened}>
      {tab === "traces" && <>
        <button type="button" className={styles.filterToggle} aria-expanded={filtersOpen} onClick={() => setFiltersOpen(open => !open)}>필터{activeFilters ? ` (${activeFilters})` : ""}</button>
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
        <label>평가 <select value={search.get("feedback") || ""} onChange={event => setParams({ feedback: event.target.value })}>
          <option value="">전체</option>
          <option value="down">아쉬워요 ({countOf(facets.feedback, "down") ?? "—"}{truncated ? " 상한 내 표본" : ""})</option>
        </select></label>
        {activeFilters > 0 && <button type="button" className={styles.clearFilters} onClick={clearFilters}>필터 지우기</button>}
        {/* 필터 값에만 맡기면 '전체'로 되돌릴 때 접혀 초점이 사라진다. */}
        <details className={styles.more} open={moreOpen || MORE.some(key => search.get(key))} onToggle={event => setMoreOpen(event.currentTarget.open)}><summary>필터 더 보기</summary><div className={styles.moreBody}>
        <label>에이전트 <select value={search.get("agent") || ""} onChange={event => setParams({ agent: event.target.value })}>
          <option value="">전체</option>
          {(facets.agent || []).map(row => <option key={row.value} value={row.value}>{agentLabel(row.value)} ({row.count}{truncated ? " 상한 내 표본" : ""})</option>)}
        </select></label>
        <label>모델 <select value={search.get("model") || ""} onChange={event => setParams({ model: event.target.value })}>
          <option value="">전체</option>
          {(facets.model || []).map(row => <option key={row.value} value={row.value}>{row.value} ({row.count}{truncated ? " 상한 내 표본" : ""})</option>)}
        </select></label>
        <label>최소 응답 시간(ms) <input type="number" min={0} value={drafts.min_latency ?? search.get("min_latency") ?? ""} onChange={event => onText("min_latency", event.target.value)} onBlur={event => commitText("min_latency", event.target.value)} onKeyDown={event => { if (event.key === "Enter") commitText("min_latency", event.currentTarget.value); }} /></label>
        <label>사용자 해시 <input value={drafts.user ?? search.get("user") ?? ""} onChange={event => onText("user", event.target.value)} onBlur={event => commitText("user", event.target.value)} onKeyDown={event => { if (event.key === "Enter") commitText("user", event.currentTarget.value); }} /></label>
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
      {tab === "logs" && <label>구분 <select value={search.get("level") || ""} onChange={event => setParams({ level: event.target.value })}><option value="">경고·오류</option><option value="WARNING">경고</option><option value="ERROR">오류</option></select></label>}
    </div>}
    {kind === "unconfigured" && <p className={styles.error} role="alert">Langfuse가 설정되지 않았어요. 서버의 Langfuse 연결 설정을 확인해 주세요.</p>}
    {kind === "error" && <p className={styles.error} role="alert">{error}</p>}
    <p role="status" aria-live="polite" className={styles.status}>{busy ? "불러오는 중…" : notice}</p>
    {/* 개요는 맨 위 줄이 "대화가 없어요"를 말한다. */}
    {kind === "empty" && !busy && tab !== "overview" && <div className={styles.empty}><p>{tab === "logs" ? `이 기간에는 ${search.get("level") ? levelLabel(search.get("level")!) : "경고·오류"} 기록이 없어요.`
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
              {row.pii_status && <span className={row.pii_status === "확인 필요" ? styles.chip : styles.quietChip}>개인정보 {row.pii_status}</span>}
              {userTag(row.user_id) && <span className={styles.userTag}>{userTag(row.user_id)}</span>}
            </span>
            <span>{fmtMs(row.latency_ms)}</span>
            <span>{fmtCost(row.cost)}</span>
            <span>{fmtTime(row.start_time)}</span>
          </span>
        </button></li>)}
      </ul>
      {opened && (detail
        ? <TracePanel detail={detail} onQueue={id => void addQueue(id)} onClose={closePanel}
          onPrev={selected > 0 ? () => step(-1) : undefined} onNext={selected < traces.length - 1 ? () => step(1) : undefined}>{errorBox}</TracePanel>
        : errorBox)}
    </>}
    {moreError && <p className={styles.error} role="alert">{moreError}</p>}
    {tab === "traces" && traces && traceCursor && !opened && <button type="button" disabled={busy} onClick={() => void more("traces")}>더 보기</button>}
    {tab === "logs" && logs && logs.length > 0 && kind !== "error" && kind !== "unconfigured" && <Table label="오류 기록"><thead><tr><th>시각</th><th>구분</th><th>이름</th><th>메시지</th><th>대화 번호</th></tr></thead><tbody>
      {logs.map(row => <tr key={row.id}><td>{fmtTime(row.start_time)}</td><td>{levelLabel(row.level)}</td><td title={row.name}>{nodeLabel(row.name)}{nodeLabel(row.name) === "내부 단계" && <small className={styles.code}>{row.name}</small>}</td><td>{row.status_message || "—"}</td><td><a href={row.langfuse_url} target="_blank" rel="noopener noreferrer">{row.trace_id}</a></td></tr>)}
    </tbody></Table>}
    {tab === "logs" && logs && logCursor && <button type="button" disabled={busy} onClick={() => void more("logs")}>더 보기</button>}
  </main>;
}

export default function Page() {
  return <Suspense fallback={<p role="status">LLMOps를 불러오고 있어요.</p>}><LlmopsAdminPage /></Suspense>;
}
