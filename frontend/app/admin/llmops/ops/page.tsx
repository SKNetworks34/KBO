"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError } from "@/lib/api/client";
import { alertShown, alertStored, alertUnit, dayLabel, daysAgo, failText, fmtAlert, fmtCost, fmtMs, fmtTime, kstRange, load, send, today } from "../api";
import { BarChart, PeriodControls, Table } from "../ui";
import styles from "../page.module.css";

type Rule = {
  id: number; name: string; metric: string; period_hours: number; threshold: number;
  webhook_url: string; cooldown_minutes: number; enabled: boolean;
};
type EventRow = { id: number; rule_name: string; metric: string; fired_at: string; metric_value: number | null; ok: boolean; status_code: number | null; detail: string };
type Day = { date: string; value: number | null; median_7d: number | null; anomaly: boolean; traces: number };
type Cluster = { label: string; size: number; trace_ids: string[]; questions: string[]; href: string };
type Topics = { clusters: Cluster[]; method: string; count: number; cached?: boolean };
type LoadErrors = Partial<Record<"rules" | "events" | "days" | "clusters", string>>;

const METRICS = [
  ["hourly_cost", "시간당 비용"], ["p95_latency", "느린 응답"], ["error_rate", "오류율"],
  ["thumbs_down_rate", "아쉬워요 비율"], ["jev_reject_rate", "답변 거절률"],
] as const;
const ANOMALY = [["cost", "비용"], ["p95_latency", "느린 응답"], ["error_rate", "오류율"], ["thumbs_down_rate", "아쉬워요 비율"]] as const;
const METHODS: Record<string, string> = { keyword: "단어 기준", embed: "의미 기준" };
const metricText = (id: string) => METRICS.find(([key]) => key === id)?.[1] ?? id;
const emptyForm = { name: "", metric: "hourly_cost", period_hours: "1", threshold: "", webhook_url: "https://", cooldown_minutes: "60", enabled: true };

const pctText = (value: number | null) => value == null ? "—" : `${Math.round(value * 1000) / 10}%`;
const valueText = (metric: string, value: number | null) => metric === "cost" ? fmtCost(value) : metric === "p95_latency" ? fmtMs(value) : pctText(value);
const notConfigured = (cause: unknown) => cause instanceof ApiError && cause.status === 503;

function Chart({ days, metric }: { days: Day[]; metric: string }) {
  if (!days.length) return <p className={styles.muted}>이상 감지 데이터가 없어요.</p>;
  const lacks = (day: Day) => day.value != null && day.median_7d == null;
  const points = days.map(day => ({
    label: dayLabel(day.date), value: day.value, anomaly: day.anomaly, muted: lacks(day),
    note: lacks(day) ? "비교할 기록이 부족해요" : `7일 중앙값 ${valueText(metric, day.median_7d)}${day.anomaly ? " · 이상" : ""}`,
  }));
  return <>
    <BarChart points={points} format={value => valueText(metric, value)} label="일별 지표와 이상 감지" />
    {days.some(day => day.value && lacks(day)) && <p className={styles.muted}>회색 막대: 비교할 기록이 부족해요</p>}
    {days.some(day => day.anomaly) && <p className={styles.muted}>주황 막대: 직전 7일 중앙값의 배수를 넘긴 날</p>}
  </>;
}

function LoadError({ reason }: { reason: string }) {
  return <p className={styles.error} role="alert">불러오지 못했어요. {reason}</p>;
}

