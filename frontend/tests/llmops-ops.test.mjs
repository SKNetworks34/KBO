import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import ts from "typescript";
import { ApiError, deferred, every, expand, screen, text, within } from "./fixtures/llmops-screen.mjs";

const read = path => readFileSync(new URL(path, import.meta.url), "utf8");
const page = read("../app/admin/llmops/ops/page.tsx");
// 모듈을 CommonJS 로 옮겨 불러온다. 가져오기는 함수를 부를 때만 쓰여서 빈 객체로 막는다.
const compile = path => {
  const code = ts.transpileModule(read(path), { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX } }).outputText;
  const exports = {};
  new Function("require", "exports", code)(() => ({}), exports);
  return exports;
};

test("alerts page keeps alert CRUD, history and anomaly chart; question clusters fold into the traces tab", () => {
  assert.match(page, /\/api\/admin\/llmops\/ops\/rules\//);
  assert.match(page, /action: "delete"/);
  assert.match(page, /\/api\/admin\/llmops\/ops\/alerts\//);
  assert.match(page, /\/api\/admin\/llmops\/ops\/anomalies\//);
  assert.doesNotMatch(page, /topics|질문 묶음/);
  assert.match(page, /<BarChart /);
  assert.match(read("../app/admin/llmops/ui.tsx"), /role="img"/);
  assert.equal(page.includes("LANGFUSE_SECRET"), false);
  const clusters = read("../app/admin/llmops/clusters.tsx");
  assert.match(clusters, /\/api\/admin\/llmops\/ops\/topics\//);
  assert.match(clusters, /cluster\.href/);
  // 묶음 제목은 첫 질문 + 나머지 건수, 처음에는 접혀 있고 펼칠 때만 부른다.
  assert.match(clusters, /\{cluster\.questions\[0\]\}\{cluster\.size > 1 && ` 외 \$\{cluster\.size - 1\}건`\}/);
  assert.match(clusters, /useState\(false\);[\s\S]*if \(!open\) return;/);
  assert.match(read("../app/admin/llmops/dashboard.tsx"), /<ProblemClusters /);
});

test("alert thresholds are typed as %, seconds and dollars and stored as ratios, ms and USD", () => {
  const api = compile("../app/admin/llmops/api.ts");
  // 반올림이 없으면 0.07 / 0.01 = 7.000000000000001, 1.005 * 1000 = 1004.9999999999999 가 된다.
  for (const [metric, shown, stored] of [["error_rate", 7, 0.07], ["thumbs_down_rate", 0.7, 0.007], ["jev_reject_rate", 29, 0.29], ["p95_latency", 1.005, 1005], ["hourly_cost", 0.1, 0.1]]) {
    assert.equal(api.alertStored(metric, shown), stored, metric);
    assert.equal(api.alertShown(metric, stored), shown, metric);
  }
  assert.equal(api.fmtAlert("error_rate", 0.07), "7%");
  assert.equal(api.fmtAlert("p95_latency", 4200), "4.2초");
  assert.equal(api.fmtAlert("hourly_cost", 1.5), "$1.5");
  assert.equal(api.fmtAlert("error_rate", null), "—");
  // 새 규칙과 지표를 바꾼 규칙에는 기준값을 미리 넣지 않는다.
  assert.match(page, /threshold: "", webhook_url/);
  assert.match(page, /metric: event\.target\.value, threshold: ""/);
});

test("every LLMOps tab title comes from Next metadata and matches its tab label", async () => {
  const layout = read("../app/admin/llmops/layout.tsx");
  assert.doesNotMatch(layout, /document\.title/);
  const tabs = [...layout.matchAll(/href: "\/admin\/llmops([^"]*)", id: "\w+", label: "([^"]+)"/g)];
  assert.equal(tabs.length, 8);
  for (const [, path, label] of tabs) {
    // "/evals" 같은 경로 탭은 폴더의 layout, 쿼리 탭은 page 의 generateMetadata.
    const route = compile(`../app/admin/llmops/${path.startsWith("/") ? `${path.slice(1)}/layout.tsx` : "page.tsx"}`);
    const metadata = route.metadata ?? await route.generateMetadata({ searchParams: Promise.resolve({ tab: new URLSearchParams(path.slice(1)).get("tab") ?? undefined }) });
    assert.equal(metadata.title, `${label} · LLMOps`, label);
  }
});

const day = n => new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Seoul" }).format(Date.now() - n * 86400000);
const openOps = (server, url = "/admin/llmops/ops") => screen("app/admin/llmops/ops/page", { url, server }).dive("OpsPage");
const anomalyCalls = ops => ops.calls.filter(call => call.path.includes("/ops/anomalies/"));

test("alerts read and write the period in the address", async () => {
  const ops = await openOps(() => ({ results: [], days: [] }), `/admin/llmops/ops?from=${day(29)}&to=${day(0)}`);
  assert.match(anomalyCalls(ops)[0].path, new RegExp(`from=${day(29)}T`));
  const period = () => ops.find(node => node.type?.name === "PeriodControls");
  await ops.act(() => period().props.onChange({ from: day(13), to: day(0) }));
  assert.equal(ops.url, `/admin/llmops/ops?from=${day(13)}&to=${day(0)}`);
  assert.match(anomalyCalls(ops).at(-1).path, new RegExp(`from=${day(13)}T`));
  const bad = await openOps(() => ({ results: [], days: [] }), "/admin/llmops/ops?from=1999-01-01");
  assert.match(anomalyCalls(bad)[0].path, new RegExp(`from=${day(6)}T`));
});

test("the anomaly chart says when only part of the records were read", async () => {
  const days = [{ date: "2026-12-23", value: 1, median_7d: null, anomaly: false, traces: 1 }];
  const chartText = async truncated => {
    const ops = await openOps((method, path) => path.includes("anomalies") ? { days, truncated } : { results: [] });
    return text(expand(ops.find(node => node.type?.name === "Chart"), ["Chart"]));
  };
  assert.match(await chartText(true), /일부만/);
  assert.doesNotMatch(await chartText(false), /일부만/);
});

test("a zero bar that lacks a median keeps the gray-bar legend", async () => {
  const days = [{ date: "2026-12-23", value: 0, median_7d: null, anomaly: false, traces: 1 }];
  const ops = await openOps((method, path) => path.includes("anomalies") ? { days } : { results: [] });
  assert.match(text(expand(ops.find(node => node.type?.name === "Chart"), ["Chart"])), /회색 막대/);
});

const rule = (id, extra) => ({ id, name: `규칙 ${id}`, metric: "error_rate", period_hours: 1, threshold: 0.05, webhook_url: "https://example.com/…", cooldown_minutes: 60, enabled: true, ...extra });
const opsServer = ({ rules = [], post = () => ({}), anomalies = () => ({ days: [] }) } = {}) => (method, path, body) =>
  method === "POST" ? post(path, body) : path.includes("/ops/rules/") ? (typeof rules === "function" ? rules() : { results: rules })
    : path.includes("/ops/anomalies/") ? anomalies() : { results: [] };
const input = (view, label) => within(view.find(node => node.type === "label" && text(node).startsWith(label)), node => node.type === "input");
const rowButton = (view, name, label) => within(within(view.tree, node => node.type === "tr" && text(node).startsWith(name)), node => node.type === "button" && text(node) === label);
const submit = view => view.fire(view.find(node => node.type === "form"), "onSubmit", { preventDefault() {} });

test("alerts show rules, then history, then the trend with its period next to it", async () => {
  const view = await openOps(opsServer());
  assert.deepEqual(every(view.tree, node => node.type === "h2").map(text), ["알림 규칙", "발송 이력", "평소 대비 추이"]);
  const head = view.find(node => String(node.props.className).startsWith("sectionHead") && within(node, item => item.type?.name === "PeriodControls"));
  assert.equal(text(within(head, item => item.type === "h2")), "평소 대비 추이");
  assert.equal(view.find(node => node.type?.name === "PeriodControls").props.inline, true);
});

test("a saved ratio of 100% or more is marked and can still be renamed, new ones must be under 100", async () => {
  const sent = [];
  const view = await openOps(opsServer({ rules: [rule(1, { threshold: 10 }), rule(2)], post: (path, body) => { sent.push(body); return {}; } }));
  assert.match(text(within(view.tree, node => node.type === "tr" && text(node).startsWith("규칙 1"))), /울리지 않음/);
  assert.doesNotMatch(text(within(view.tree, node => node.type === "tr" && text(node).startsWith("규칙 2"))), /울리지 않음/);
  await view.click(rowButton(view, "규칙 1", "수정"));
  assert.equal(input(view, "기준값").props.max, undefined);
  assert.equal(input(view, "재알림 간격").props.min, 1);
  await view.change(input(view, "이름"), "새 이름");
  await submit(view);
  assert.deepEqual([sent.at(-1).name, sent.at(-1).threshold], ["새 이름", 10]);
  await view.click("알림 만들기");
  await view.change(within(view.find(node => node.type === "label" && text(node).startsWith("지표")), node => node.type === "select"), "error_rate");
  await view.change(input(view, "기준값"), "100");
  await submit(view);
  assert.equal(sent.length, 1);
  assert.match(view.text(), /100% 미만/);
});

test("alert numbers keep 6 significant digits", () => {
  const api = compile("../app/admin/llmops/api.ts");
  assert.equal(api.fmtAlert("p95_latency", 12004), "12.004초");
  assert.equal(api.fmtAlert("p95_latency", 12000), "12초");
  assert.equal(api.fmtAlert("error_rate", 0.99999), "99.999%");
  assert.equal(api.fmtAlert("hourly_cost", 1.23456), "$1.23456");
});

test("while a rule is saving, no other rule form opens or closes", async () => {
  const late = deferred();
  const view = await openOps(opsServer({ rules: [rule(1), rule(2)], post: () => late.promise }));
  await view.click(rowButton(view, "규칙 1", "수정"));
  await submit(view);
  assert.equal(rowButton(view, "규칙 2", "수정").props["aria-disabled"], true);
  await view.click(rowButton(view, "규칙 2", "수정"));
  await view.click("알림 만들기");
  await view.click("취소");
  await view.click(rowButton(view, "규칙 2", "삭제"));
  assert.equal(input(view, "이름").props.value, "규칙 1");
  assert.equal(view.calls.filter(call => call.method === "POST").length, 1);
  await view.act(() => late.resolve({}));
  assert.equal(view.find(node => node.type === "form"), undefined);
});

test("rule and history errors are shown, and the Langfuse notice follows the chart only", async () => {
  const down = () => Promise.reject(new ApiError("서비스를 사용할 수 없어요.", 503));
  let chartUp = false;
  const view = await openOps(opsServer({ rules: down, anomalies: () => chartUp ? { days: [] } : down() }));
  assert.equal(text(expand(view.tree, ["LoadError"])).match(/불러오지 못했어요\. 서비스를 사용할 수 없어요\./g).length, 1);
  assert.match(view.text(), /Langfuse가 설정되지 않아/);
  chartUp = true;
  await view.change(within(view.find(node => node.type === "label" && text(node).startsWith("지표")), node => node.type === "select"), "p95_latency");
  assert.doesNotMatch(view.text(), /Langfuse가 설정되지 않아/);
});

test("question clusters drop a regroup reply for another period", async () => {
  const late = deferred();
  const topics = label => ({ method: "keyword", count: 1, clusters: [{ label, size: 1, trace_ids: [label], questions: [`${label} 질문`], href: `/admin/llmops?tab=traces&trace_ids=${label}` }] });
  const view = await screen("app/admin/llmops/clusters", { component: "ProblemClusters", props: { from: day(6), to: day(0), reload: 0, hidden: false },
    server: (method, path) => method === "POST" ? late.promise : topics(path.includes(day(6)) ? "A" : "B") }).mount();
  await view.fire(view.find(node => node.type === "details"), "onToggle", { currentTarget: { open: true } });
  await view.click("새로 묶기");
  await view.setProps({ from: day(29) });
  await view.act(() => late.resolve(topics("OLD")));
  assert.match(view.text(), /B 질문/);
  assert.doesNotMatch(view.text(), /OLD 질문|새로 묶었어요/);
  assert.equal(view.find(node => node.type === "a").props.href, `/admin/llmops?tab=traces&trace_ids=B&from=${day(29)}&to=${day(0)}`);
});
