import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import ts from "typescript";
import { screen } from "./fixtures/llmops-screen.mjs";

const read = path => readFileSync(new URL(path, import.meta.url), "utf8");
const source = read("../app/admin/llmops/api.ts").replace(/^import .*$/gm, "").replace(/export async function load[\s\S]*?\n}\n\nexport async function send[\s\S]*?\n}\n/, "");
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText.replace(/export /g, "");
const api = new Function(compiled + "\nreturn { fmtNum, fmtCost, fmtMs, fmtTime, kstDay, kstRange, keyBlocked, today, daysAgo, validRange, rangeProblem, readRange, messagesOf, usageUnit };")();
const day = api.daysAgo;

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
  const page = read("../app/admin/llmops/dashboard.tsx");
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
  assert.match(ui, /title=\{describe\(point\)\}/);
  assert.match(ui, /표로 보기/);
  assert.match(read("../app/admin/llmops/overview.tsx"), /<BarChart points=/);
});

test("promote confirmation uses native dialog", () => {
  const page = read("../app/admin/llmops/prompts/detail/page.tsx");
  assert.match(page, /<dialog/);
  assert.match(page, /showModal\(\)/);
  assert.doesNotMatch(page, /aria-modal/);
});

test("a range counts only between 2020-01-01 and today, in order, within 366 days", () => {
  assert.equal(api.validRange(day(6), day(0)), true);
  assert.equal(api.validRange(day(0), day(0)), true);
  assert.equal(api.validRange(day(365), day(0)), true);
  for (const [from, to] of [[day(366), day(0)], ["0002-12-17", day(0)], ["2019-12-31", "2020-01-05"], [day(0), day(1)], [day(1), day(-1)], ["2026-02-30", day(0)], ["", day(0)]]) {
    assert.equal(api.validRange(from, to), false, `${from}~${to}`);
  }
  assert.deepEqual(api.readRange(day(3), null), { from: day(3), to: day(0) });
  assert.deepEqual(api.readRange("0002-12-17", day(0)), { from: day(6), to: day(0) });
  assert.deepEqual(api.readRange(null, "1999-01-01"), { from: day(6), to: day(0) });
});

test("date inputs keep half-typed values to themselves", async () => {
  const changes = [];
  const controls = await screen("app/admin/llmops/ui", { component: "PeriodControls", props: { from: day(6), to: day(0), busy: false, onChange: range => changes.push(range), onRefresh() {} } }).mount();
  const start = () => controls.find(node => node.type === "input" && node.props.type === "date");
  // 연도를 치면 0002-…, 0020-…, 0202-… 이 차례로 온다.
  for (const typed of ["0002-12-17", "0020-12-17", "0202-12-17"]) {
    await controls.change(start(), typed);
    assert.equal(start().props.value, typed);
  }
  assert.deepEqual(changes, []);
  await controls.change(start(), day(3));
  assert.deepEqual(changes, [{ from: day(3), to: day(0) }]);
  // 밖에서 기간이 바뀌면 칸도 그 값을 따른다.
  await controls.setProps({ from: day(29) });
  assert.equal(start().props.value, day(29));
});

test("a date that is not applied is explained after leaving the field", async () => {
  for (const [from, to, message] of [[day(6), day(0), ""], ["", day(0), "날짜를 모두 입력해 주세요."], ["2019-12-31", day(0), "2020-01-01부터 고를 수 있어요."],
    [day(1), day(-1), "오늘까지만 고를 수 있어요."], [day(0), day(1), "시작일이 종료일보다 늦어요."], [day(366), day(0), "기간은 366일까지예요."]]) {
    assert.equal(api.rangeProblem(from, to), message, `${from}~${to}`);
  }
  const controls = await screen("app/admin/llmops/ui", { component: "PeriodControls", props: { from: day(6), to: day(0), busy: false, onChange() {}, onRefresh() {} } }).mount();
  const inputs = () => controls.all().filter(node => node.type === "input" && node.props.type === "date");
  const hint = () => controls.find(node => node.props.role === "alert");
  await controls.change(inputs()[0], "0002-12-17");
  assert.equal(hint(), undefined);
  await controls.fire(inputs()[0], "onBlur", {});
  assert.match(controls.text(), /2020-01-01부터 고를 수 있어요\./);
  for (const input of inputs()) assert.equal(input.props["aria-describedby"], hint().props.id);
  await controls.change(inputs()[0], "0020-12-17"); // 다시 치면 벗어날 때까지 감춘다
  assert.equal(hint(), undefined);
  assert.equal(inputs()[0].props["aria-describedby"], undefined);
});

test("unknown-agent usage counts model calls, like the supervisor", () => {
  assert.deepEqual(["supervisor", "unknown", "ask_baseball"].map(api.usageUnit), ["모델 호출", "모델 호출", "실행"]);
});

test("an out-of-contract range in the address falls back to the last 7 days", async () => {
  const board = await screen("app/admin/llmops/dashboard", { url: `/admin/llmops?from=0002-12-17&to=${day(0)}`, server: () => ({}) }).dive("LlmopsAdminPage");
  assert.match(board.calls[0].path, new RegExp(`^/api/admin/llmops/overview/\\?from=${day(6)}T`));
});

test("model input messages name tool definitions and non-text parts, and survive odd tool calls", () => {
  const messages = api.messagesOf([
    { role: "user", content: [{ type: "image_url", image_url: { url: "x" } }] },
    { role: "tool", content: { type: "function", function: { name: "get_weather" } } },
    { role: "tool", content: "맑음" },
    { role: "assistant", content: "네", tool_calls: {} },
    { role: "assistant", content: "", tool_calls: [null, { name: "get_weather", args: {} }] },
  ]);
  assert.deepEqual(messages.map(message => message.role), ["사용자", "도구 정의", "도구", "AI", "AI"]);
  assert.equal(messages[0].text, "[image_url]");
  assert.deepEqual(messages[3].calls, []);
  assert.deepEqual(messages[4].calls.map(call => call.name), ["get_weather"]);
});