export default function LlmopsOpsPage() {
  const [from, setFrom] = useState(daysAgo(6));
  const [to, setTo] = useState(today());
  const [metric, setMetric] = useState("cost");
  const [multiplier, setMultiplier] = useState("2");
  const [reload, setReload] = useState(0);
  const [loadingLists, setLoadingLists] = useState(false);
  const [loadingDays, setLoadingDays] = useState(false);
  const [saving, setSaving] = useState(false);
  const busy = loadingLists || loadingDays || saving;
  const [error, setError] = useState("");
  const [loadErrors, setLoadErrors] = useState<LoadErrors>({});
  const [notice, setNotice] = useState("");
  const [unconfigured, setUnconfigured] = useState(false);
  const [rules, setRules] = useState<Rule[] | null>(null);
  const [events, setEvents] = useState<EventRow[] | null>(null);
  const [chart, setChart] = useState<{ metric: string; days: Day[] } | null>(null);
  const [clusters, setClusters] = useState<Cluster[] | null>(null);
  const [topicMeta, setTopicMeta] = useState("");
  const [form, setForm] = useState(emptyForm);
  const [editId, setEditId] = useState<number | null>(null);
  // 0이면 입력칸을 접는다. 열 때마다 올려 첫 칸(autoFocus)이 다시 초점을 받게 한다.
  const [formOpen, setFormOpen] = useState(0);
  const createRef = useRef<HTMLButtonElement>(null);
  const query = useMemo(() => new URLSearchParams({ ...kstRange(from, to), metric, multiplier }).toString(), [from, to, metric, multiplier]);

  const fail = useCallback((cause: unknown) => {
    if (notConfigured(cause)) { setUnconfigured(true); return; }
    setError(failText(cause));
  }, []);
  const showTopics = useCallback((data: Topics) => {
    setClusters(data.clusters);
    setTopicMeta(`${METHODS[data.method] ?? data.method} · ${data.count}건${data.cached ? " · 저장된 결과" : ""}`);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    queueMicrotask(() => { if (!signal.aborted) { setLoadingLists(true); setError(""); setUnconfigured(false); } });
    void Promise.allSettled([
      load<{ results: Rule[] }>("/api/admin/llmops/ops/rules/", signal),
      load<{ results: EventRow[] }>("/api/admin/llmops/ops/alerts/", signal),
      load<Topics>(`/api/admin/llmops/ops/topics/?${new URLSearchParams(kstRange(from, to))}`, signal),
    ]).then(([ruleData, eventData, topics]) => {
      if (signal.aborted) return;
      const reason = (result: PromiseSettledResult<unknown>) => result.status === "rejected" && !notConfigured(result.reason) ? failText(result.reason) : undefined;
      setRules(ruleData.status === "fulfilled" ? ruleData.value.results : null);
      setEvents(eventData.status === "fulfilled" ? eventData.value.results : null);
      if (topics.status === "fulfilled") showTopics(topics.value);
      else { setClusters(null); setTopicMeta(""); if (notConfigured(topics.reason)) setUnconfigured(true); }
      setLoadErrors(previous => ({ ...previous, rules: reason(ruleData), events: reason(eventData), clusters: reason(topics) }));
      setLoadingLists(false);
    });
    return () => controller.abort();
  }, [from, to, reload, showTopics]);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    queueMicrotask(() => { if (!signal.aborted) setLoadingDays(true); });
    load<{ days: Day[] }>(`/api/admin/llmops/ops/anomalies/?${query}`, signal)
      .then(data => {
        if (signal.aborted) return;
        // 지표 이름을 값과 함께 둬서 다시 부르는 동안 다른 지표의 모양으로 보이지 않게 한다.
        setChart({ metric, days: data.days });
        setLoadErrors(previous => ({ ...previous, days: undefined }));
      })
      .catch(cause => {
        if (signal.aborted) return;
        setChart(null);
        if (notConfigured(cause)) setUnconfigured(true);
        setLoadErrors(previous => ({ ...previous, days: notConfigured(cause) ? undefined : failText(cause) }));
      })
      .finally(() => { if (!signal.aborted) setLoadingDays(false); });
    return () => controller.abort();
  }, [query, metric, reload]);

  const openForm = (rule?: Rule) => {
    setEditId(rule?.id ?? null);
    setForm(rule ? { name: rule.name, metric: rule.metric, period_hours: String(rule.period_hours), threshold: String(alertShown(rule.metric, rule.threshold)), webhook_url: rule.webhook_url, cooldown_minutes: String(rule.cooldown_minutes), enabled: rule.enabled } : emptyForm);
    setFormOpen(count => count + 1);
  };
  const closeForm = () => { setFormOpen(0); setEditId(null); setForm(emptyForm); createRef.current?.focus(); };

  const save = async () => {
    if (busy) return;
    setSaving(true); setError(""); setNotice("");
    try {
      const body = { ...form, period_hours: Number(form.period_hours), threshold: alertStored(form.metric, Number(form.threshold)), cooldown_minutes: Number(form.cooldown_minutes) };
      const path = editId ? `/api/admin/llmops/ops/rules/${editId}/` : "/api/admin/llmops/ops/rules/";
      await send(path, "POST", body);
      closeForm(); setReload(value => value + 1); setNotice("규칙을 저장했어요.");
    } catch (cause) { fail(cause); }
    finally { setSaving(false); }
  };

  const remove = async (rule: Rule) => {
    if (!window.confirm(`"${rule.name}" 규칙을 삭제할까요?`)) return;
    setSaving(true); setError(""); setNotice("");
    try {
      await send(`/api/admin/llmops/ops/rules/${rule.id}/`, "POST", { action: "delete" });
      createRef.current?.focus(); // 누른 행은 다시 불러오면 사라진다.
      setReload(value => value + 1); setNotice("규칙을 삭제했어요.");
    } catch (cause) { fail(cause); }
    finally { setSaving(false); }
  };

  const refreshTopics = async () => {
    setSaving(true); setError(""); setNotice("");
    try {
      const range = kstRange(from, to);
      showTopics(await send<Topics>(`/api/admin/llmops/ops/topics/?${new URLSearchParams(range)}`, "POST", range));
      setLoadErrors(previous => ({ ...previous, clusters: undefined })); setNotice("질문을 다시 묶었어요.");
    } catch (cause) { fail(cause); }
    finally { setSaving(false); }
  };

  return <main>
    <PeriodControls from={from} to={to} busy={busy} onRefresh={() => setReload(value => value + 1)}
      onChange={range => { if ("from" in range) setFrom(range.from); if ("to" in range) setTo(range.to); }} />
    {unconfigured && <p className={styles.error} role="alert">Langfuse가 설정되지 않았어요. 알림 규칙과 발송 이력은 볼 수 있습니다.</p>}
    {error && <p className={styles.error} role="alert">{error}</p>}
    <p role="status" aria-live="polite" className={styles.status}>{busy ? "불러오는 중…" : notice}</p>

    <h2>이상 감지</h2>
    <div className={styles.filters}>
      <label>이상 지표 <select value={metric} onChange={event => setMetric(event.target.value)}>{ANOMALY.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label>
      <label>배수 <input type="number" min={1} step="any" value={multiplier} onChange={event => setMultiplier(event.target.value)} /></label>
    </div>
    {loadErrors.days ? <LoadError reason={loadErrors.days} /> : chart && <Chart days={chart.days} metric={chart.metric} />}

    <h2>질문 묶음</h2>
    <p className={styles.muted}>{topicMeta || "아쉬워요·답변 거절·오류 질문"}</p>
    <div className={styles.actions}><button type="button" aria-disabled={busy} onClick={() => { if (!busy) void refreshTopics(); }}>다시 묶기</button></div>
    {loadErrors.clusters ? <LoadError reason={loadErrors.clusters} /> : clusters && (!clusters.length ? <p className={styles.muted}>묶을 질문이 없어요.</p> : <ul className={styles.list}>
      {clusters.map(cluster => <li key={cluster.label + cluster.trace_ids.join(",")}><Link href={`${cluster.href || `/admin/llmops?tab=traces&trace_ids=${cluster.trace_ids.join(",")}`}&from=${from}&to=${to}`}>
        <strong>{cluster.label} · {cluster.size}건</strong>
        <div className={styles.muted}>{cluster.questions.join(" / ")}</div>
      </Link></li>)}
    </ul>)}

    <h2>알림 규칙</h2>
    <div className={styles.actions}><button ref={createRef} type="button" aria-expanded={formOpen > 0} onClick={() => openForm()}>알림 만들기</button></div>
    {formOpen > 0 && <form key={formOpen} className={styles.filters} onSubmit={event => { event.preventDefault(); void save(); }}>
      <label>이름 <input autoFocus value={form.name} onChange={event => setForm({ ...form, name: event.target.value })} /></label>
      <label>지표 <select value={form.metric} onChange={event => setForm({ ...form, metric: event.target.value, threshold: "" })}>{METRICS.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label>
      <label>기간(시간) <input type="number" min={1} value={form.period_hours} onChange={event => setForm({ ...form, period_hours: event.target.value })} /></label>
      <label>기준값 <span className={styles.unit}>{alertUnit(form.metric) === "$" && "$"}<input type="number" required min={0} max={alertUnit(form.metric) === "%" ? 100 : undefined} step="any" value={form.threshold} onChange={event => setForm({ ...form, threshold: event.target.value })} />{alertUnit(form.metric) !== "$" && alertUnit(form.metric)}</span></label>
      <label>웹훅 주소 <input value={form.webhook_url} onChange={event => setForm({ ...form, webhook_url: event.target.value })} /></label>
      <label>재알림 간격(분) <input type="number" min={0} value={form.cooldown_minutes} onChange={event => setForm({ ...form, cooldown_minutes: event.target.value })} /></label>
      <label>사용 <input type="checkbox" checked={form.enabled} onChange={event => setForm({ ...form, enabled: event.target.checked })} /></label>
      <button type="submit" aria-disabled={busy}>{editId ? "규칙 수정" : "규칙 추가"}</button>
      <button type="button" onClick={closeForm}>취소</button>
    </form>}
    {loadErrors.rules ? <LoadError reason={loadErrors.rules} /> : rules && (!rules.length ? <p className={styles.muted}>등록한 알림이 없어요.</p> : <Table label="알림 규칙"><thead><tr><th>이름</th><th>지표</th><th>기간</th><th>기준값</th><th>재알림 간격</th><th>관리</th></tr></thead><tbody>
      {rules.map(rule => <tr key={rule.id}><td><div className={styles.question}>{rule.name}{rule.enabled ? "" : " (꺼짐)"}</div></td><td>{metricText(rule.metric)}</td><td>{rule.period_hours}시간</td><td>{fmtAlert(rule.metric, rule.threshold)}</td><td>{rule.cooldown_minutes}분</td>
        <td><div className={styles.actions}><button type="button" onClick={() => openForm(rule)}>수정</button>
          <button type="button" onClick={() => void remove(rule)}>삭제</button></div></td></tr>)}
    </tbody></Table>)}

    <h2>발송 이력</h2>
    {loadErrors.events ? <LoadError reason={loadErrors.events} /> : events && (!events.length ? <p className={styles.muted}>아직 보낸 알림이 없어요.</p> : <Table label="발송 이력"><thead><tr><th>시각</th><th>규칙</th><th>값</th><th>결과</th><th>상세</th></tr></thead><tbody>
      {events.map(row => <tr key={row.id}><td>{fmtTime(row.fired_at)}</td><td>{row.rule_name}</td><td>{fmtAlert(row.metric, row.metric_value)}</td><td>{row.ok ? "성공" : "실패"}</td><td>{row.detail === "sent" ? "보냄" : row.detail || (row.status_code ? `HTTP ${row.status_code}` : "—")}</td></tr>)}
    </tbody></Table>)}
  </main>;
}
