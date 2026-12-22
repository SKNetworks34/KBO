"use client";

import Link from "next/link";
import { Suspense, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import { ApiError } from "@/lib/api/client";
import { failText, fmtCost, fmtMs, fmtNum, fmtTime, load } from "../api";
import { Table } from "../ui";
import { Playground } from "./playground";
import styles from "./page.module.css";

type Version = { version: number; labels: string[]; updated_at: string; calls: number; avg_latency_ms: number | null; cost: number; thumbs_down: number };
type Prompt = { name: string; labels: string[]; updated_at: string; versions: Version[] };

function PromptList() {
  const search = useSearchParams();
  const trace = search.get("trace") || "";
  const obs = search.get("obs") || "";
  const [rows, setRows] = useState<Prompt[] | null>(null);
  const [error, setError] = useState("");
  const [kind, setKind] = useState<"idle" | "unconfigured" | "error" | "ok">("idle");

  useEffect(() => {
    const controller = new AbortController();
    void load<{ results: Prompt[] }>("/api/admin/llmops/prompts/catalog/", controller.signal)
      .then(data => { setRows(data.results); setKind("ok"); })
      .catch(cause => {
        if (controller.signal.aborted) return;
        if (cause instanceof ApiError && cause.status === 503) { setKind("unconfigured"); return; }
        setKind("error"); setError(failText(cause));
      });
    return () => controller.abort();
  }, []);

  return <main>
    <div className={styles.row}><Link href="/admin/llmops/prompts/playground" className={styles.btn}>플레이그라운드</Link></div>
    {kind === "unconfigured" && <p className={styles.error} role="alert">Langfuse가 설정되지 않았어요.</p>}
    {kind === "error" && <p className={styles.error} role="alert">{error}</p>}
    {rows && <Table label="프롬프트 버전 목록"><thead><tr><th>프롬프트</th><th>버전</th><th>라벨</th><th>수정</th><th>호출</th><th>평균 응답 시간</th><th>비용</th><th>아쉬워요</th></tr></thead><tbody>
      {rows.flatMap(prompt => prompt.versions.map(version => <tr key={`${prompt.name}-${version.version}`}>
        <td><Link href={`/admin/llmops/prompts/detail?name=${encodeURIComponent(prompt.name)}`}>{prompt.name}</Link></td>
        <td>{version.version}</td><td>{version.labels.join(", ") || "—"}</td><td>{fmtTime(version.updated_at || prompt.updated_at)}</td>
        <td>{fmtNum(version.calls)}</td><td>{fmtMs(version.avg_latency_ms)}</td><td>{fmtCost(version.cost)}</td><td>{fmtNum(version.thumbs_down)}</td>
      </tr>))}
    </tbody></Table>}
    {(trace && obs) && <Playground trace={trace} obs={obs} />}
  </main>;
}

export default function PromptsPage() {
  return <Suspense fallback={<p role="status">불러오는 중…</p>}><PromptList /></Suspense>;
}
