"use client";

import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";
import { fmtCost, fmtMs, fmtNum, fmtTime, show } from "./api";
import { VERDICT, levelLabel, nodeLabel, toolLabel, typeLabel } from "@/lib/tool-labels";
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
  cache_tokens: number; langfuse_url: string; tree: Node[]; answer?: string;
  scores: { id: string; name: string; value: unknown; comment?: string }[]; truncated?: boolean;
};

type View = "tree" | "timeline" | "transcript" | "log";
const costTitle = (row: { cost_input?: number; cost_cache?: number; cost_output?: number; cost_reasoning?: number }) =>
  `입력 ${fmtCost(row.cost_input ?? 0)} · 캐시 ${fmtCost(row.cost_cache ?? 0)} · 출력 ${fmtCost(row.cost_output ?? 0)} · 추론 ${fmtCost(row.cost_reasoning ?? 0)}`;

function flatten(nodes: Node[], acc: Node[] = []): Node[] {
  for (const node of nodes) { acc.push(node); flatten(node.children || [], acc); }
  return acc;
}

function Cost({ row }: { row: { cost: number; cost_input?: number; cost_cache?: number; cost_output?: number; cost_reasoning?: number } }) {
  return <span className={styles.cost} title={costTitle(row)}>비용 {fmtCost(row.cost)}</span>;
}

// 원래 코드 이름은 상세에서만 작은 보조 글자로 남긴다.
function Code({ name, label }: { name: string; label: string }) {
  return name === label ? null : <small className={styles.code}>{name}</small>;
}

function scoreText(score: { name: string; value: unknown }) {
  if (score.name === "user_feedback") return Number(score.value) >= 1 ? "좋아요" : "아쉬워요";
  if (score.name === "review_verdict") return `검수 판정 ${VERDICT[String(score.value) as keyof typeof VERDICT] ?? String(score.value)}`;
  return `${score.name}=${String(score.value)}`;
}

function Actions({ traceId, obsId, onQueue }: { traceId: string; obsId?: string; onQueue: (traceId: string) => void }) {
  return <span className={styles.actions}>
    <button type="button" onClick={() => onQueue(traceId)}>검수 대기에 추가</button>
    <Link href={`/admin/llmops/prompts?trace=${encodeURIComponent(traceId)}${obsId ? `&obs=${encodeURIComponent(obsId)}` : ""}`}>플레이그라운드로</Link>
  </span>;
}

function Tree({ nodes, hot, traceId, onQueue }: { nodes: Node[]; hot: Set<string>; traceId: string; onQueue: (traceId: string) => void }) {
  return <ul className={styles.tree}>{nodes.map(node => <li key={node.id}>
    <details className={hot.has(node.id) ? styles.hot : undefined}>
      <summary>
        {typeLabel(node.type) !== nodeLabel(node.name, node.type) && `${typeLabel(node.type)} · `}{nodeLabel(node.name, node.type)} <Code name={node.name} label={nodeLabel(node.name, node.type)} />
        <span className={styles.badges}>
          <span>{fmtMs(node.latency_ms)}</span>
          <span>토큰 {fmtNum(node.input_tokens)}/{fmtNum(node.output_tokens)}</span>
          <span>캐시 {fmtNum(node.cache_tokens)}</span>
          <Cost row={node} />
        </span>
      </summary>
      <Actions traceId={traceId} obsId={node.id} onQueue={onQueue} />
      <p className={styles.muted}>{fmtTime(node.start_time)} → {fmtTime(node.end_time)} · {node.model || "모델 없음"} · {levelLabel(node.level)}{node.status_message ? ` · ${node.status_message}` : ""}{node.prompt_name ? ` · 프롬프트 ${node.prompt_name} v${node.prompt_version ?? "?"}` : ""}{node.truncated ? " · 입출력 잘림" : ""}</p>
      <strong>입력</strong><pre className={styles.io}>{show(node.input) || "없음"}</pre>
      <strong>출력</strong><pre className={styles.io}>{show(node.output) || "없음"}</pre>
    </details>
    {!!node.children?.length && <Tree nodes={node.children} hot={hot} traceId={traceId} onQueue={onQueue} />}
  </li>)}</ul>;
}

