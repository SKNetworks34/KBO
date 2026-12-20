"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError } from "@/lib/api/client";
import { daysAgo, fmtCost, fmtMs, fmtNum, fmtTime, kstRange, load, send, today } from "../api";
import { Table } from "../ui";
import styles from "../page.module.css";

type Rule = {
  id: number; name: string; metric: string; period_hours: number; threshold: number;
  webhook_url: string; cooldown_minutes: number; enabled: boolean;
};
type EventRow = { id: number; rule_name: string; metric: string; fired_at: string; metric_value: number | null; ok: boolean; status_code: number | null; detail: string };
type Day = { date: string; value: number | null; median_7d: number | null; anomaly: boolean; traces: number };
type Cluster = { label: string; size: number; trace_ids: string[]; questions: string[]; href: string };

const METRICS = [
  ["hourly_cost", "시간당 비용"], ["p95_latency", "p95 지연"], ["error_rate", "오류율"],
  ["thumbs_down_rate", "아쉬워요 비율"], ["jev_reject_rate", "JEV 거절률"],
] as const;
const ANOMALY = [["cost", "비용"], ["p95_latency", "p95 지연"], ["error_rate", "오류율"], ["thumbs_down_rate", "아쉬워요 비율"]] as const;
const emptyForm = { name: "", metric: "hourly_cost", period_hours: "1", threshold: "1", webhook_url: "https://", cooldown_minutes: "60", enabled: true };

const pctText = (value: number | null) => value == null ? "—" : `${Math.round(value * 1000) / 10}%`;
const valueText = (metric: string, value: number | null) => metric === "cost" ? fmtCost(value) : metric === "p95_latency" ? fmtMs(value) : pctText(value);

function Chart({ days, metric }: { days: Day[]; metric: string }) {
  const max = Math.max(1, ...days.map(day => day.value || 0));
  if (!days.length) return <p className={styles.muted}>이상 구간 데이터가 없어요.</p>;
  const describe = (day: Day) => `${day.date} · 값 ${valueText(metric, day.value)} · 7일 중앙값 ${valueText(metric, day.median_7d)} · ${day.anomaly ? "이상" : "정상"}`;
  return <>
  <svg viewBox={`0 0 ${Math.max(days.length * 28, 280)} 140`} role="img" aria-label="일별 지표와 이상 구간" width="100%" height="160">
    {days.map((day, index) => {
      const h = day.value == null ? 0 : Math.max(2, (day.value / max) * 100);
      return <g key={day.date}>
        <title>{describe(day)}</title>
        <rect x={index * 28 + 6} y={110 - h} width="16" height={h} style={{ fill: day.anomaly ? "#c2410c" : "var(--blue)" }} />
        {day.anomaly && <text x={index * 28 + 14} y={106 - h} textAnchor="middle" fontSize="9" fontWeight="700" fill="#c2410c">!</text>}
        <text x={index * 28 + 14} y="128" textAnchor="middle" fontSize="8" fill="#65758d">{day.date.slice(5)}</text>
      </g>;
    })}
  </svg>
  <table className={styles.srOnly}><caption className={styles.srOnly}>일별 지표, 7일 중앙값, 이상 여부</caption><thead><tr><th>날짜</th><th>값</th><th>7일 중앙값</th><th>이상</th></tr></thead><tbody>
    {days.map(day => <tr key={day.date}><td>{day.date}</td><td>{valueText(metric, day.value)}</td><td>{valueText(metric, day.median_7d)}</td><td>{day.anomaly ? "이상" : "정상"}</td></tr>)}
  </tbody></table>
  </>;
}

