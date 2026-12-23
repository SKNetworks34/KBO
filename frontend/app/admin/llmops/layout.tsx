"use client";

import Link from "next/link";
import { Suspense, useEffect, useRef, useState, type ReactNode } from "react";
import { usePathname, useSearchParams } from "next/navigation";
import { useMemberAuth } from "@/lib/member-auth";
import { HeaderSlot } from "./ui";
import styles from "./page.module.css";

const TABS = [
  { href: "/admin/llmops", id: "overview", label: "개요" },
  { href: "/admin/llmops?tab=agents", id: "agents", label: "에이전트" },
  { href: "/admin/llmops?tab=classifier", id: "classifier", label: "질문 분류" },
  { href: "/admin/llmops?tab=traces", id: "traces", label: "사용자 대화" },
  { href: "/admin/llmops?tab=logs", id: "logs", label: "오류 기록" },
  { href: "/admin/llmops/evals", id: "evals", label: "평가" },
  { href: "/admin/llmops/ops", id: "ops", label: "알림" },
  { href: "/admin/llmops/prompts", id: "prompts", label: "프롬프트" },
] as const;

function LlmopsNav() {
  const path = usePathname();
  const search = useSearchParams();
  const tab = search.get("tab") || "overview";
  // 탭을 옮겨도 고른 기간은 남긴다. 다른 필터는 넘기지 않는다.
  const range = new URLSearchParams();
  for (const key of ["from", "to"]) {
    const value = search.get(key);
    if (value) range.set(key, value);
  }
  const query = range.toString();
  const current = path.startsWith("/admin/llmops/evals") ? "evals"
    : path.startsWith("/admin/llmops/ops") ? "ops"
    : path.startsWith("/admin/llmops/prompts") ? "prompts"
    : tab === "agents" || tab === "classifier" || tab === "traces" || tab === "logs" ? tab : "overview";
  const nav = useRef<HTMLElement>(null);
  // 좁은 화면에서는 탭이 한 줄로 넘치므로 지금 탭이 보이게 민다.
  useEffect(() => { nav.current?.querySelector('[aria-current="page"]')?.scrollIntoView({ block: "nearest", inline: "center" }); }, [current]);
  return <nav ref={nav} className={styles.nav} aria-label="LLMOps 탭">
    {TABS.map(item => <Link key={item.id} href={query ? `${item.href}${item.href.includes("?") ? "&" : "?"}${query}` : item.href} aria-current={current === item.id ? "page" : undefined}>{item.label}</Link>)}
  </nav>;
}

export default function LlmopsLayout({ children }: { children: ReactNode }) {
  const { status, user } = useMemberAuth();
  const [actions, setActions] = useState<HTMLElement | null>(null);
  if (status === "loading") return <div className={`container ${styles.page}`}><p role="status">관리자 권한을 확인하고 있어요.</p></div>;
  if (status !== "authenticated" || user?.is_superuser !== true) {
    return <div className={`container ${styles.page}`}><h1>접근 권한이 없습니다</h1><p>최고 관리자만 LLMOps를 볼 수 있어요.</p><Link href="/admin">관리자 대시보드</Link></div>;
  }
  return <div className={`container ${styles.page}`}>
    <header className={styles.topbar}>
      <Link href="/admin" className={styles.back}>← 관리자</Link>
      <h1>LLMOps</h1>
      <div ref={setActions} className={styles.headerActions} />
    </header>
    <Suspense fallback={<nav className={styles.nav} aria-label="LLMOps 탭" />}><LlmopsNav /></Suspense>
    <HeaderSlot.Provider value={actions}>{children}</HeaderSlot.Provider>
  </div>;
}
