"use client";

import Link from "next/link";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { fmtCost, fmtMs, fmtNum, fmtTime, majorSteps, messagesOf, show, userTag, type Message } from "./api";
import { PromptName } from "./ui";
import { DatasetForm } from "./dataset-form";
import { ChatAnswer } from "@/components/chat-answer";
import { VERDICT, capabilityLabel, levelLabel, nodeLabel, toolLabel, typeLabel } from "@/lib/tool-labels";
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
  cache_tokens: number; models?: string[]; jev_allowed?: boolean | null; capabilities?: string[]; user_id?: string | null; pii_status?: string | null;
  langfuse_url: string; tree: Node[]; answer?: string;
  scores: { id: string; name: string; value: unknown; comment?: string }[]; truncated?: boolean;
};

type View = "tree" | "timeline" | "transcript" | "log";
type Mark = { slow: string; pricey: string };
const costBreakdown = (row: { cost_input?: number; cost_cache?: number; cost_output?: number; cost_reasoning?: number }) =>
  `입력 ${fmtCost(row.cost_input ?? 0)} · 캐시 ${fmtCost(row.cost_cache ?? 0)} · 출력 ${fmtCost(row.cost_output ?? 0)} · 추론 ${fmtCost(row.cost_reasoning ?? 0)}`;

function flatten(nodes: Node[], acc: Node[] = []): Node[] {
  for (const node of nodes) { acc.push(node); flatten(node.children || [], acc); }
  return acc;
}

