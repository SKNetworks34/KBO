import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { test } from "node:test";
import ts from "typescript";

const require = createRequire(import.meta.url);
const styles = new Proxy({}, { get: (_, key) => String(key) });
const mocks = { "./api": {}, "./page.module.css": { __esModule: true, default: styles } };
const source = readFileSync(new URL("../app/admin/llmops/ui.tsx", import.meta.url), "utf8");
const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true } }).outputText;
const ui = { exports: {} };
new Function("require", "module", "exports", code)(id => mocks[id] ?? require(id), ui, ui.exports);
const render = points => require("react-dom/server").renderToStaticMarkup(require("react").createElement(ui.exports.BarChart, { points, format: value => value == null ? "—" : `v${value}`, label: "추이" }));

test("0 draws no bar, a missing value stays empty, and only the peak and last values are written", () => {
  const html = render([{ label: "1", value: 4 }, { label: "2", value: 0 }, { label: "3", value: null }, { label: "4", value: 1 }, { label: "5", value: 2 }]);
  assert.equal((html.match(/class="barFill"/g) || []).length, 3);
  assert.deepEqual([...html.matchAll(/class="chartValue"[^>]*>([^<]*)</g)].map(match => match[1]), ["v4", "v2"]);
  assert.match(html, /<td>—<\/td>/);
  assert.match(html, /표로 보기/);
  assert.match(render([{ label: "1", value: null }]), /표시할 데이터가 없어요/);
});

test("the last value sits on its own bar unless it would collide with the peak", () => {
  // 재기 전 폭(350px = 390 화면)으로 판단한다.
  const written = values => [...render(values.map((value, index) => ({ label: String(index), value }))).matchAll(/class="chartValue"[^>]*bottom:([^"]+)"[^>]*>([^<]*)</g)].map(match => [match[2], match[1]]);
  const week = lastValue => written([0, 0, 0, 0, 0, 0.012345, lastValue]);
  assert.deepEqual(week(0.006001)[1], ["v0.006001", `calc(${0.006001 / 0.012345 * 100}% + 2px)`]);
  assert.deepEqual(week(0.012001)[1], ["v0.012001", "calc(100% + 20px)"]);
  assert.deepEqual(written([...Array(88).fill(0), 10, 6]), [["v10", "calc(100% + 2px)"]]);
});
