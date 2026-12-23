"use client";

import { Suspense, useEffect, useMemo, useRef, useState } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { ApiError } from "@/lib/api/client";
import { alertShown, alertStored, alertUnit, dayLabel, failText, fmtAlert, fmtCost, fmtMs, fmtTime, kstRange, load, readRange, send } from "../api";
import { BarChart, PeriodControls, Table } from "../ui";
import styles from "../page.module.css";

type Rule = {
  id: number; name: string; metric: string; period_hours: number; threshold: number;
  webhook_url: string; cooldown_minutes: number; enabled: boolean;
};
type EventRow = { id: number; rule_name: string; metric: string; fired_at: string; metric_value: number | null; ok: boolean; status_code: number | null; detail: string };
type Day = { date: string; value: number | null; median_7d: number | null; anomaly: boolean; traces: number };
type LoadErrors = Partial<Record<"rules" | "events" | "days", string>>;

const METRICS = [
  ["hourly_cost", "시간당 비용"], ["p95_latency", "느린 응답"], ["error_rate", "오류율"],
  ["thumbs_down_rate", "아쉬워요 비율"], ["jev_reject_rate", "답변 거절률"],
] as const;
const ANOMALY = [["cost", "비용"], ["p95_latency", "느린 응답"], ["error_rate", "오류율"], ["thumbs_down_rate", "아쉬워요 비율"]] as const;
const metricText = (id: string) => METRICS.find(([key]) => key === id)?.[1] ?? id;
const emptyForm = { name: "", metric: "hourly_cost", period_hours: "1", threshold: "", webhook_url: "https://", cooldown_minutes: "60", enabled: true };

const pctText = (value: number | null) => value == null ? "—" : `${Math.round(value * 1000) / 10}%`;
const valueText = (metric: string, value: number | null) => metric === "cost" ? fmtCost(value) : metric === "p95_latency" ? fmtMs(value) : pctText(value);
const notConfigured = (cause: unknown) => cause instanceof ApiError && cause.status === 503;
// 비율 규칙의 기준값이 1(100%) 이상이면 값이 넘을 수 없다.
const neverFires = (rule: Rule) => alertUnit(rule.metric) === "%" && rule.threshold >= 1;

function Chart({ days, metric, multiplier, truncated }: { days: Day[]; metric: string; multiplier: string; truncated?: boolean }) {
  const cut = truncated && <p className={styles.muted}>페이지 상한에 도달해 일부만 반영했어요.</p>;
  if (!days.length) return <>{cut}<p className={styles.muted}>추이 데이터가 없어요.</p></>;
  const lacks = (day: Day) => day.value != null && day.median_7d == null;
  const points = days.map(day => ({
    label: dayLabel(day.date), value: day.value, anomaly: day.anomaly, muted: lacks(day),
    note: lacks(day) ? "비교할 기록이 부족해요" : `7일 중앙값 ${valueText(metric, day.median_7d)}${day.anomaly ? " · 이상" : ""}`,
  }));
  return <>
    {cut}
    <BarChart points={points} format={value => valueText(metric, value)} label="평소 대비 추이" />
    {days.some(day => day.value && lacks(day)) && <p className={styles.muted}>회색 막대: 비교할 기록이 부족해요</p>}
    {days.some(day => day.anomaly) && <p className={styles.muted}>주황 막대: 직전 7일 중앙값의 {multiplier}배를 넘긴 날</p>}
  </>;
}

function LoadError({ reason }: { reason: string }) {
  return <p className={styles.error} role="alert">불러오지 못했어요. {reason}</p>;
}

