import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const read = path => readFileSync(new URL(path, import.meta.url), "utf8");

test("llmops layout links overview traces logs evals ops prompts", () => {
  const layout = read("../app/admin/llmops/layout.tsx");
  for (const href of ["/admin/llmops", "/admin/llmops?tab=traces", "/admin/llmops?tab=logs", "/admin/llmops/evals", "/admin/llmops/ops", "/admin/llmops/prompts"]) {
    assert.match(layout, new RegExp(href.replace(/[?]/g, "\\?")));
  }
});

test("trace explorer keeps list, url filters, saved views, keyboard, and detail modes", () => {
  const page = read("../app/admin/llmops/page.tsx");
  const traces = read("../app/admin/llmops/traces.tsx");
  for (const token of ["user", "session", "jev_allowed", "capability", "min_latency", "feedback", "prompt", "trace_ids", "kbo-llmops-trace-views", "Escape", "j", "k", "facets"]) {
    assert.match(page, new RegExp(token));
  }
  for (const token of ["Tree", "Timeline", "대화", "Log", "검수 큐에 추가", "플레이그라운드로", "cost_input", "/admin/llmops/prompts?trace="]) {
    assert.match(traces, new RegExp(token.replace(/[?]/g, "\\?")));
  }
  assert.match(page, /\/api\/v2\/chat\/admin\/llmops\/evals\/queue-items\//);
  assert.match(page, /더 보기/);
  assert.match(page, /next_cursor/);
  assert.match(page, /truncated/);
  assert.match(page, /AbortController/);
  assert.match(page, /Array\.isArray/);
  assert.match(page, /isComposing/);
  assert.match(page, /상한 내 표본/);
  assert.match(page, /setTimeout\(\(\) => setParams/);
  assert.match(traces, /obsId=\{node\.id\}/);
  assert.match(traces, /rel="noopener noreferrer"/);
});

test("overview shows kbo jev agent tool cache and course path tables", () => {
  const page = read("../app/admin/llmops/page.tsx");
  for (const token of ["JEV 기능별 호출·거절", "에이전트별 비용·지연", "도구별 비용·지연", "캐시 적중률", "캐시 생성", "코스 직접 반환 vs 일반 경로"]) {
    assert.match(page, new RegExp(token));
  }
});
