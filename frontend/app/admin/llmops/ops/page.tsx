"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError, apiRequest } from "@/lib/api/client";
import { memberFetch } from "@/lib/member-auth-request";
import { useMemberAuth } from "@/lib/member-auth";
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
const today = () => new Date().toISOString().slice(0, 10);
const daysAgo = (n: number) => new Date(Date.now() - n * 86400000).toISOString().slice(0, 10);
const emptyForm = { name: "", metric: "hourly_cost", period_hours: "1", threshold: "1", webhook_url: "https://", cooldown_minutes: "60", enabled: true };

async function load<T>(path: string, init: RequestInit = {}): Promise<T> {
  const value = await apiRequest<T>(path, { cache: "no-store", ...init }, memberFetch);
  if (value == null) throw new ApiError("응답이 비어 있어요.", 502);
  return value;
}

function Chart({ days }: { days: Day[] }) {
  const max = Math.max(1, ...days.map(day => day.value || 0));
  if (!days.length) return <p className={styles.muted}>이상 구간 데이터가 없어요.</p>;
  return <svg viewBox={`0 0 ${Math.max(days.length * 28, 280)} 140`} role="img" aria-label="일별 지표와 이상 구간" width="100%" height="160">
    {days.map((day, index) => {
      const h = day.value == null ? 0 : Math.max(2, (day.value / max) * 100);
      return <g key={day.date}>
        <rect x={index * 28 + 6} y={110 - h} width="16" height={h} fill={day.anomaly ? "#c2410c" : "#245aca"} />
        <text x={index * 28 + 14} y="128" textAnchor="middle" fontSize="8" fill="#65758d">{day.date.slice(5)}</text>
      </g>;
    })}
  </svg>;
}