export default function LlmopsOpsPage() {
  const [from, setFrom] = useState(daysAgo(7));
  const [to, setTo] = useState(today());
  const [metric, setMetric] = useState("cost");
  const [multiplier, setMultiplier] = useState("2");
  const [reload, setReload] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [kind, setKind] = useState<"idle" | "unconfigured" | "error" | "ok">("idle");
  const [rules, setRules] = useState<Rule[]>([]);
  const [events, setEvents] = useState<EventRow[]>([]);
  const [days, setDays] = useState<Day[]>([]);
  const [clusters, setClusters] = useState<Cluster[]>([]);
  const [topicMeta, setTopicMeta] = useState("");
  const [form, setForm] = useState(emptyForm);
  const [editId, setEditId] = useState<number | null>(null);
  const query = useMemo(() => new URLSearchParams({ ...kstRange(from, to), metric, multiplier }).toString(), [from, to, metric, multiplier]);

  const fail = useCallback((cause: unknown) => {
    if (cause instanceof ApiError && cause.status === 503) { setKind("unconfigured"); setError(""); return; }
    setKind("error");
    setError(cause instanceof Error ? cause.message : "조회에 실패했어요.");
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    queueMicrotask(() => { if (!controller.signal.aborted) { setBusy(true); setError(""); setKind("idle"); } });
    const run = async () => {
      try {
        const [ruleData, eventData] = await Promise.all([
          load<{ results: Rule[] }>("/api/admin/llmops/ops/rules/", controller.signal),
          load<{ results: EventRow[] }>("/api/admin/llmops/ops/alerts/", controller.signal),
        ]);
        if (controller.signal.aborted) return;
        setRules(ruleData.results); setEvents(eventData.results);
        try {
          const [anomaly, topics] = await Promise.all([
            load<{ days: Day[] }>(`/api/admin/llmops/ops/anomalies/?${query}`, controller.signal),
            load<{ clusters: Cluster[]; method: string; count: number; cached: boolean }>(`/api/admin/llmops/ops/topics/?${new URLSearchParams(kstRange(from, to))}`, controller.signal),
          ]);
          if (controller.signal.aborted) return;
          setDays(anomaly.days); setClusters(topics.clusters);
          setTopicMeta(`${topics.method} · ${topics.count}건${topics.cached ? " · 캐시" : ""}`);
          setKind("ok");
        } catch (cause) {
          if (!controller.signal.aborted) fail(cause);
        }
      } catch (cause) {
        if (!controller.signal.aborted) fail(cause);
      } finally {
        if (!controller.signal.aborted) setBusy(false);
      }
    };
    void run();
    return () => controller.abort();
  }, [from, to, query, reload, fail]);

  const save = async () => {
    setBusy(true); setError(""); setNotice("");
    try {
      const body = { ...form, period_hours: Number(form.period_hours), threshold: Number(form.threshold), cooldown_minutes: Number(form.cooldown_minutes) };
      const path = editId ? `/api/admin/llmops/ops/rules/${editId}/` : "/api/admin/llmops/ops/rules/";
      await send(path, "POST", body);
      setForm(emptyForm); setEditId(null); setReload(value => value + 1); setNotice("규칙을 저장했어요.");
    } catch (cause) { fail(cause); }
    finally { setBusy(false); }
  };

  const remove = async (rule: Rule) => {
    if (!window.confirm(`"${rule.name}" 규칙을 삭제할까요?`)) return;
    setBusy(true); setError(""); setNotice("");
    try {
      await send(`/api/admin/llmops/ops/rules/${rule.id}/`, "POST", { action: "delete" });
      setReload(value => value + 1); setNotice("규칙을 삭제했어요.");
    } catch (cause) { fail(cause); }
    finally { setBusy(false); }
  };

  const refreshTopics = async () => {
    setBusy(true); setError(""); setNotice("");
    try {
      const range = kstRange(from, to);
      const topics = await send<{ clusters: Cluster[]; method: string; count: number }>(`/api/admin/llmops/ops/topics/?${new URLSearchParams(range)}`, "POST", range);
      setClusters(topics.clusters); setTopicMeta(`${topics.method} · ${topics.count}건`); setKind("ok"); setNotice("군집을 다시 계산했어요.");
    } catch (cause) { fail(cause); }
    finally { setBusy(false); }
  };

  return <main>
    <div className={styles.filters}>
      <label>시작 <input type="date" value={from} onChange={event => setFrom(event.target.value)} /></label>
      <label>종료 <input type="date" value={to} onChange={event => setTo(event.target.value)} /></label>
      <label>이상 지표 <select value={metric} onChange={event => setMetric(event.target.value)}>{ANOMALY.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label>
      <label>배수 <input type="number" min={1} step="any" value={multiplier} onChange={event => setMultiplier(event.target.value)} /></label>
      <button type="button" disabled={busy} onClick={() => setReload(value => value + 1)}>새로고침</button>
    </div>
    {kind === "unconfigured" && <p className={styles.error} role="alert">Langfuse가 설정되지 않았어요. 알림 규칙과 발송 이력은 볼 수 있습니다.</p>}
    {kind === "error" && <p className={styles.error} role="alert">{error}</p>}
    <p role="status" aria-live="polite" className={styles.status}>{busy ? "불러오는 중…" : notice}</p>

    <h2>알림 규칙</h2>
    <div className={styles.filters}>
      <label>이름 <input value={form.name} onChange={event => setForm({ ...form, name: event.target.value })} /></label>
      <label>지표 <select value={form.metric} onChange={event => setForm({ ...form, metric: event.target.value })}>{METRICS.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label>
      <label>기간(시간) <input type="number" min={1} value={form.period_hours} onChange={event => setForm({ ...form, period_hours: event.target.value })} /></label>
      <label>임계값 <input type="number" min={0} step="any" value={form.threshold} onChange={event => setForm({ ...form, threshold: event.target.value })} /></label>
      <label>webhook <input value={form.webhook_url} onChange={event => setForm({ ...form, webhook_url: event.target.value })} /></label>
      <label>재발송(분) <input type="number" min={0} value={form.cooldown_minutes} onChange={event => setForm({ ...form, cooldown_minutes: event.target.value })} /></label>
      <label>사용 <input type="checkbox" checked={form.enabled} onChange={event => setForm({ ...form, enabled: event.target.checked })} /></label>
      <button type="button" disabled={busy} onClick={() => void save()}>{editId ? "규칙 수정" : "규칙 추가"}</button>
    </div>
    <Table label="알림 규칙"><thead><tr><th>이름</th><th>지표</th><th>기간</th><th>임계값</th><th>간격</th><th></th></tr></thead><tbody>
      {!rules.length && <tr><td colSpan={6}>등록된 알림 규칙이 없어요. 위 양식으로 추가하세요.</td></tr>}
      {rules.map(rule => <tr key={rule.id}><td>{rule.name}{rule.enabled ? "" : " (꺼짐)"}</td><td>{rule.metric}</td><td>{rule.period_hours}h</td><td>{rule.threshold}</td><td>{rule.cooldown_minutes}분</td>
        <td><button type="button" onClick={() => { setEditId(rule.id); setForm({ name: rule.name, metric: rule.metric, period_hours: String(rule.period_hours), threshold: String(rule.threshold), webhook_url: rule.webhook_url, cooldown_minutes: String(rule.cooldown_minutes), enabled: rule.enabled }); }}>수정</button>
          <button type="button" onClick={() => void remove(rule)}>삭제</button></td></tr>)}
    </tbody></Table>

    <h2>발송 이력</h2>
    <Table label="발송 이력"><thead><tr><th>시각</th><th>규칙</th><th>값</th><th>결과</th><th>상세</th></tr></thead><tbody>
      {!events.length && <tr><td colSpan={5}>발송 이력이 없어요.</td></tr>}
      {events.map(row => <tr key={row.id}><td>{fmtTime(row.fired_at)}</td><td>{row.rule_name}</td><td>{fmtNum(row.metric_value)}</td><td>{row.ok ? "성공" : "실패"}</td><td>{row.detail || row.status_code || "—"}</td></tr>)}
    </tbody></Table>

    <h2>이상 구간</h2>
    {kind !== "unconfigured" && <Chart days={days} metric={metric} />}
    {days.some(day => day.anomaly) && <p className={styles.muted}>주황 막대는 직전 7일 중앙값 대비 배수를 넘긴 날입니다.</p>}

    <h2>토픽 군집</h2>
    <p className={styles.muted}>{topicMeta || "👎·JEV 거절·오류 질문을 묶습니다."}</p>
    <button type="button" disabled={busy} onClick={() => void refreshTopics()}>군집 다시 계산</button>
    <ul className={styles.list}>
      {clusters.map(cluster => <li key={cluster.label + cluster.trace_ids.join(",")}><Link href={cluster.href || `/admin/llmops?trace_ids=${cluster.trace_ids.join(",")}`}>
        <strong>{cluster.label} · {cluster.size}건</strong>
        <div className={styles.muted}>{cluster.questions.join(" / ")}</div>
      </Link></li>)}
    </ul>
  </main>;
}