function OpsPage() {
  const search = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const { from, to } = readRange(search.get("from"), search.get("to"));
  const setRange = (range: Record<string, string>) => {
    const next = new URLSearchParams(search.toString());
    for (const [key, value] of Object.entries(range)) next.set(key, value);
    router.replace(`${pathname}?${next.toString()}`, { scroll: false });
  };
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
  const [chart, setChart] = useState<{ metric: string; multiplier: string; days: Day[]; truncated?: boolean } | null>(null);
  const [form, setForm] = useState(emptyForm);
  const [editing, setEditing] = useState<Rule | null>(null);
  // 저장해 둔 기준값을 그대로 두면 범위를 검사하지 않고 그 값을 보낸다(예전 규칙의 이름 바꾸기·끄기).
  const kept = editing !== null && editing.metric === form.metric && form.threshold === String(alertShown(editing.metric, editing.threshold));
  // 0이면 입력칸을 접는다. 열 때마다 올려 첫 칸(autoFocus)이 다시 초점을 받게 한다.
  const [formOpen, setFormOpen] = useState(0);
  const createRef = useRef<HTMLButtonElement>(null);
  const query = useMemo(() => new URLSearchParams({ ...kstRange(from, to), metric, multiplier }).toString(), [from, to, metric, multiplier]);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    queueMicrotask(() => { if (!signal.aborted) { setLoadingLists(true); setError(""); } });
    void Promise.allSettled([
      load<{ results: Rule[] }>("/api/admin/llmops/ops/rules/", signal),
      load<{ results: EventRow[] }>("/api/admin/llmops/ops/alerts/", signal),
    ]).then(([ruleData, eventData]) => {
      if (signal.aborted) return;
      const reason = (result: PromiseSettledResult<unknown>) => result.status === "rejected" ? failText(result.reason) : undefined;
      setRules(ruleData.status === "fulfilled" ? ruleData.value.results : null);
      setEvents(eventData.status === "fulfilled" ? eventData.value.results : null);
      setLoadErrors(previous => ({ ...previous, rules: reason(ruleData), events: reason(eventData) }));
      setLoadingLists(false);
    });
    return () => controller.abort();
  }, [reload]);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    queueMicrotask(() => { if (!signal.aborted) setLoadingDays(true); });
    load<{ days: Day[]; truncated?: boolean }>(`/api/admin/llmops/ops/anomalies/?${query}`, signal)
      .then(data => {
        if (signal.aborted) return;
        // 지표 이름을 값과 함께 둬서 다시 부르는 동안 다른 지표의 모양으로 보이지 않게 한다.
        setChart({ metric, multiplier, days: data.days, truncated: data.truncated });
        setUnconfigured(false);
        setLoadErrors(previous => ({ ...previous, days: undefined }));
      })
      .catch(cause => {
        if (signal.aborted) return;
        setChart(null);
        setUnconfigured(notConfigured(cause));
        setLoadErrors(previous => ({ ...previous, days: notConfigured(cause) ? undefined : failText(cause) }));
      })
      .finally(() => { if (!signal.aborted) setLoadingDays(false); });
    return () => controller.abort();
  }, [query, metric, multiplier, reload]);

  // 저장이 끝나면 폼을 닫으므로, 저장 중에 다른 폼을 열거나 바꾸면 그 입력을 잃는다.
  const openForm = (rule?: Rule) => {
    if (saving) return;
    setEditing(rule ?? null);
    setForm(rule ? { name: rule.name, metric: rule.metric, period_hours: String(rule.period_hours), threshold: String(alertShown(rule.metric, rule.threshold)), webhook_url: rule.webhook_url, cooldown_minutes: String(rule.cooldown_minutes), enabled: rule.enabled } : emptyForm);
    setFormOpen(count => count + 1);
  };
  const closeForm = () => { setFormOpen(0); setEditing(null); setForm(emptyForm); createRef.current?.focus(); };

  const save = async () => {
    if (busy) return;
    if (!kept && alertUnit(form.metric) === "%" && Number(form.threshold) >= 100) { setError("기준값은 100% 미만으로 입력해 주세요."); return; }
    setSaving(true); setError(""); setNotice("");
    try {
      const threshold = kept ? editing.threshold : alertStored(form.metric, Number(form.threshold));
      const body = { ...form, period_hours: Number(form.period_hours), threshold, cooldown_minutes: Number(form.cooldown_minutes) };
      const path = editing ? `/api/admin/llmops/ops/rules/${editing.id}/` : "/api/admin/llmops/ops/rules/";
      await send(path, "POST", body);
      closeForm(); setReload(value => value + 1); setNotice("규칙을 저장했어요.");
    } catch (cause) { setError(failText(cause)); }
    finally { setSaving(false); }
  };

  const remove = async (rule: Rule) => {
    if (saving || !window.confirm(`"${rule.name}" 규칙을 삭제할까요?`)) return;
    setSaving(true); setError(""); setNotice("");
    try {
      await send(`/api/admin/llmops/ops/rules/${rule.id}/`, "POST", { action: "delete" });
      createRef.current?.focus(); // 누른 행은 다시 불러오면 사라진다.
      setReload(value => value + 1); setNotice("규칙을 삭제했어요.");
    } catch (cause) { setError(failText(cause)); }
    finally { setSaving(false); }
  };

  return <main>
    {error && <p className={styles.error} role="alert">{error}</p>}
    <p role="status" aria-live="polite" className={styles.status}>{busy ? "불러오는 중…" : notice}</p>

    <h2>알림 규칙</h2>
    <div className={styles.actions}><button ref={createRef} type="button" aria-expanded={formOpen > 0} aria-disabled={saving} onClick={() => openForm()}>알림 만들기</button></div>
    {formOpen > 0 && <form key={formOpen} className={styles.filters} onSubmit={event => { event.preventDefault(); void save(); }}>
      <label>이름 <input autoFocus value={form.name} onChange={event => setForm({ ...form, name: event.target.value })} /></label>
      <label>지표 <select value={form.metric} onChange={event => setForm({ ...form, metric: event.target.value, threshold: "" })}>{METRICS.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label>
      <label>기간(시간) <input type="number" min={1} value={form.period_hours} onChange={event => setForm({ ...form, period_hours: event.target.value })} /></label>
      <label>기준값 <span className={styles.unit}>{alertUnit(form.metric) === "$" && "$"}<input type="number" required min={0} max={!kept && alertUnit(form.metric) === "%" ? 100 : undefined} step="any" value={form.threshold} onChange={event => setForm({ ...form, threshold: event.target.value })} />{alertUnit(form.metric) !== "$" && alertUnit(form.metric)}</span></label>
      <label>웹훅 주소 <input value={form.webhook_url} onChange={event => setForm({ ...form, webhook_url: event.target.value })} /></label>
      <label>재알림 간격(분) <input type="number" min={1} value={form.cooldown_minutes} onChange={event => setForm({ ...form, cooldown_minutes: event.target.value })} /></label>
      <label>사용 <input type="checkbox" checked={form.enabled} onChange={event => setForm({ ...form, enabled: event.target.checked })} /></label>
      <button type="submit" aria-disabled={busy}>{editing ? "규칙 수정" : "규칙 추가"}</button>
      <button type="button" aria-disabled={saving} onClick={() => { if (!saving) closeForm(); }}>취소</button>
    </form>}
    {loadErrors.rules ? <LoadError reason={loadErrors.rules} /> : rules && (!rules.length ? <p className={styles.muted}>등록한 알림이 없어요.</p> : <Table label="알림 규칙"><thead><tr><th>이름</th><th>지표</th><th>기간</th><th>기준값</th><th>재알림 간격</th><th>관리</th></tr></thead><tbody>
      {rules.map(rule => <tr key={rule.id}><td><div className={styles.question}>{rule.name}{rule.enabled ? "" : " (꺼짐)"}</div></td><td>{metricText(rule.metric)}</td><td>{rule.period_hours}시간</td><td>{fmtAlert(rule.metric, rule.threshold)}{neverFires(rule) && <> <span className={styles.chip}>울리지 않음</span></>}</td><td>{rule.cooldown_minutes}분</td>
        <td><div className={styles.actions}><button type="button" aria-disabled={saving} onClick={() => openForm(rule)}>수정</button>
          <button type="button" aria-disabled={saving} onClick={() => void remove(rule)}>삭제</button></div></td></tr>)}
    </tbody></Table>)}

    <h2>발송 이력</h2>
    {loadErrors.events ? <LoadError reason={loadErrors.events} /> : events && (!events.length ? <p className={styles.muted}>아직 보낸 알림이 없어요.</p> : <Table label="발송 이력"><thead><tr><th>시각</th><th>규칙</th><th>값</th><th>결과</th><th>상세</th></tr></thead><tbody>
      {events.map(row => <tr key={row.id}><td>{fmtTime(row.fired_at)}</td><td>{row.rule_name}</td><td>{fmtAlert(row.metric, row.metric_value)}</td><td>{row.ok ? "성공" : "실패"}</td><td>{row.detail === "sent" ? "보냄" : row.detail || (row.status_code ? `HTTP ${row.status_code}` : "—")}</td></tr>)}
    </tbody></Table>)}

    {/* 그래프만 기간을 쓰므로 기간 선택은 그래프 제목 옆에 둔다. */}
    <div className={`${styles.sectionHead} ${styles.trendHead}`}>
      <h2>평소 대비 추이</h2>
      <PeriodControls inline from={from} to={to} busy={busy} onRefresh={() => setReload(value => value + 1)} onChange={setRange} />
    </div>
    <div className={styles.filters}>
      <label>지표 <select value={metric} onChange={event => setMetric(event.target.value)}>{ANOMALY.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label>
      <label>평소 대비(배) <input type="number" min={1} step="any" value={multiplier} onChange={event => setMultiplier(event.target.value)} /></label>
    </div>
    {unconfigured && <p className={styles.error} role="alert">Langfuse가 설정되지 않아 추이를 볼 수 없어요.</p>}
    {loadErrors.days ? <LoadError reason={loadErrors.days} /> : chart && <Chart days={chart.days} metric={chart.metric} multiplier={chart.multiplier} truncated={chart.truncated} />}
  </main>;
}

export default function LlmopsOpsPage() {
  return <Suspense fallback={<p role="status">불러오는 중…</p>}><OpsPage /></Suspense>;
}
