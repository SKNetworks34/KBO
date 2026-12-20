"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import styles from "./page.module.css";

export type Node = {
  id: string; type: string; name: string; start_time: string; end_time: string; latency_ms: number | null;
  model: string | null; input_tokens: number; output_tokens: number; total_tokens?: number; cache_tokens: number;
  cost: number; cost_input?: number; cost_cache?: number; cost_output?: number; cost_reasoning?: number;
  level: string; status_message: string | null; input: unknown; output: unknown;
  prompt_name: string | null; prompt_version: number | string | null; truncated?: boolean; children: Node[];
};
export type TraceDetail = {
  trace_id: string; question: string; latency_ms: number | null; tokens: number; cost: number;
  cost_input?: number; cost_cache?: number; cost_output?: number; cost_reasoning?: number;
  cache_tokens: number; langfuse_url: string; tree: Node[];
  scores: { id: string; name: string; value: unknown; comment?: string }[]; truncated?: boolean;
};

type View = "tree" | "timeline" | "transcript" | "log";
const show = (value: unknown) => value == null ? "" : typeof value === "string" ? value : JSON.stringify(value, null, 2);
const costTitle = (row: { cost_input?: number; cost_cache?: number; cost_output?: number; cost_reasoning?: number }) =>
  `입력 ${row.cost_input ?? 0} · 캐시 ${row.cost_cache ?? 0} · 출력 ${row.cost_output ?? 0} · 추론 ${row.cost_reasoning ?? 0}`;

function flatten(nodes: Node[], acc: Node[] = []): Node[] {
  for (const node of nodes) { acc.push(node); flatten(node.children || [], acc); }
  return acc;
}

function Cost({ row }: { row: { cost: number; cost_input?: number; cost_cache?: number; cost_output?: number; cost_reasoning?: number } }) {
  return <span className={styles.cost} title={costTitle(row)}>비용 {row.cost}</span>;
}

function Actions({ traceId, obsId, queue, onQueue }: { traceId: string; obsId?: string; queue: boolean; onQueue: (traceId: string, obsId?: string) => void }) {
  return <span className={styles.actions}>
    {queue && <button type="button" onClick={() => onQueue(traceId, obsId)}>검수 큐에 추가</button>}
    <Link href={`/admin/llmops/prompts?trace=${encodeURIComponent(traceId)}${obsId ? `&obs=${encodeURIComponent(obsId)}` : ""}`}>플레이그라운드로</Link>
  </span>;
}

function Tree({ nodes, hot, traceId, queue, onQueue }: { nodes: Node[]; hot: Set<string>; traceId: string; queue: boolean; onQueue: (traceId: string, obsId?: string) => void }) {
  return <ul className={styles.tree}>{nodes.map(node => <li key={node.id}>
    <details className={hot.has(node.id) ? styles.hot : undefined}>
      <summary>
        {node.type} · {node.name}
        <span className={styles.badges}>
          <span>{node.latency_ms ?? "—"}ms</span>
          <span>토큰 {node.input_tokens}/{node.output_tokens}</span>
          <span>캐시 {node.cache_tokens}</span>
          <Cost row={node} />
        </span>
      </summary>
      <Actions traceId={traceId} obsId={node.id} queue={queue} onQueue={onQueue} />
      <p className={styles.muted}>{node.start_time} → {node.end_time} · {node.model || "모델 없음"} · {node.level}{node.status_message ? ` · ${node.status_message}` : ""}{node.prompt_name ? ` · 프롬프트 ${node.prompt_name} v${node.prompt_version ?? "?"}` : ""}{node.truncated ? " · 입출력 잘림" : ""}</p>
      <strong>입력</strong><pre className={styles.io}>{show(node.input) || "없음"}</pre>
      <strong>출력</strong><pre className={styles.io}>{show(node.output) || "없음"}</pre>
    </details>
    {!!node.children?.length && <Tree nodes={node.children} hot={hot} traceId={traceId} queue={queue} onQueue={onQueue} />}
  </li>)}</ul>;
}

function Timeline({ nodes, origin, span, hot }: { nodes: Node[]; origin: number; span: number; hot: Set<string> }) {
  return <ol className={styles.timeline}>{nodes.map(node => {
    const start = Date.parse(node.start_time), end = Date.parse(node.end_time || node.start_time);
    const left = span ? Math.max(0, (start - origin) / span * 100) : 0;
    const width = span ? Math.max(1, (end - start) / span * 100) : 1;
    return <li key={node.id} className={hot.has(node.id) ? styles.hot : undefined}>
      <span>{node.name}</span>
      <div className={styles.time}><span style={{ left: `${left}%`, width: `${width}%` }} /></div>
      <span>{node.latency_ms ?? "—"}ms</span>
    </li>;
  })}</ol>;
}

