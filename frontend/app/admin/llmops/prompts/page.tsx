"use client";

import Link from "next/link";
import { Suspense, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import { ApiError } from "@/lib/api/client";
import { useMemberAuth } from "@/lib/member-auth";
import { failText, load } from "./api";
import { Playground } from "./playground";
import styles from "./page.module.css";

type Version = { version: number; labels: string[]; updated_at: string; calls: number; avg_latency_ms: number | null; cost: number; thumbs_down: number };
type Prompt = { name: string; labels: string[]; updated_at: string; versions: Version[] };

function PromptList() {
  const { status, user } = useMemberAuth();
  const allowed = status === "authenticated" && user?.is_superuser === true;
  const search = useSearchParams();
  const trace = search.get("trace") || "";
  const obs = search.get("obs") || "";
  const [rows, setRows] = useState<Prompt[] | null>(null);
  const [error, setError] = useState("");
  const [kind, setKind] = useState<"idle" | "unconfigured" | "error" | "ok">("idle");

  useEffect(() => {
    if (!allowed) return;
    const controller = new AbortController();
    void load<{ results: Prompt[] }>("/api/admin/llmops/prompts/catalog/", controller.signal)
      .then(data => { setRows(data.results); setKind("ok"); })
      .catch(cause => {
        if (controller.signal.aborted) return;
        if (cause instanceof ApiError && cause.status === 503) { setKind("unconfigured"); return; }
        setKind("error"); setError(failText(cause));
      });
    return () => controller.abort();
  }, [allowed]);

  if (status === "loading") return <main className={`container ${styles.page}`}><p role="status">관리자 권한을 확인하고 있어요.</p></main>;
  if (!allowed) return <main className={`container ${styles.page}`}><h1>접근 권한이 없습니다</h1><p>최고 관리자만 프롬프트를 볼 수 있어요.</p><Link href="/admin">관리자 대시보드</Link></main>;

  return <main className={`container ${styles.page}`}>
    <Link href="/admin/llmops" className={styles.back}>← LLMOps</Link>
    <header className={styles.header}><h1>프롬프트</h1><p>kbo/* 버전·라벨·호출 지표를 보고 승격·롤백·플레이그라운드를 실행합니다.</p></header>
    <div className={styles.row}><Link href="/admin/llmops/prompts/playground">플레이그라운드</Link></div>
    {kind === "unconfigured" && <p className={styles.error} role="alert">Langfuse가 설정되지 않았어요.</p>}
    {kind === "error" && <p className={styles.error} role="alert">{error}</p>}
    {rows && <div className={styles.table}><table><thead><tr><th>프롬프트</th><th>버전</th><th>라벨</th><th>수정</th><th>호출</th><th>평균 지연</th><th>비용</th><th>아쉬워요</th></tr></thead><tbody>
      {rows.flatMap(prompt => prompt.versions.map(version => <tr key={`${prompt.name}-${version.version}`}>
        <td><Link href={`/admin/llmops/prompts/detail?name=${encodeURIComponent(prompt.name)}`}>{prompt.name}</Link></td>
        <td>{version.version}</td><td>{version.labels.join(", ") || "—"}</td><td>{version.updated_at || prompt.updated_at || "—"}</td>
        <td>{version.calls}</td><td>{version.avg_latency_ms ?? "—"}</td><td>{version.cost}</td><td>{version.thumbs_down}</td>
      </tr>))}
    </tbody></table></div>}
    {(trace && obs) && <Playground trace={trace} obs={obs} />}
  </main>;
}

export default function PromptsPage() {
  return <Suspense fallback={<main className={`container ${styles.page}`}><p role="status">불러오는 중…</p></main>}><PromptList /></Suspense>;
}