function Timeline({ nodes, origin, span, hot }: { nodes: Node[]; origin: number; span: number; hot: Set<string> }) {
  return <ol className={styles.timeline}>{nodes.map(node => {
    const start = Date.parse(node.start_time), end = Date.parse(node.end_time || node.start_time);
    const left = span ? Math.max(0, (start - origin) / span * 100) : 0;
    const width = span ? Math.max(1, (end - start) / span * 100) : 1;
    return <li key={node.id} className={hot.has(node.id) ? styles.hot : undefined}>
      <span className={styles.tlabel} title={node.name}>{nodeLabel(node.name, node.type)} <Code name={node.name} label={nodeLabel(node.name, node.type)} /></span>
      <div className={styles.time}><span style={{ left: `${left}%`, width: `${width}%` }} /></div>
      <span>{fmtMs(node.latency_ms)}</span>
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
  const root = detail.tree[0];
  return <div className={styles.cards}>
    <article className={styles.card}><strong>사용자</strong><p>{detail.question || textOf(root?.input) || "질문 없음"}</p></article>
    <article className={styles.card}><strong>답변 여부 판정</strong><p>{jev ? textOf(jev.output) || show(jev.input) || jev.status_message || "판정" : "판정 없음"}</p></article>
    {tools.map(tool => {
      const specialist = tool.name.startsWith("ask_");
      const body = <><strong>{specialist ? "서브에이전트" : "도구"} · {toolLabel(tool.name)} <Code name={tool.name} label={toolLabel(tool.name)} /></strong><p>{textOf(tool.output) || textOf(tool.input) || "결과 없음"}</p></>;
      return specialist ? <details key={tool.id} className={styles.card}><summary>{toolLabel(tool.name)}</summary>{body}</details>
        : <article key={tool.id} className={styles.card}>{body}</article>;
    })}
    <article className={styles.card}><strong>최종 답</strong><p>{detail.answer || "답 없음"}</p></article>
  </div>;
}

export function TracePanel({ detail, onQueue, onClose }: {
  detail: TraceDetail; onQueue: (traceId: string) => void; onClose: () => void;
}) {
  const [view, setView] = useState<View>("tree");
  const head = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    head.current?.focus();
    if (window.matchMedia("(max-width: 900px)").matches) head.current?.scrollIntoView({ block: "start" });
  }, []);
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
  return <section className={styles.detail} aria-label="대화 상세">
    <div className={styles.detailHead}>
      <button type="button" onClick={onClose}>닫기</button>
      <h2 ref={head} tabIndex={-1}>{detail.question || detail.trace_id}</h2>
    </div>
    <p className={styles.muted}>대화 번호 {detail.trace_id} · {fmtMs(detail.latency_ms)} · 토큰 {fmtNum(detail.tokens)} · <Cost row={detail} /></p>
    <p><a href={detail.langfuse_url} target="_blank" rel="noopener noreferrer">Langfuse에서 보기</a></p>
    <Actions traceId={detail.trace_id} onQueue={onQueue} />
    {!!detail.scores.length && <p>평가: {detail.scores.map(scoreText).join(", ")}</p>}
    <div className={styles.tabs} role="group" aria-label="상세 보기">
      {([["tree", "트리"], ["timeline", "타임라인"], ["transcript", "대화"], ["log", "로그"]] as const).map(([id, label]) =>
        <button key={id} type="button" aria-pressed={view === id} onClick={() => setView(id)}>{label}</button>)}
    </div>
    {view === "tree" && <Tree nodes={detail.tree} hot={hot} traceId={detail.trace_id} onQueue={onQueue} />}
    {view === "timeline" && <>
      {bottleneck && <p className={styles.muted}>병목 {nodeLabel(bottleneck.name, bottleneck.type)} <Code name={bottleneck.name} label={nodeLabel(bottleneck.name, bottleneck.type)} /> · {fmtMs(bottleneck.latency_ms)}</p>}
      <Timeline nodes={nodes} origin={origin} span={span} hot={new Set(bottleneck ? [bottleneck.id] : [])} />
    </>}
    {view === "transcript" && <Transcript detail={detail} nodes={nodes} />}
    {view === "log" && <pre className={styles.io}>{logText}</pre>}
  </section>;
}