function textOf(value: unknown): string {
  if (value == null) return "";
  const parsed = typeof value === "string" ? (() => { try { return JSON.parse(value); } catch { return value; } })() : value;
  if (typeof parsed === "string") return parsed;
  if (parsed && typeof parsed === "object") {
    const row = parsed as Record<string, unknown>;
    if (typeof row.content === "string") return row.content;
    const messages = row.messages;
    if (Array.isArray(messages) && messages.length) {
      const last = messages[messages.length - 1];
      if (last && typeof last === "object" && typeof (last as { content?: unknown }).content === "string") return String((last as { content: string }).content);
    }
  }
  return show(parsed);
}

function Transcript({ detail, nodes }: { detail: TraceDetail; nodes: Node[] }) {
  const jev = nodes.find(node => node.name === "jev_decision");
  const tools = nodes.filter(node => (node.type || "").toUpperCase() === "TOOL");
  const lastGen = [...nodes].reverse().find(node => (node.type || "").toUpperCase() === "GENERATION");
  const root = detail.tree[0];
  return <div className={styles.cards}>
    <article className={styles.card}><strong>사용자</strong><p>{detail.question || textOf(root?.input) || "질문 없음"}</p></article>
    <article className={styles.card}><strong>JEV</strong><p>{jev ? textOf(jev.output) || show(jev.input) || jev.status_message || "판정" : "판정 없음"}</p></article>
    {tools.map(tool => {
      const specialist = tool.name.startsWith("ask_");
      const body = <><strong>{specialist ? "서브에이전트" : "도구"} · {tool.name}</strong><p>{textOf(tool.output) || textOf(tool.input) || "결과 없음"}</p></>;
      return specialist ? <details key={tool.id} className={styles.card}><summary>{tool.name}</summary>{body}</details>
        : <article key={tool.id} className={styles.card}>{body}</article>;
    })}
    <article className={styles.card}><strong>최종 답</strong><p>{textOf(root?.output) || textOf(lastGen?.output) || "답 없음"}</p></article>
  </div>;
}

export function TracePanel({ detail, queue, onQueue, onClose }: {
  detail: TraceDetail; queue: boolean; onQueue: (traceId: string, obsId?: string) => void; onClose: () => void;
}) {
  const [view, setView] = useState<View>("tree");
  const nodes = useMemo(() => flatten(detail.tree), [detail]);
  const roots = new Set(detail.tree.map(node => node.id));
  const scored = nodes.filter(node => !roots.has(node.id));
  const latencies = scored.map(node => node.latency_ms || 0);
  const costs = scored.map(node => node.cost || 0);
  const slow = Math.max(0, ...latencies) * 0.75;
  const pricey = Math.max(0, ...costs) * 0.75;
  const hot = new Set(scored.filter(node => (node.latency_ms || 0) >= slow && slow > 0 || (node.cost || 0) >= pricey && pricey > 0).map(node => node.id));
  const starts = nodes.map(node => Date.parse(node.start_time)).filter(Number.isFinite);
  const origin = starts.length ? Math.min(...starts) : 0;
  const span = Math.max(1, detail.latency_ms || 1);
  const bottleneck = nodes.reduce((best, node) => (node.latency_ms || 0) > (best?.latency_ms || 0) ? node : best, nodes[0]);
  const logText = nodes.map(node => `# ${node.type} ${node.name}\n입력\n${show(node.input)}\n출력\n${show(node.output)}`).join("\n\n");
  return <section className={styles.detail} aria-label="추적 상세">
    <div className={styles.detailHead}>
      <button type="button" onClick={onClose}>닫기</button>
      <h2>{detail.question || detail.trace_id}</h2>
    </div>
    <p className={styles.muted}>{detail.trace_id} · {detail.latency_ms ?? "—"}ms · 토큰 {detail.tokens} · <Cost row={detail} /></p>
    <p><a href={detail.langfuse_url} target="_blank" rel="noopener noreferrer">Langfuse에서 이 추적 열기</a></p>
    <Actions traceId={detail.trace_id} queue={queue} onQueue={onQueue} />
    {!!detail.scores.length && <p>점수: {detail.scores.map(score => `${score.name}=${String(score.value)}`).join(", ")}</p>}
    <div className={styles.tabs} role="tablist" aria-label="상세 보기">
      {([["tree", "Tree"], ["timeline", "Timeline"], ["transcript", "대화"], ["log", "Log"]] as const).map(([id, label]) =>
        <button key={id} type="button" role="tab" aria-selected={view === id} onClick={() => setView(id)}>{label}</button>)}
    </div>
    {view === "tree" && <Tree nodes={detail.tree} hot={hot} traceId={detail.trace_id} queue={queue} onQueue={onQueue} />}
    {view === "timeline" && <>
      {bottleneck && <p className={styles.muted}>병목 {bottleneck.name} · {bottleneck.latency_ms ?? "—"}ms</p>}
      <Timeline nodes={nodes} origin={origin} span={span} hot={new Set(bottleneck ? [bottleneck.id] : [])} />
    </>}
    {view === "transcript" && <Transcript detail={detail} nodes={nodes} />}
    {view === "log" && <pre className={styles.io}>{logText}</pre>}
  </section>;
}
