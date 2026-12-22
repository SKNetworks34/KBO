import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import ts from "typescript";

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
  for (const token of ["트리", "타임라인", "대화", "로그", "검수 대기에 추가", "플레이그라운드로", "cost_input", "/admin/llmops/prompts?trace="]) {
    assert.match(traces, new RegExp(token.replace(/[?]/g, "\\?")));
  }
  assert.match(page, /\/api\/admin\/llmops\/evals\/queue-items\//);
  assert.doesNotMatch(page, /v2\/chat\/admin|observation_id/);
  assert.match(page, /더 보기/);
  assert.match(page, /next_cursor/);
  assert.match(page, /truncated/);
  assert.match(page, /AbortController/);
  assert.match(page, /Array\.isArray/);
  assert.match(read("../app/admin/llmops/api.ts"), /isComposing/);
  assert.match(page, /keyBlocked/);
  assert.match(page, /상한 내 표본/);
  assert.match(page, /setTimeout\(\(\) => setParams/);
  assert.match(traces, /obsId=\{node\.id\}/);
  assert.match(traces, /detail\.answer/);
  assert.match(traces, /rel="noopener noreferrer"/);
});

test("show pretty-prints JSON strings with Hangul intact and leaves plain text", () => {
  const source = read("../app/admin/llmops/api.ts").replace(/^import .*$/gm, "").replace(/export async function load[\s\S]*?\n}\n\nexport async function send[\s\S]*?\n}\n/, "");
  const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText.replace(/export /g, "");
  const { show } = new Function(compiled + "\nreturn { show };")();
  assert.equal(show('{"q":"\\uc624\\ub298"}'), '{\n  "q": "오늘"\n}');
  assert.equal(show("그냥 글"), "그냥 글");
  assert.equal(show("123"), "123");
  assert.equal(show(null), "");
});

test("overview keeps todo, metrics, trend, spend, tool, question type, cache and course path data", () => {
  const overview = read("../app/admin/llmops/overview.tsx");
  for (const token of ["할 일", "추이", "돈이 쓰인 곳", "도구별 사용", "질문 종류별 허용·거절", "캐시 재사용률", "캐시 생성", "코스 직접 반환 vs 일반 경로", "모델별 호출·비용"]) {
    assert.match(overview, new RegExp(token));
  }
  assert.match(overview, /tools \|\| \[\]\)\.filter\(row => !agentNames\.has\(row\.name\)\)/);
  assert.match(overview, /tab=traces&feedback=down&\$\{range\}/);
  assert.match(overview, /tab=traces&error=true&\$\{range\}/);
  assert.match(read("../app/admin/llmops/page.tsx"), /<OverviewPanel data=\{overview\}/);
});
