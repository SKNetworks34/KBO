"use client";

import Link from "next/link";
import { Suspense, type ReactNode } from "react";
import { usePathname, useSearchParams } from "next/navigation";
import styles from "./page.module.css";

const TABS = [
  { href: "/admin/llmops", id: "overview", label: "개요" },
  { href: "/admin/llmops?tab=traces", id: "traces", label: "추적" },
  { href: "/admin/llmops?tab=logs", id: "logs", label: "로그" },
  { href: "/admin/llmops/evals", id: "evals", label: "평가" },
  { href: "/admin/llmops/ops", id: "ops", label: "운영" },
  { href: "/admin/llmops/prompts", id: "prompts", label: "프롬프트" },
] as const;

function LlmopsNav() {
  const path = usePathname();
  const tab = useSearchParams().get("tab") || "overview";
  const current = path.startsWith("/admin/llmops/evals") ? "evals"
    : path.startsWith("/admin/llmops/ops") ? "ops"
    : path.startsWith("/admin/llmops/prompts") ? "prompts"
    : tab === "traces" || tab === "logs" ? tab : "overview";
  return <nav className={styles.tabs} aria-label="LLMOps 탭">
    {TABS.map(item => <Link key={item.id} href={item.href} aria-current={current === item.id ? "page" : undefined}>{item.label}</Link>)}
  </nav>;
}

export default function LlmopsLayout({ children }: { children: ReactNode }) {
  return <div className={`container ${styles.page}`}>
    <Link href="/admin" className={styles.back}>← 관리자 대시보드</Link>
    <header className={styles.header}><h1>LLMOps</h1><p>Langfuse에 쌓인 턴·호출·입출력·비용을 관리자 화면에서 확인합니다.</p></header>
    <Suspense fallback={<nav className={styles.tabs} aria-label="LLMOps 탭" />}><LlmopsNav /></Suspense>
    {children}
  </div>;
}
