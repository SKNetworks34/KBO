"use client";

import Link from "next/link";
import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { Playground } from "../playground";
import styles from "../page.module.css";

function PlaygroundPage() {
  const search = useSearchParams();
  return <main>
    <Link href="/admin/llmops/prompts" className={styles.back}>← 프롬프트 목록</Link>
    <Playground trace={search.get("trace") || undefined} obs={search.get("obs") || undefined} name={search.get("name") || undefined} initialVersion={Number(search.get("version")) || undefined} />
  </main>;
}

export default function Page() {
  return <Suspense fallback={<p role="status">불러오는 중…</p>}><PlaygroundPage /></Suspense>;
}
