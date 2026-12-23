"use client";

import { useEffect, useState } from "react";
import { ApiError } from "@/lib/api/client";
import { failText, load, send } from "../api";
import { PromptName } from "../ui";
import styles from "./page.module.css";

type Config = { enabled: boolean; daily_cap_usd: number; spent_usd: number; models: string[]; configured: boolean };
type Replay = { messages: { role: string; content: unknown }[]; model: string | null; prompt_name: string | null; prompt_version: number | string | null };
type Run = { version: number | string | null; output: string; input_tokens: number; output_tokens: number; latency_ms: number; cost: number; compiled?: string };
type Detail = { versions: { version: number }[] };

export function Playground({ name, versions, initialVersion, savedVersion, trace, obs }: {
  name?: string; versions?: number[]; initialVersion?: number; savedVersion?: number; trace?: string; obs?: string;
}) {
  const [config, setConfig] = useState<Config | null>(null);
  const [replay, setReplay] = useState<Replay | null>(null);
  const [loaded, setLoaded] = useState<number[] | null>(null);
  const [version, setVersion] = useState(initialVersion || versions?.[0] || 0);
  // 새 버전을 저장하면 그 버전을 고른다. key 로 다시 만들면 쓰던 입력이 사라진다.
  const [seen, setSeen] = useState(savedVersion);
  if (savedVersion && savedVersion !== seen) { setSeen(savedVersion); setVersion(savedVersion); }
  const [compare, setCompare] = useState("");
  const [model, setModel] = useState("");
  const [input, setInput] = useState("");
  const [vars, setVars] = useState<Record<string, string>>({});
  const [varText, setVarText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [results, setResults] = useState<Run[] | null>(null);
  const list = versions?.length ? versions : (loaded || []);
  const replayOnly = Boolean(trace && obs);
  const canRun = Boolean(name && version) || replayOnly;
  const shownName = name || replay?.prompt_name;
  const off = config?.enabled === false;

  useEffect(() => {
    const controller = new AbortController();
    void load<Config>("/api/admin/llmops/prompts/playground/", controller.signal).then(data => {
      setConfig(data); setModel(current => current || data.models[0] || "");
    }).catch(cause => { if (!controller.signal.aborted) setError(failText(cause)); });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!name || versions?.length) return;
    const controller = new AbortController();
    void load<Detail>(`/api/admin/llmops/prompts/item/?name=${encodeURIComponent(name)}`, controller.signal)
      .then(data => {
        const next = data.versions.map(row => row.version);
        setLoaded(next);
        setVersion(current => current || next[0] || 0);
      })
      .catch(cause => { if (!controller.signal.aborted) setError(failText(cause)); });
    return () => controller.abort();
  }, [name, versions]);

  useEffect(() => {
    if (!trace || !obs) return;
    const controller = new AbortController();
    void load<Replay>(`/api/admin/llmops/prompts/replay/?trace=${encodeURIComponent(trace)}&obs=${encodeURIComponent(obs)}`, controller.signal)
      .then(data => {
        setReplay(data);
        if (data.model) setModel(data.model);
        if (typeof data.prompt_version === "number") setVersion(data.prompt_version);
      })
      .catch(cause => { if (!controller.signal.aborted) setError(failText(cause)); });
    return () => controller.abort();
  }, [trace, obs]);

  const run = async () => {
    setBusy(true); setError(""); setResults(null);
    try {
      const parsed: Record<string, string> = { ...vars };
      for (const line of varText.split("\n")) {
        const idx = line.indexOf("=");
        if (idx > 0) parsed[line.slice(0, idx).trim()] = line.slice(idx + 1);
      }
      const body: Record<string, unknown> = { model, variables: parsed, input };
      if (name) { body.name = name; body.version = version; if (compare) body.compare_version = Number(compare); }
      if (trace && obs) { body.trace = trace; body.obs = obs; }
      const data = await send<{ results: Run[] }>("/api/admin/llmops/prompts/playground/run/", "POST", body);
      setResults(data.results);
    } catch (cause) {
      setError(cause instanceof ApiError && cause.status === 403 ? cause.message : failText(cause));
    } finally { setBusy(false); }
  };

  return <section>
    <h2>프롬프트 시험</h2>
    {!versions && shownName && <p><PromptName name={shownName} /></p>}
    {off && <p className={styles.muted}>프롬프트 시험이 꺼져 있어요.</p>}
    {config?.enabled && <p className={styles.muted}>모델 {config.models.join(", ") || "없음"} · 오늘 사용 {config.spent_usd} / 상한 {config.daily_cap_usd || "없음"} USD</p>}
    {replay && <pre className={styles.pre}>{JSON.stringify(replay.messages, null, 2)}</pre>}
    {config?.enabled && <>
    <div className={styles.filters}>
      {!!list.length && <label>버전 <select value={version} onChange={event => setVersion(Number(event.target.value))}>{list.map(item => <option key={item} value={item}>{item}</option>)}</select></label>}
      {list.length > 1 && <label>비교 버전 <select value={compare} onChange={event => setCompare(event.target.value)}><option value="">없음</option>{list.map(item => <option key={item} value={item}>{item}</option>)}</select></label>}
      <label>모델 <select value={model} onChange={event => setModel(event.target.value)}>{(config?.models || []).map(item => <option key={item}>{item}</option>)}</select></label>
      {!replay && <label>입력 <input value={input} onChange={event => setInput(event.target.value)} /></label>}
      <button type="button" disabled={busy || !canRun} onClick={() => void run()}>1회 실행</button>
    </div>
    {!canRun && <p className={styles.warn}>프롬프트 이름이나 대화 단계가 없어 실행할 수 없어요. 목록에서 버전을 고르거나 사용자 대화에서 여세요.</p>}
    {!replay && <label className={styles.stack}>변수 (한 줄에 name=value)<textarea value={varText} onChange={event => { setVarText(event.target.value); setVars({}); }} /></label>}
    </>}
    {error && <p className={styles.error} role="alert">{error}</p>}
    {results && <div className={results.length > 1 ? styles.compare : undefined}>{results.map(row => <article key={String(row.version)}>
      <p className={styles.muted}>v{String(row.version ?? "replay")} · {row.latency_ms}ms · 토큰 {row.input_tokens}/{row.output_tokens} · 비용 {row.cost}</p>
      <pre className={styles.pre}>{row.output}</pre>
    </article>)}</div>}
  </section>;
}
