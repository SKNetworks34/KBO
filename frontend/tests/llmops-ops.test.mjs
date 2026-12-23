import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import ts from "typescript";
import { expand, screen, text } from "./fixtures/llmops-screen.mjs";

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
  assert.match(clusters, /\/admin\/llmops\?tab=traces&trace_ids=/);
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
