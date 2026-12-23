"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { failText, kstRange, load, send } from "./api";
import styles from "./page.module.css";

type Cluster = { label: string; size: number; trace_ids: string[]; questions: string[]; href: string };
type Topics = { clusters: Cluster[]; method: string; count: number; cached?: boolean };
const METHODS: Record<string, string> = { keyword: "단어 기준", embed: "의미 기준" };

// 아쉬워요·답변 거절·오류 질문의 묶음. 펼칠 때만 부른다.
export function ProblemClusters({ from, to, reload, hidden }: { from: string; to: string; reload: number; hidden: boolean }) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<Topics | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const toggle = useRef<HTMLElement>(null);
  const range = kstRange(from, to);
  const path = `/api/admin/llmops/ops/topics/?${new URLSearchParams(range)}`;
  const latest = useRef(path);
  useEffect(() => { latest.current = path; }, [path]);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    const { signal } = controller;
    queueMicrotask(() => { if (!signal.aborted) { setBusy(true); setError(""); setNotice(""); } });
    load<Topics>(path, signal)
      .then(next => { if (!signal.aborted) setData(next); })
      .catch(cause => { if (!signal.aborted) { setData(null); setError(failText(cause)); } })
      .finally(() => { if (!signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [open, path, reload]);

  // 묶는 사이 기간이 바뀌면 이전 기간의 응답(묶음·안내·오류)은 버린다.
  const regroup = async () => {
    if (busy) return;
    setBusy(true); setError(""); setNotice("");
    try {
      const grouped = await send<Topics>(path, "POST", range);
      if (latest.current !== path) return;
      setData(grouped); setNotice("질문을 새로 묶었어요.");
    } catch (cause) { if (latest.current === path) setError(failText(cause)); }
    finally { if (latest.current === path) setBusy(false); }
  };

  return <details className={styles.asTable} hidden={hidden} open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary ref={toggle}>문제 질문 묶음 <small className={styles.muted}>아쉬워요·답변 거절·오류</small></summary>
    {error && <p className={styles.error} role="alert">{error}</p>}
    <p role="status" aria-live="polite" className={styles.status}>{busy ? "불러오는 중…" : notice}</p>
    {data && <>
      <p className={styles.muted}>{METHODS[data.method] ?? data.method} · {data.count}건{data.cached ? " · 저장된 결과" : ""}</p>
      <div className={styles.actions}><button type="button" aria-disabled={busy} onClick={() => void regroup()}>새로 묶기</button></div>
      {!data.clusters.length ? <p className={styles.muted}>묶을 질문이 없어요.</p> : <ul className={styles.list}>
        {data.clusters.map(cluster => <li key={cluster.label + cluster.trace_ids.join(",")}>
          {/* 고른 대화가 아래 목록에 보이게 접고, 초점은 여는 자리에 둔다. */}
          <Link href={`${cluster.href}&from=${from}&to=${to}`} onClick={() => { setOpen(false); toggle.current?.focus(); }}>
            <strong>{cluster.questions[0]}{cluster.size > 1 && ` 외 ${cluster.size - 1}건`}</strong>
            {cluster.questions.length > 1 && <div className={styles.muted}>{cluster.questions.slice(1).join(" / ")}</div>}
          </Link>
        </li>)}
      </ul>}
    </>}
  </details>;
}
