import type { Metadata } from "next";
import Dashboard from "./dashboard";

const TITLES = new Map([["agents", "에이전트"], ["classifier", "질문 분류"], ["traces", "사용자 대화"], ["logs", "오류 기록"]]);

// 탭이 쿼리로만 바뀌어 여기서 제목을 정한다. 화면에서 document.title 을 고치면 Next가 뒤에 넣는 기본 제목에 덮인다.
export async function generateMetadata({ searchParams }: { searchParams: Promise<{ tab?: string }> }): Promise<Metadata> {
  return { title: `${TITLES.get((await searchParams).tab ?? "") ?? "개요"} · LLMOps` };
}

export default function Page() {
  return <Dashboard />;
}
