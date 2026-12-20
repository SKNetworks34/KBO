"use client";

import Link from "next/link";
import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { useMemberAuth } from "@/lib/member-auth";
import { Playground } from "../playground";
import styles from "../page.module.css";

function PlaygroundPage() {
  const { status, user } = useMemberAuth();
  const allowed = status === "authenticated" && user?.is_superuser === true;
  const search = useSearchParams();
  if (status === "loading") return <main className={`container ${styles.page}`}><p role="status">관리자 권한을 확인하고 있어요.</p></main>;
  if (!allowed) return <main className={`container ${styles.page}`}><h1>접근 권한이 없습니다</h1><Link href="/admin">관리자 대시보드</Link></main>;
  return <main className={`container ${styles.page}`}>
    <Link href="/admin/llmops/prompts" className={styles.back}>← 프롬프트 목록</Link>
    <Playground trace={search.get("trace") || undefined} obs={search.get("obs") || undefined} name={search.get("name") || undefined} initialVersion={Number(search.get("version")) || undefined} />
  </main>;
}

export default function Page() {
  return <Suspense fallback={<main className={`container ${styles.page}`}><p role="status">불러오는 중…</p></main>}><PlaygroundPage /></Suspense>;
}