export default function LlmopsOpsPage() {
  const { status, user } = useMemberAuth();
  const allowed = status === "authenticated" && user?.is_superuser === true;
  const [from, setFrom] = useState(daysAgo(7));
  const [to, setTo] = useState(today());
  const [metric, setMetric] = useState("cost");
  const [multiplier, setMultiplier] = useState("2");
  const [reload, setReload] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [kind, setKind] = useState<"idle" | "unconfigured" | "error" | "ok">("idle");
  const [rules, setRules] = useState<Rule[]>([]);
  const [events, setEvents] = useState<EventRow[]>([]);
  const [days, setDays] = useState<Day[]>([]);
  const [clusters, setClusters] = useState<Cluster[]>([]);
  const [topicMeta, setTopicMeta] = useState("");
  const [form, setForm] = useState(emptyForm);
  const [editId, setEditId] = useState<number | null>(null);
  const query = useMemo(() => new URLSearchParams({ from, to, metric, multiplier }).toString(), [from, to, metric, multiplier]);

  const fail = useCallback((cause: unknown) => {
    if (cause instanceof ApiError && cause.status === 503) { setKind("unconfigured"); setError(""); return; }
    setKind("error");
    setError(cause instanceof Error ? cause.message : "조회에 실패했어요.");
  }, []);

  useEffect(() => {
    if (!allowed) return;
    const controller = new AbortController();
    queueMicrotask(() => { if (!controller.signal.aborted) { setBusy(true); setError(""); setKind("idle"); } });
    const run = async () => {
      try {
        const [ruleData, eventData] = await Promise.all([
          load<{ results: Rule[] }>("/api/admin/llmops/ops/rules/", { signal: controller.signal }),
          load<{ results: EventRow[] }>("/api/admin/llmops/ops/alerts/", { signal: controller.signal }),
        ]);
        if (controller.signal.aborted) return;
        setRules(ruleData.results); setEvents(eventData.results);
        try {
          const [anomaly, topics] = await Promise.all([
            load<{ days: Day[] }>(`/api/admin/llmops/ops/anomalies/?${query}`, { signal: controller.signal }),
            load<{ clusters: Cluster[]; method: string; count: number; cached: boolean }>(`/api/admin/llmops/ops/topics/?${new URLSearchParams({ from, to })}`, { signal: controller.signal }),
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
  }, [allowed, from, to, query, reload, fail]);

  const save = async () => {
    setBusy(true); setError("");
    try {
      const body = { ...form, period_hours: Number(form.period_hours), threshold: Number(form.threshold), cooldown_minutes: Number(form.cooldown_minutes) };
      const path = editId ? `/api/admin/llmops/ops/rules/${editId}/` : "/api/admin/llmops/ops/rules/";
      await load(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      setForm(emptyForm); setEditId(null); setReload(value => value + 1);
    } catch (cause) { fail(cause); }
    finally { setBusy(false); }
  };

  const remove = async (id: number) => {
    setBusy(true); setError("");
    try {
      await load(`/api/admin/llmops/ops/rules/${id}/`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action: "delete" }) });
      setReload(value => value + 1);
    } catch (cause) { fail(cause); }
    finally { setBusy(false); }
  };

  const refreshTopics = async () => {
    setBusy(true); setError("");
    try {
      const topics = await load<{ clusters: Cluster[]; method: string; count: number }>(`/api/admin/llmops/ops/topics/?${new URLSearchParams({ from, to })}`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ from, to }),
      });
      setClusters(topics.clusters); setTopicMeta(`${topics.method} · ${topics.count}건`); setKind("ok");
    } catch (cause) { fail(cause); }
    finally { setBusy(false); }
  };

  if (status === "loading") return <main className={`container ${styles.page}`}><p role="status">관리자 권한을 확인하고 있어요.</p></main>;
  if (!allowed) return <main className={`container ${styles.page}`}><h1>접근 권한이 없습니다</h1><p>최고 관리자만 LLMOps 운영 화면을 볼 수 있어요.</p><Link href="/admin">관리자 대시보드</Link></main>;

  return <main className={`container ${styles.page}`}>
    <Link href="/admin/llmops" className={styles.back}>← LLMOps</Link>
    <header className={styles.header}><h1>운영</h1><p>알림 규칙, 발송 이력, 이상 구간, 문제 질문 군집을 관리합니다.</p></header>
    <div className={styles.filters}>
      <label>시작 <input type="date" value={from} onChange={event => setFrom(event.target.value)} /></label>
      <label>종료 <input type="date" value={to} onChange={event => setTo(event.target.value)} /></label>
      <label>이상 지표 <select value={metric} onChange={event => setMetric(event.target.value)}>{ANOMALY.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label>
      <label>배수 <input value={multiplier} onChange={event => setMultiplier(event.target.value)} /></label>
      <button type="button" disabled={busy} onClick={() => setReload(value => value + 1)}>새로고침</button>
    </div>
    {kind === "unconfigured" && <p className={styles.error} role="alert">Langfuse가 설정되지 않았어요. 알림 규칙과 발송 이력은 볼 수 있습니다.</p>}
    {kind === "error" && <p className={styles.error} role="alert">{error}</p>}
    {busy && <p role="status">불러오는 중…</p>}

    <h2>알림 규칙</h2>
    <div className={styles.filters}>
      <label>이름 <input value={form.name} onChange={event => setForm({ ...form, name: event.target.value })} /></label>
      <label>지표 <select value={form.metric} onChange={event => setForm({ ...form, metric: event.target.value })}>{METRICS.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label>
      <label>기간(시간) <input value={form.period_hours} onChange={event => setForm({ ...form, period_hours: event.target.value })} /></label>
      <label>임계값 <input value={form.threshold} onChange={event => setForm({ ...form, threshold: event.target.value })} /></label>
      <label>webhook <input value={form.webhook_url} onChange={event => setForm({ ...form, webhook_url: event.target.value })} /></label>
      <label>재발송(분) <input value={form.cooldown_minutes} onChange={event => setForm({ ...form, cooldown_minutes: event.target.value })} /></label>
      <label>사용 <input type="checkbox" checked={form.enabled} onChange={event => setForm({ ...form, enabled: event.target.checked })} /></label>
      <button type="button" disabled={busy} onClick={() => void save()}>{editId ? "규칙 수정" : "규칙 추가"}</button>
    </div>
    <div className={styles.table}><table><thead><tr><th>이름</th><th>지표</th><th>기간</th><th>임계값</th><th>간격</th><th></th></tr></thead><tbody>
      {rules.map(rule => <tr key={rule.id}><td>{rule.name}{rule.enabled ? "" : " (꺼짐)"}</td><td>{rule.metric}</td><td>{rule.period_hours}h</td><td>{rule.threshold}</td><td>{rule.cooldown_minutes}분</td>
        <td><button type="button" onClick={() => { setEditId(rule.id); setForm({ name: rule.name, metric: rule.metric, period_hours: String(rule.period_hours), threshold: String(rule.threshold), webhook_url: rule.webhook_url, cooldown_minutes: String(rule.cooldown_minutes), enabled: rule.enabled }); }}>수정</button>
          <button type="button" onClick={() => void remove(rule.id)}>삭제</button></td></tr>)}
    </tbody></table></div>

    <h2>발송 이력</h2>
    <div className={styles.table}><table><thead><tr><th>시각</th><th>규칙</th><th>값</th><th>결과</th><th>상세</th></tr></thead><tbody>
      {events.map(row => <tr key={row.id}><td>{row.fired_at}</td><td>{row.rule_name}</td><td>{row.metric_value ?? "—"}</td><td>{row.ok ? "성공" : "실패"}</td><td>{row.detail || row.status_code || "—"}</td></tr>)}
    </tbody></table></div>

    <h2>이상 구간</h2>
    {kind !== "unconfigured" && <Chart days={days} />}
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
