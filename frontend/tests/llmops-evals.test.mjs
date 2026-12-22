import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const page = readFileSync(new URL("../app/admin/llmops/evals/page.tsx", import.meta.url), "utf8");

test("evals review page has progress, shortcuts, split layout, and dataset add", () => {
  assert.match(page, /검수 진행/);
  assert.match(page, /event.key === "1"/);
  assert.match(page, /event.key === "2"/);
  assert.match(page, /event.key === "3"/);
  assert.match(page, /styles.split/);
  assert.match(page, /도구 요약/);
  assert.match(page, /review_verdict|correct/);
  assert.match(page, /데이터셋에 추가/);
  assert.match(page, /\/api\/admin\/llmops\/evals\/queue\//);
});

test("evals compare marks deltas and judge shows agreement", () => {
  assert.match(page, /experiments\/compare/);
  assert.match(page, /score_delta/);
  assert.match(page, /cost_delta/);
  assert.match(page, /latency_delta/);
  assert.match(page, /styles.up/);
  assert.match(page, /styles.down/);
  assert.match(page, /일치율/);
  assert.match(readFileSync(new URL("../app/admin/llmops/layout.tsx", import.meta.url), "utf8"), /is_superuser !== true/);
  assert.match(page, /disabled=\{busy \|\| !experimentOn\}/);
});

test("evals review claims nothing and saves nothing before 검수 시작", () => {
  const refresh = page.slice(page.indexOf("const refresh = useCallback"), page.indexOf("const act ="));
  assert.doesNotMatch(refresh, /post\b|send\(/);
  assert.match(page, /onClick=\{\(\) => void start\(\)\}>검수 시작</);
  assert.match(page, /if \(busy \|\| saving\.current \|\| !item\) return;/);
});