// 닫힌 동안에는 내용을 만들지 않는다(추적 하나의 입출력이 100만 자를 넘는다).
function Lazy({ summary, className, children }: { summary: ReactNode; className?: string; children: () => ReactNode }) {
  const [open, setOpen] = useState(false);
  return <details className={className} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>{summary}</summary>
    {open && children()}
  </details>;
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

// 종류별 아이콘. 색은 구분용이고 뜻은 이름 글자(필요하면 화면낭독용 종류 이름)로도 전한다.
const ICONS: Record<string, string> = {
  CHAIN: "M3 3h4v4H3zM9 9h4v4H9zM7 5h4v4",
  AGENT: "M3 6h10v7H3zM8 3v3M6 9.5h.01M10 9.5h.01",
  GENERATION: "M8 2.5 9.4 6.6 13.5 8 9.4 9.4 8 13.5 6.6 9.4 2.5 8 6.6 6.6z",
  TOOL: "M13.5 4.5a3 3 0 0 1-4 3.8L5 12.8a1.4 1.4 0 0 1-2-2l4.5-4.5a3 3 0 0 1 3.8-4L9.5 4.1l.5 1.9 1.9.5z",
  RETRIEVER: "M11 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0zM10 10l3.5 3.5",
  EVENT: "M8 2.5 13.5 8 8 13.5 2.5 8z",
  INTERNAL: "M4 8h.01M8 8h.01M12 8h.01",
};

function kindOf(node: Node): [string, string] {
  if (node.name?.includes("Middleware")) return ["INTERNAL", "내부 단계"];
  const type = node.name?.startsWith("ask_") ? "AGENT" : (node.type || "").toUpperCase();
  return [type, typeLabel(type)];
}

// 오류 단계는 색만으로 구분하지 않고 "오류" 글자를 붙인다. 접힌 단계는 안의 오류도 알린다.
const failed = (node: Node): boolean => node.level === "ERROR" || node.children.some(failed);
const ErrorMark = () => <span className={styles.chip}>오류</span>;

function KindIcon({ kind }: { kind: string }) {
  return <span className={styles.kind} data-kind={kind} aria-hidden="true"><svg viewBox="0 0 16 16"><path d={ICONS[kind] ?? ICONS.CHAIN} /></svg></span>;
}

type TreeProps = { nodes: Node[]; picked?: string; closed: ReadonlySet<string>; marks: (node: Node) => Mark; onPick: (id: string) => void; onFold: (id: string) => void };

function Tree(props: TreeProps) {
  const { nodes, picked, closed, marks, onPick, onFold } = props;
  return <ul>{nodes.map(node => {
    const label = nodeLabel(node.name, node.type), [kind, kindName] = kindOf(node);
    const open = !closed.has(node.id), mark = marks(node);
    return <li key={node.id}>
      <div className={node.id === picked ? `${styles.node} ${styles.on}` : styles.node}>
        <button type="button" className={styles.pick} aria-current={node.id === picked ? "true" : undefined} onClick={() => onPick(node.id)}>
          <KindIcon kind={kind} />
          {kindName !== label && <span className="sr-only">{kindName} </span>}
          <span className={styles.nodeName} title={label}>{label}</span>
          {(node.level === "ERROR" || (!open && failed(node))) && <ErrorMark />}
          {node.model && <span className={styles.model}>{node.model}</span>}
          <span className={styles.nums}>
            {mark.pricey && <span className={styles.warnText}>{fmtCost(node.cost)}</span>}
            <span className={mark.slow ? styles.warnText : undefined}>{fmtMs(node.latency_ms)}</span>
          </span>
        </button>
        {node.children.length
          ? <button type="button" className={styles.fold} aria-expanded={open} aria-label={`${label} 하위 단계`} onClick={() => onFold(node.id)}><svg viewBox="0 0 16 16" aria-hidden="true"><path d="m4 6 4 4 4-4" /></svg></button>
          : <span className={styles.fold} />}
      </div>
      {open && !!node.children.length && <Tree {...props} nodes={node.children} />}
    </li>;
  })}</ul>;
}

// 답변 글은 마크다운으로 읽기 좋게. 관리자 화면에서는 플레이어·외부 이미지를 부르지 않는다.
const Answer = ({ text }: { text: string }) => <div className={styles.answer}><ChatAnswer text={text} media={false} /></div>;

function Messages({ messages, rich }: { messages: Message[]; rich?: boolean }) {
  return <ol className={styles.messages}>{messages.map((message, index) => <li key={index}>
    {message.role === "지시문" || message.role === "도구 정의"
      ? <Lazy summary={<strong>{message.role}</strong>}>{() => <p>{message.text}</p>}</Lazy>
      : <><strong>{message.role}</strong>{(message.text || !message.calls.length) && (rich && message.role === "AI" && message.text ? <Answer text={message.text} /> : <p>{message.text || "내용 없음"}</p>)}</>}
    {message.calls.map((call, order) => <p key={order}>도구 호출: {toolLabel(call.name)} {call.args}</p>)}
  </li>)}</ol>;
}

// 메시지 목록이면 역할별 글, 아니면 JSON 상자. 원문은 늘 볼 수 있다.
function Io({ label, value }: { label: string; value: unknown }) {
  const messages = messagesOf(value);
  return <details className={styles.ioBlock} open>
    <summary>{label}</summary>
    {messages ? <>
      <Messages messages={messages} />
      <Lazy summary="원문">{() => <pre className={styles.io}>{show(value)}</pre>}</Lazy>
    </> : <pre className={styles.io}>{show(value) || "없음"}</pre>}
  </details>;
}

// 전체 흐름은 이번 질문과 답변을 먼저 보이고 앞 대화는 접는다.
// 최상위 출력은 잘린 JSON이라 답변 글을 쓰고 JSON은 원문에 둔다.
function Flow({ node, question, answer }: { node: Node; question: string; answer?: string }) {
  const messages = messagesOf(node.input) ?? [];
  const at = messages.map(message => message.role).lastIndexOf("사용자");
  const previous = messages.slice(0, Math.max(at, 0));
  return <>
    <ol className={styles.messages}>
      <li><strong>이번 질문</strong><p>{messages[at]?.text || question || "질문 없음"}</p></li>
      <li><strong>답변</strong>{answer ? <Answer text={answer} /> : <p>답 없음</p>}</li>
    </ol>
    {previous.length > 0 && <Lazy className={styles.ioBlock} summary={`이전 대화 ${previous.length}개`}>{() => <Messages messages={previous} rich />}</Lazy>}
    <div className={styles.ioBlock}>
      <Lazy summary="입력 원문">{() => <pre className={styles.io}>{show(node.input) || "없음"}</pre>}</Lazy>
      <Lazy summary="출력 원문">{() => <pre className={styles.io}>{show(node.output) || "없음"}</pre>}</Lazy>
    </div>
  </>;
}

function PlaygroundLink({ traceId, obsId }: { traceId: string; obsId: string }) {
  return <div className={styles.actions}><Link href={`/admin/llmops/prompts?trace=${encodeURIComponent(traceId)}&obs=${encodeURIComponent(obsId)}`}>프롬프트 시험으로</Link></div>;
}

function Step({ node, mark, traceId, flow }: { node: Node; mark: Mark; traceId: string; flow?: { question: string; answer?: string } }) {
  const label = nodeLabel(node.name, node.type), [kind, kindName] = kindOf(node);
  return <>
    <h3 className={styles.stepTitle}><KindIcon kind={kind} />{label}</h3>
    <p className={styles.stepSub}>
      {node.model && <span className={styles.model}>{node.model}</span>}
      <span className={mark.slow ? styles.warnText : undefined}>{fmtMs(node.latency_ms)}</span>
      {kindName !== label && <span>{kindName}</span>}
      {node.name && node.name !== label && <code>{node.name}</code>}
    </p>
    {(mark.slow || mark.pricey) && <p className={styles.warnText}>{[mark.slow, mark.pricey].filter(Boolean).join(" · ")}</p>}
    {flow && <Flow node={node} {...flow} />}
    <dl className={styles.stepFacts}>
      {!!(node.input_tokens || node.output_tokens || node.cache_tokens || node.cost) && <>
        <dt>토큰</dt><dd>입력 {fmtNum(node.input_tokens)} · 출력 {fmtNum(node.output_tokens)} · 캐시 {fmtNum(node.cache_tokens)}</dd>
        <dt>비용</dt><dd><span className={mark.pricey ? styles.warnText : undefined}>{fmtCost(node.cost)}</span> ({costBreakdown(node)})</dd>
      </>}
      <dt>시각</dt><dd>{fmtTime(node.start_time)} → {fmtTime(node.end_time)}</dd>
      <dt>상태</dt><dd>{levelLabel(node.level)}{node.status_message && ` · ${node.status_message}`}</dd>
      {node.prompt_name && <><dt>프롬프트</dt><dd><PromptName name={node.prompt_name} suffix={` v${node.prompt_version ?? "?"}`} /></dd></>}
    </dl>
    {node.truncated && <p className={styles.muted}>입출력 잘림</p>}
    <PlaygroundLink traceId={traceId} obsId={node.id} />
    {!flow && <><Io label="입력" value={node.input} /><Io label="출력" value={node.output} /></>}
  </>;
}

function Timeline({ nodes, origin, span, marks }: { nodes: Node[]; origin: number; span: number; marks: (node: Node) => Mark }) {
  return <ol className={styles.timeline}>{nodes.map(node => {
    const start = Date.parse(node.start_time), end = Date.parse(node.end_time || node.start_time);
    const left = span ? Math.max(0, (start - origin) / span * 100) : 0;
    const width = span ? Math.max(1, (end - start) / span * 100) : 1;
    const label = nodeLabel(node.name, node.type), [kind, kindName] = kindOf(node);
    return <li key={node.id}>
      <span className={styles.tlabel} title={label}><KindIcon kind={kind} />{kindName !== label && <span className="sr-only">{kindName} </span>}<span className={styles.nodeName}>{label}</span>{node.level === "ERROR" && <ErrorMark />}</span>
      <div className={styles.time}><span style={{ left: `${left}%`, width: `${width}%` }} /></div>
      <span className={marks(node).slow ? styles.warnText : undefined}>{fmtMs(node.latency_ms)}</span>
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
  const kinds = (detail.capabilities || []).map(capabilityLabel).join(", ");
  return <div>
    <article className={styles.turn}><strong>사용자</strong><p>{detail.question || textOf(root?.input) || "질문 없음"}</p></article>
    <article className={styles.turn}><strong>답변 여부 판정</strong>
      <p>{detail.jev_allowed == null ? "판정 없음" : detail.jev_allowed ? "답변 허용" : "답변 거절"}{kinds && ` · ${kinds}`}</p>
      {jev && <Lazy summary="판정 원문">{() => <pre className={styles.io}>{show(textOf(jev.output) || jev.input) || jev.status_message || "원문 없음"}</pre>}</Lazy>}
    </article>
    {tools.map(tool => <Lazy key={tool.id} className={styles.turn} summary={<><strong>{tool.name?.startsWith("ask_") ? "" : "도구 · "}{toolLabel(tool.name) || "이름 없음"}</strong> <Code name={tool.name} label={toolLabel(tool.name)} /></>}>
      {() => <pre className={styles.io}>{show(textOf(tool.output) || textOf(tool.input)) || "결과 없음"}</pre>}
    </Lazy>)}
    <article className={styles.turn}><strong>최종 답</strong>
      {detail.answer ? <><Answer text={detail.answer} /><Lazy summary="원문">{() => <pre className={styles.io}>{detail.answer}</pre>}</Lazy></> : <p>답 없음</p>}
    </article>
  </div>;
}

export function TracePanel({ detail, range, filteredUser, onQueue, onClose, onPrev, onNext, children }: {
  detail: TraceDetail; range?: string; filteredUser?: string | null; onQueue: (traceId: string) => void; onClose: () => void;
  onPrev?: () => void; onNext?: () => void; children?: ReactNode;
}) {
  const [view, setView] = useState<View>("tree");
  const [all, setAll] = useState(false);
  const [picked, setPicked] = useState("");
  const [closed, setClosed] = useState<ReadonlySet<string>>(() => new Set());
  const [addingFor, setAddingFor] = useState("");
  const adding = addingFor === detail.trace_id;
  const datasetButton = useRef<HTMLButtonElement>(null);
  const section = useRef<HTMLElement>(null);
  const head = useRef<HTMLHeadingElement>(null);
  const pane = useRef<HTMLElement>(null);
  useEffect(() => {
    // 이전/다음 버튼으로 넘길 때는 초점을 버튼에 남겨 이어서 누를 수 있게 한다.
    if (!document.activeElement?.hasAttribute("data-step")) head.current?.focus({ preventScroll: true });
    section.current?.scrollIntoView({ block: "start" });
  }, [detail.trace_id]);

  const nodes = useMemo(() => flatten(detail.tree), [detail]);
  const major = useMemo(() => majorSteps(detail.tree), [detail]);
  const majorNodes = flatten(major);
  const shown = all ? detail.tree : major;
  const shownNodes = all ? nodes : majorNodes;
  const node = shownNodes.find(item => item.id === picked) ?? shown[0];

  // 느림·비쌈은 최상위를 뺀 주요 단계에서 최댓값의 75% 이상.
  const roots = new Set(detail.tree.map(item => item.id));
  const scored = majorNodes.filter(item => !roots.has(item.id));
  const scoredIds = new Set(scored.map(item => item.id));
  const slowest = Math.max(0, ...scored.map(item => item.latency_ms || 0));
  const priciest = Math.max(0, ...scored.map(item => item.cost || 0));
  const word = (value: number, top: number, text: string) => top > 0 && value >= top * 0.75 ? `${value === top ? "가장 " : ""}${text} 단계` : "";
  const marks = (item: Node): Mark => scoredIds.has(item.id)
    ? { slow: word(item.latency_ms || 0, slowest, "느린"), pricey: word(item.cost || 0, priciest, "비싼") }
    : { slow: "", pricey: "" };
  const bottleneck = slowest > 0 ? scored.find(item => item.latency_ms === slowest) : undefined;

  const parents = shownNodes.filter(item => item.children.length).map(item => item.id);
  const folded = parents.length > 0 && parents.every(id => closed.has(id));
  const fold = (id: string) => setClosed(previous => {
    const next = new Set(previous);
    if (!next.delete(id)) next.add(id);
    return next;
  });
  const pick = (id: string) => {
    setPicked(id);
    // 900px 이하에서는 선택한 단계가 트리 아래에 있어 그쪽으로 옮긴다.
    if (window.matchMedia("(max-width: 900px)").matches) requestAnimationFrame(() => {
      pane.current?.focus({ preventScroll: true });
      pane.current?.scrollIntoView({ block: "start" });
    });
  };

  const starts = nodes.map(item => Date.parse(item.start_time)).filter(Number.isFinite);
  const origin = starts.length ? Math.min(...starts) : 0;
  const span = Math.max(1, detail.latency_ms || 1);
  const user = userTag(detail.user_id);
  const graded = detail.scores.filter(score => score.name !== "pii_status"); // 개인정보 라벨은 따로 보인다
  const scope = <div className={styles.seg} role="group" aria-label="단계 범위">
    <button type="button" aria-pressed={!all} onClick={() => setAll(false)}>주요 단계만</button>
    <button type="button" aria-pressed={all} onClick={() => setAll(true)}>전체 ({nodes.length})</button>
  </div>;

  return <section ref={section} className={styles.detail} aria-label="대화 상세">
    <div className={styles.detailHead}>
      <div className={styles.stepNav}>
        <button type="button" onClick={onClose}>← 목록</button>
        <button type="button" data-step aria-label="이전 대화" aria-disabled={!onPrev} onClick={onPrev}>이전</button>
        <button type="button" data-step aria-label="다음 대화" aria-disabled={!onNext} onClick={onNext}>다음</button>
      </div>
      <h2 ref={head} tabIndex={-1}>{detail.question || detail.trace_id}</h2>
      <div className={styles.actions}>
        <button type="button" onClick={() => onQueue(detail.trace_id)}>검수 대기에 추가</button>
        <button type="button" ref={datasetButton} aria-expanded={adding} onClick={() => setAddingFor(adding ? "" : detail.trace_id)}>데이터셋에 추가</button>
        <a href={detail.langfuse_url} target="_blank" rel="noopener noreferrer">Langfuse에서 보기</a>
      </div>
    </div>
    {children}
    {adding && <DatasetForm key={detail.trace_id} traceId={detail.trace_id} onClose={() => { setAddingFor(""); datasetButton.current?.focus(); }} />}
    <p className={styles.meta}>
      <span><span className="sr-only">응답 시간 </span>{fmtMs(detail.latency_ms)}</span>
      <span>비용 {fmtCost(detail.cost)}</span>
      <span>토큰 {fmtNum(detail.tokens)} (캐시 {fmtNum(detail.cache_tokens)})</span>
      <span>{detail.models?.join(", ") || "모델 없음"}</span>
      {/* 전체 값은 화면에 보이지 않고 주소로만 넘긴다. */}
      {user && <span>{user}{detail.user_id !== filteredUser && <> <Link href={`/admin/llmops?tab=traces&user=${encodeURIComponent(detail.user_id!)}${range ? `&${range}` : ""}`}>이 사용자의 대화</Link></>}</span>}
      {!!graded.length && <span>평가: {graded.map(scoreText).join(", ")}</span>}
      {detail.pii_status && <span>개인정보 {detail.pii_status}</span>}
    </p>
    <p className={styles.muted}>비용 내역: {costBreakdown(detail)} · 대화 번호 {detail.trace_id}{detail.truncated && " · 긴 입출력은 일부만 표시"}</p>
    <div className={styles.seg} role="group" aria-label="상세 보기">
      {([["tree", "트리"], ["timeline", "타임라인"], ["transcript", "대화"], ["log", "로그"]] as const).map(([id, label]) =>
        <button key={id} type="button" aria-pressed={view === id} onClick={() => setView(id)}>{label}</button>)}
    </div>
    {view === "tree" && <div className={styles.trace}>
      <div className={styles.treePane}>
        <div className={styles.toolbar}>
          <button type="button" onClick={() => setClosed(new Set(folded ? [] : parents))}>{folded ? "모두 펼치기" : "모두 접기"}</button>
          {scope}
        </div>
        <div className={styles.tree}><Tree nodes={shown} picked={node?.id} closed={closed} marks={marks} onPick={pick} onFold={fold} /></div>
      </div>
      {node && <section ref={pane} tabIndex={-1} className={styles.stepPane} aria-label={`선택한 단계: ${nodeLabel(node.name, node.type)}`}>
        <Step key={node.id} node={node} mark={marks(node)} traceId={detail.trace_id} flow={roots.has(node.id) && node.name === "LangGraph" ? { question: detail.question, answer: detail.answer } : undefined} />
      </section>}
    </div>}
    {view === "timeline" && <>
      <div className={styles.toolbar}>{scope}</div>
      {bottleneck && <p className={styles.muted}>가장 느린 단계 {nodeLabel(bottleneck.name, bottleneck.type)} · {fmtMs(bottleneck.latency_ms)}</p>}
      <Timeline nodes={shownNodes} origin={origin} span={span} marks={marks} />
    </>}
    {view === "transcript" && <Transcript detail={detail} nodes={nodes} />}
    {/* 입출력이 100만 자를 넘기도 해서 단계마다 접고 펼친 단계만 그린다. */}
    {view === "log" && <div>{nodes.map(item => <Lazy key={item.id} className={styles.ioBlock} summary={`${item.type} ${item.name || "이름 없음"}`}>
      {() => <pre className={styles.io}>{`입력\n${show(item.input)}\n출력\n${show(item.output)}`}</pre>}
    </Lazy>)}</div>}
  </section>;
}
