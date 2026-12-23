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

test("dataset adds go through the masked preview form with a required confirmation", () => {
  const form = readFileSync(new URL("../app/admin/llmops/dataset-form.tsx", import.meta.url), "utf8");
  assert.match(form, /dataset-items\/preview\//);
  assert.match(form, /pii_confirmed: confirmed/);
  assert.match(form, /type="checkbox" required checked=\{confirmed\}[^\n]*개인정보가 남아 있지 않은지 확인했어요/);
  assert.match(form, /onKeyDown=\{event => event\.stopPropagation\(\)\}/);  // 폼에서는 검수·목록 단축키가 안 먹는다
  assert.match(form, /turn\.status === "check"[^\n]*확인 필요/);
  assert.doesNotMatch(form, /<dialog|dangerouslySetInnerHTML/);
  assert.doesNotMatch(page, /post\("\/api\/admin\/llmops\/evals\/dataset-items\/"/);
  assert.match(page, /<DatasetForm key=\{item\.trace_id\}/);
  assert.match(readFileSync(new URL("../app/admin/llmops/traces.tsx", import.meta.url), "utf8"), /<DatasetForm key=\{detail\.trace_id\}/);
  for (const column of ["<th>용도</th>", "<th>구분</th>", "<th>개인정보</th>"]) assert.ok(page.includes(column), column);
  assert.match(page, /row\.name !== "kbo-user-classifier"/);
});

test("evals review claims nothing and saves nothing before 검수 시작", () => {
  const refresh = page.slice(page.indexOf("const refresh = useCallback"), page.indexOf("const act ="));
  assert.doesNotMatch(refresh, /post\b|send\(/);
  assert.match(page, /onClick=\{\(\) => void start\(\)\}>검수 시작</);
  assert.match(page, /if \(busy \|\| saving\.current \|\| !item\) return;/);
});
