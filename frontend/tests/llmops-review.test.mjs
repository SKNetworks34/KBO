import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import ts from "typescript";

const read = path => readFileSync(new URL(path, import.meta.url), "utf8");
const source = read("../app/admin/llmops/api.ts").replace(/^import .*$/gm, "").replace(/export async function load[\s\S]*?\n}\n\nexport async function send[\s\S]*?\n}\n/, "");
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText.replace(/export /g, "");
const api = new Function(compiled + "\nreturn { fmtNum, fmtCost, fmtMs, fmtTime, kstDay, kstRange, keyBlocked };")();

test("number, cost, latency and time formats", () => {
  assert.equal(api.fmtNum(1234567), "1,234,567");
  assert.equal(api.fmtCost(0.019700001), "$0.0197");
  assert.equal(api.fmtCost(null), "—");
  assert.equal(api.fmtMs(9012), "9.0초");
  assert.equal(api.fmtMs(253), "253ms");
  assert.match(api.fmtTime("2026-12-20T16:54:49.147Z"), /26\. 12\. 21\./);
  assert.equal(api.fmtTime("not a date"), "not a date");
});

test("date defaults and API range use KST, not UTC", () => {
  assert.equal(api.kstDay(Date.parse("2026-12-20T16:00:00Z")), "2026-12-21");
  assert.deepEqual(api.kstRange("2026-12-14", "2026-12-21"), { from: "2026-12-14T00:00:00+09:00", to: "2026-12-21T23:59:59.999+09:00" });
});

test("keyBlocked ignores combos, IME, and typing targets", () => {
  const base = { ctrlKey: false, metaKey: false, altKey: false, isComposing: false, target: { tagName: "BUTTON" } };
  assert.equal(api.keyBlocked(base), false);
  for (const patch of [{ ctrlKey: true }, { metaKey: true }, { altKey: true }, { isComposing: true }, { target: { tagName: "SELECT" } }, { target: { tagName: "TEXTAREA" } }, { target: { tagName: "DIV", isContentEditable: true } }]) {
    assert.equal(api.keyBlocked({ ...base, ...patch }), true);
  }
});

test("evals shortcuts are guarded and verdict saves cannot overlap", () => {
  const page = read("../app/admin/llmops/evals/page.tsx");
  assert.match(page, /keyBlocked\(event\)/);
  assert.match(page, /if \(busy \|\| saving\.current/);
  assert.match(page, /AbortController/);
  assert.match(page, /직전:/);
  assert.match(page, /role="status" aria-live="polite"/);
});

test("trace detail or queue failures keep the list and show an alert with retry", () => {
  const page = read("../app/admin/llmops/page.tsx");
  const detailEffect = page.slice(page.indexOf("const id = traces[selected]"), page.indexOf("window.addEventListener"));
  assert.doesNotMatch(detailEffect, /fail\(|setKind/);
  assert.match(page, /setPanelError\(\{ text/);
  assert.match(page, /다시 시도/);
  assert.match(page, /const addQueue[\s\S]*?setPanelError[\s\S]*?const more/);
});

test("ops confirms rule deletion and the chart has text alternatives", () => {
  const page = read("../app/admin/llmops/ops/page.tsx");
  assert.match(page, /window\.confirm/);
  const ui = read("../app/admin/llmops/ui.tsx");
  assert.match(ui, /<title>\{describe\(point\)\}<\/title>/);
  assert.match(ui, /srOnly/);
  assert.match(read("../app/admin/llmops/page.tsx"), /<BarChart points=\{pts\(point => point\.traces\)\}/);
});

test("promote confirmation uses native dialog", () => {
  const page = read("../app/admin/llmops/prompts/detail/page.tsx");
  assert.match(page, /<dialog/);
  assert.match(page, /showModal\(\)/);
  assert.doesNotMatch(page, /aria-modal/);
});
