import assert from "node:assert/strict";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { test } from "node:test";
import ts from "typescript";
import { ApiError, deferred, every, expand, screen as mount, text, within } from "./fixtures/llmops-screen.mjs";

const read = path => readFileSync(new URL(path, import.meta.url), "utf8");

test("llmops layout links overview agents traces logs evals ops prompts", () => {
  const layout = read("../app/admin/llmops/layout.tsx");
  assert.match(layout, /label: "개요" \},\n[^\n]*label: "에이전트" \},\n[^\n]*label: "질문 분류"/);
  for (const href of ["/admin/llmops", "/admin/llmops?tab=agents", "/admin/llmops?tab=classifier", "/admin/llmops?tab=traces", "/admin/llmops?tab=logs", "/admin/llmops/evals", "/admin/llmops/ops", "/admin/llmops/prompts"]) {
    assert.match(layout, new RegExp(href.replace(/[?]/g, "\\?")));
  }
});

test("llmops CSS writes colors only in variable definitions and defines every --llm- color it uses", () => {
  const dir = new URL("../app/admin/llmops/", import.meta.url);
  const css = readdirSync(dir, { recursive: true }).filter(name => name.endsWith(".css"))
    .map(name => readFileSync(new URL(name, dir), "utf8").replace(/\/\*[\s\S]*?\*\//g, "")).join("\n");
  const declarations = [...css.matchAll(/\{([^{}]*)\}/g)].flatMap(rule => rule[1].split(";")).map(line => line.trim()).filter(line => line && !line.startsWith("--"));
  const color = /#[0-9a-f]{3,8}\b|\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\(|(?<![\w-])(?:white|black|red|green|blue|gray|grey|orange|yellow|purple|pink|brown|navy|teal|silver)(?![\w-])/i;
  assert.deepEqual(declarations.filter(line => color.test(line)), []);
  const defined = new Set([...css.matchAll(/(--llm-[\w-]+)\s*:/g)].map(match => match[1]));
  assert.deepEqual([...css.matchAll(/var\((--llm-[\w-]+)/g)].map(match => match[1]).filter(name => !defined.has(name)), []);
});

test("trace explorer keeps list, url filters, saved views, keyboard, and detail modes", () => {
  const page = read("../app/admin/llmops/dashboard.tsx");
  const traces = read("../app/admin/llmops/traces.tsx");
  for (const token of ["user", "session", "jev_allowed", "capability", "min_latency", "feedback", "prompt", "trace_ids", "kbo-llmops-trace-views", "Escape", "j", "k", "facets"]) {
    assert.match(page, new RegExp(token));
  }
  for (const token of ["트리", "타임라인", "대화", "로그", "검수 대기에 추가", "프롬프트 시험으로", "cost_input", "/admin/llmops/prompts?trace="]) {
    assert.match(traces, new RegExp(token.replace(/[?]/g, "\\?")));
  }
  assert.match(page, /\/api\/admin\/llmops\/evals\/queue-items\//);
  assert.match(page, /\/api\/admin\/llmops\/agents\//);
  assert.match(page, /\/api\/admin\/llmops\/classifier\//);
  assert.match(page, /"trace_ids", "agent"\] as const/);
  assert.match(page, /search\.get\("open"\) === "1"/);
  assert.doesNotMatch(page, /v2\/chat\/admin|observation_id/);
  assert.match(page, /더 보기/);
  assert.match(page, /next_cursor/);
  assert.match(page, /truncated/);
  assert.match(page, /AbortController/);
  assert.match(page, /Array\.isArray/);
  assert.match(read("../app/admin/llmops/api.ts"), /isComposing/);
  assert.match(page, /keyBlocked/);
  assert.match(page, /상한 내 표본/);
  assert.match(page, /setTimeout\(\(\) => setFilter/);
  assert.match(traces, /obsId=\{node\.id\}/);
  assert.match(traces, /detail\.answer/);
  assert.match(traces, /rel="noopener noreferrer"/);
  // 개인정보 라벨은 있을 때만 목록과 상세에 보이고, 평가 점수 줄에는 섞지 않는다.
  assert.match(page, /row\.pii_status === "확인 필요"\) && <span[^\n]*>개인정보 \{row\.pii_status\}<\/span>\}/);
  assert.match(traces, /\{detail\.pii_status && <span>개인정보 \{detail\.pii_status\}<\/span>\}/);
  assert.match(traces, /score\.name !== "pii_status"/);
});

function apiHelpers() {
  const source = read("../app/admin/llmops/api.ts").replace(/^import .*$/gm, "").replace(/export async function load[\s\S]*?\n}\n\nexport async function send[\s\S]*?\n}\n/, "");
  const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText.replace(/export /g, "");
  return new Function(compiled + "\nreturn { show, majorSteps, userTag, messagesOf };")();
}

test("major steps lift children of hidden shells to the nearest visible ancestor and keep errors", () => {
  const { majorSteps } = apiHelpers();
  const step = (name, children = [], level = "DEFAULT") => ({ name, level, children });
  const tree = [step("LangGraph", [
    step("JevGuidelineMiddleware.before_agent", [step("jev_decision")]),
    step("model", [step("ChatOpenAI")]),
    step("tools", [step("ask_baseball", [step("LangGraph", [step("model", [step("ChatOpenAI")])])])]),
    step("ModelCallLimitMiddleware.before_model", [], "ERROR"),
  ])];
  const names = nodes => nodes.map(node => node.children.length ? [node.name, names(node.children)] : node.name);
  assert.deepEqual(names(majorSteps(tree)), [["LangGraph", [
    "jev_decision", "ChatOpenAI", ["ask_baseball", ["ChatOpenAI"]], "ModelCallLimitMiddleware.before_model",
  ]]]);
});

test("user tag shows only a hashed id and message lists read by role", () => {
  const { userTag, messagesOf } = apiHelpers();
  assert.equal(userTag("member:a1b2c3d4e5f6a7b8"), "사용자 a1b2c3");
  assert.equal(userTag("guest:0f9e8d7c6b5a4f3e"), "사용자 0f9e8d");
  for (const raw of ["1234567", "fan@example.com", "member:42", null]) assert.equal(userTag(raw), "");
  const rows = messagesOf({ messages: [{ type: "human", content: "순위 알려줘" }, { role: "assistant", content: "", tool_calls: [{ name: "get_standings", args: {} }] }] });
  assert.deepEqual(rows.map(row => [row.role, row.text, row.calls.map(call => call.name)]), [["사용자", "순위 알려줘", []], ["AI", "", ["get_standings"]]]);
  for (const other of ["그냥 글", { type: "constructor", content: 1 }, { answer: "x" }, [], null]) assert.equal(messagesOf(other), null);
});

test("show pretty-prints JSON strings with Hangul intact and leaves plain text", () => {
  const { show } = apiHelpers();
  assert.equal(show('{"q":"\\uc624\\ub298"}'), '{\n  "q": "오늘"\n}');
  assert.equal(show("그냥 글"), "그냥 글");
  assert.equal(show("123"), "123");
  assert.equal(show(null), "");
});

test("overview keeps todo, metrics, trend, spend, tool, question type, cache and course path data", () => {
  const overview = read("../app/admin/llmops/overview.tsx");
  for (const token of ["할 일", "추이", "에이전트별 비용", "도구별 사용", "질문 종류", "캐시 적중률", "캐시 생성", "코스 바로 답변과 일반 답변", "모델별 호출·비용"]) {
    assert.match(overview, new RegExp(token));
  }
  // 캐시 적중률은 첫 화면 핵심 숫자 한 곳에만 있고, 추이에도 고를 수 있다.
  assert.match(overview, /<dt>캐시 적중률<\/dt>/);
  assert.doesNotMatch(overview, /캐시 재사용률/);
  assert.match(overview, /label: "캐시", chart: "캐시 적중률", format: pct, pick: \(point: Series\) => point\.cache_ratio/);
  assert.match(overview, /tools \|\| \[\]\)\.filter\(row => !agentNames\.has\(row\.name\)\)/);
  assert.match(overview, /tab=traces&feedback=down&\$\{range\}/);
  assert.match(overview, /tab=traces&error=true&\$\{range\}/);
  assert.match(read("../app/admin/llmops/dashboard.tsx"), /<OverviewPanel data=\{overview\}/);
  assert.equal(overview.match(/tab=agents&\$\{range\}/g).length, 1);
  assert.equal(overview.match(/tab=classifier&\$\{range\}/g).length, 1);
});

// 화면 모듈을 그대로 옮겨 서버 렌더한다. 링크·CSS·API 클라이언트만 흉내낸다.
function screen(name) {
  const require = createRequire(import.meta.url);
  const React = require("react");
  const mocks = {
    "./page.module.css": { __esModule: true, default: new Proxy({}, { get: (_, key) => String(key) }) },
    "next/link": { __esModule: true, default: ({ children, ...props }) => React.createElement("a", props, children) },
    "@/lib/api/client": {}, "@/lib/member-auth-request": {},
    "@/styles/chat-answer.css": {}, "@/components/youtube-video-player": { YouTubeVideoPlayer: () => React.createElement("iframe") },
  };
  const cache = {};
  const load = id => {
    if (id in mocks) return mocks[id];
    if (!id.startsWith("./") && !id.startsWith("@/")) return require(id);
    if (!cache[id]) {
      const base = id.startsWith("@/") ? `../${id.slice(2)}` : `../app/admin/llmops/${id.slice(2)}`;
      const file = [".tsx", ".ts"].map(ext => new URL(base + ext, import.meta.url)).find(url => existsSync(url));
      const code = ts.transpileModule(readFileSync(file, "utf8"), { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true } }).outputText;
      const loaded = { exports: {} };
      new Function("require", "module", "exports", code)(load, loaded, loaded.exports);
      cache[id] = loaded.exports;
    }
    return cache[id];
  };
  const component = load(`./${name}`);
  return (key, props) => require("react-dom/server").renderToStaticMarkup(React.createElement(component[key], props));
}

test("trace detail opens on this question and answer, with earlier turns folded and no auto media", () => {
  const messages = [{ role: "user", content: "지난 질문" }, { role: "assistant", content: "지난 답" }, { role: "user", content: "주차 알려줘" }];
  const node = { id: "r", type: "CHAIN", name: "LangGraph", start_time: "2026-12-22T05:00:00Z", end_time: "2026-12-22T05:00:01Z", latency_ms: 1000, model: null,
    input_tokens: 0, output_tokens: 0, cache_tokens: 0, cost: 0, level: "DEFAULT", status_message: null, input: { messages }, output: null, prompt_name: null, prompt_version: null, children: [] };
  const detail = { trace_id: "t1", question: "주차 알려줘", latency_ms: 1000, tokens: 0, cost: 0, cache_tokens: 0, langfuse_url: "#", scores: [], tree: [node],
    answer: "**주차장**은 [영상](https://www.youtube.com/watch?v=vid1AAAAAAA) 참고 ![지도](https://image.tving.com/a.png)" };
  const html = screen("traces")("TracePanel", { detail, onQueue: () => {}, onClose: () => {} });
  for (const token of ["이번 질문", "<p>주차 알려줘</p>", "<strong>주차장</strong>", "이전 대화 2개", "입력 원문", "[이미지: 지도]"]) assert.ok(html.includes(token), token);
  assert.doesNotMatch(html, /\*\*|<iframe|<img|지난 답/);
  assert.ok(html.indexOf("이번 질문") < html.indexOf("<dt>시각</dt>"));
});

test("agents tab lists every agent, opens the costliest one and keeps prompts for unused ones", () => {
  const render = screen("agents");
  const agent = (name, calls, cost, extra) => ({ name, calls, cost, p50_latency_ms: calls ? 3000 : null, error_rate: calls ? 0 : null,
    cache_ratio: calls ? 0.216 : null, tools: [], days: [], recent: [], ...extra });
  const data = { truncated: false, agents: [
    agent("supervisor", 29, 0.0314),
    agent("ask_travel_research", 2, 0.0067, {
      p50_latency_ms: 13000, tools: [{ name: "search_places", calls: 4 }, { name: "get_stadium", calls: 2 }],
      days: [{ date: "2026-12-23", calls: 2, cost: 0.0067 }],
      recent: [{ trace_id: "t1", question: "잠실 맛집 알려줘", start_time: "2026-12-23T05:00:00Z", latency_ms: 13000, error: true }],
    }),
    agent("ask_course", 0, 0),
  ] };
  const view = picked => render("AgentsPanel", { data, from: "2026-12-17", to: "2026-12-23", picked, onPick: () => {} });
  const words = html => html.replace(/<[^>]+>/g, " ");
  // 주소에 없거나 모르는 이름이면 비용이 가장 큰 에이전트.
  for (const picked of ["", "nobody"]) assert.match(view(picked), /aria-current="true"[^>]*><span>총괄 에이전트</);
  assert.ok(words(view("")).includes("모델 호출 29"));
  const travel = view("ask_travel_research");
  for (const token of ["실행 2", "이 에이전트 13.0초", "보통 응답 13.0초", "비용 $0.0067(18%)", "오류율 0%", "캐시 적중률 21.6%", "장소 검색", "4회", "구장 정보 조회", "잠실 맛집 알려줘", "기본 역할"]) {
    assert.ok(words(travel).includes(token), token);
  }
  assert.match(travel, /href="\/admin\/llmops\?tab=traces&amp;trace_ids=t1&amp;open=1&amp;from=2026-12-17&amp;to=2026-12-23"/);
  assert.match(travel, /href="\/admin\/llmops\/prompts\/detail\?name=kbo%2Ftravel"/);
  // 기록이 없는 날도 0으로 채워 기간의 모든 날짜를 보인다.
  assert.equal(travel.match(/<tr><td>12\/\d+<\/td>/g).length, 7);
  assert.doesNotMatch(words(travel), /[a-z]+_[a-z]+|supervisor/);
  const course = view("ask_course");
  assert.match(course, /class="unused"[^>]*><span>코스 에이전트</);
  assert.ok(words(course).includes("이 기간에 호출이 없어요."));
  assert.ok(course.includes("name=kbo%2Fcourse-editing"));
  assert.doesNotMatch(words(course), /최근 대화|사용한 도구/);
});

test("overview links only the counts above zero and keeps the cache saving next to the cache hit rate", () => {
  const data = { traces: 1, llm_calls: 1, input_tokens: 10, output_tokens: 0, total_tokens: 10, cache_tokens: 2, cache_creation_tokens: 0, cache_ratio: 0.2,
    cost: 0.01, latency_p50_ms: 100, latency_p95_ms: 200, errors: 0, models: [], jev_reject_rate: null, jev_total: 0, jev_rejected: 0, jev_capabilities: [],
    thumbs_up: 0, thumbs_down: 2, review_queue_pending: 3, truncated: false, langfuse_url: "#" };
  const render = screen("overview");
  const view = cache_saving => render("OverviewPanel", { data: { ...data, cache_saving }, from: "2026-12-17", to: "2026-12-23" });
  const html = view(null);
  // 할 일은 숫자 줄보다 위의 버튼 줄이고, 0건은 링크 없는 흐린 글자로 뒤에 온다.
  assert.match(html, /<a[^>]*href="\/admin\/llmops\/evals"[^>]*class="btn"[^>]*>검수 대기 3<\/a><a[^>]*feedback=down[^>]*>아쉬워요 2<\/a><span class="muted">오류 0<\/span>/);
  assert.doesNotMatch(html, /error=true/);
  assert.ok(html.indexOf("검수 대기 3") < html.indexOf("<dt>대화</dt>"));
  const judged = render("OverviewPanel", { data: { ...data, jev_total: 16, jev_rejected: 4, jev_capabilities: [{ name: "(없음)", calls: 6, rejected: 4 }, { name: "standings", calls: 10, rejected: 0 }] }, from: "2026-12-17", to: "2026-12-23" });
  assert.ok(judged.includes("답변 거절 4/16"));
  assert.match(judged, /분류 없음<\/span>.*?>2회</);
  assert.doesNotMatch(judged, /허용 \d|거절 0/);
  assert.ok(view({ saved: -0.002, calls: 3, skipped: 1 }).includes("절감액(추정) -$0.002 · 1건 제외"));
  assert.ok(view({ saved: null, calls: 0, skipped: 2 }).includes("계산 안 함"));
  assert.doesNotMatch(html, /절감액/);
});

test("classifier tab shows denominators, unmeasured scores and Korean names only", () => {
  const render = screen("classifier");
  const data = {
    truncated: false,
    classifier: {
      runs: 16, p50_ms: 233, p95_ms: 521, allowed: 12, rejected: 4,
      capabilities: [{ name: "standings", calls: 4 }, { name: "weather", calls: 0 }],
      course_requests: [{ name: "NONE", calls: 16 }, { name: "NEW", calls: 0 }, { name: "EDIT", calls: 0 }],
      borderline: [{ trace_id: "t1", question: "잠실 주차 돼?", judgments: [{ name: "parking_transport", score: 0.57, chosen: true }, { name: "guard", score: 0.45, chosen: false }] }],
    },
    scores: null, gold_questions: 59,
  };
  const html = render("ClassifierPanel", { data, from: "2026-12-17", to: "2026-12-23" });
  const text = html.replace(/<[^>]+>/g, " ");
  for (const token of ["아직 측정 안 함 · 정답 문항 59개", "기록 안 됨", "12/16", "4/16", "16/16", "주차·교통 0.57 · 고름", "답변 허용 0.45 · 거절", "안 나온 종류 1개"]) {
    assert.ok(text.includes(token), token);
  }
  assert.doesNotMatch(text, /[a-z]+_[a-z]+|supervisor|NON_PASS/);
  assert.match(html, /href="\/admin\/llmops\?tab=traces&amp;trace_ids=t1&amp;open=1&amp;from=2026-12-17&amp;to=2026-12-23"/);

  const scores = {
    measured_at: "2026-12-22T16:00:00+00:00", count: 5, errors: 0, total: 59, guard: [5, 5], false_allow: [0, 2], false_deny: [0, 3],
    precision: [4, 5], recall: [4, 4], exact: [4, 5], course: [5, 5],
    wrong: [{ id: "q1", question: "날씨 어때?", capabilities: [["weather"], ["weather", "schedule"]] }],
  };
  const measured = render("ClassifierPanel", { data: { ...data, scores }, from: "2026-12-17", to: "2026-12-23" });
  for (const token of ["12월 23일", "5/59문항", ">5/5<", "거절해야 할 질문 2/2 · 잘못 거절 0/3", "과다 선택 1 · 누락 0", "오답 1개", "날씨 → 날씨, 경기 일정"]) assert.ok(measured.includes(token), token);
  // 만점인 줄은 주황이 없고, 못 맞힌 줄만 주황 글자와 조각이 남는다.
  assert.match(measured, /class="warnText">4\/5</);
  assert.equal(measured.match(/barMiss/g).length, 1);
  const leaked = render("ClassifierPanel", { data: { ...data, scores: { ...scores, false_allow: [1, 2] } }, from: "2026-12-17", to: "2026-12-23" });
  assert.match(leaked, /거절해야 할 질문 1\/2 ·/);
});

const emptyOverview = { traces: 1, llm_calls: 1, input_tokens: 10, output_tokens: 0, total_tokens: 10, cache_tokens: 2, cache_creation_tokens: 0, cache_ratio: 0.2,
  cost: 0.01, latency_p50_ms: 100, latency_p95_ms: 200, errors: 0, models: [], jev_reject_rate: null, jev_total: 0, jev_rejected: 0, jev_capabilities: [],
  thumbs_up: 0, thumbs_down: 0, review_queue_pending: 0, truncated: false, langfuse_url: "#" };

test("the trend unit follows the period length, not the points that arrived", () => {
  const render = screen("overview");
  // 자정 직후의 "오늘"은 0시 자료만 있다.
  const data = { ...emptyOverview, series: [{ t: "2026-12-23T00:00:00+09:00", traces: 1, cost: 0, tokens: 0, errors: 0 }] };
  const view = from => render("OverviewPanel", { data, from, to: "2026-12-23" });
  assert.match(view("2026-12-23"), /시간대별 추이/);
  assert.match(view("2026-12-22"), /시간대별 추이/);
  assert.match(view("2026-12-21"), /날짜별 추이/);
});

test("tab links carry the chosen period and nothing else", async () => {
  const nav = await mount("app/admin/llmops/layout", { url: "/admin/llmops?tab=agents&from=2026-11-01&to=2026-11-30&feedback=down", props: { children: null } }).dive("LlmopsNav");
  const hrefs = nav.all().filter(node => node.type === "a").map(node => node.props.href);
  assert.equal(hrefs.length, 8);
  for (const href of hrefs) assert.match(href, /from=2026-11-01&to=2026-11-30$/);
  assert.ok(hrefs.includes("/admin/llmops?tab=traces&from=2026-11-01&to=2026-11-30"));
  assert.ok(hrefs.includes("/admin/llmops/ops?from=2026-11-01&to=2026-11-30"));
  assert.doesNotMatch(hrefs.join(), /feedback/);
});

test("sections counted from a capped sample say so", () => {
  const render = screen("overview");
  const stat = { calls: 1, cost: 0.1, p50_latency_ms: 1, p95_latency_ms: 2 };
  const data = { ...emptyOverview, truncated: true, jev_total: 2, jev_rejected: 1, jev_reject_rate: 0.5, jev_capabilities: [{ name: "standings", calls: 1, rejected: 0 }],
    agents: [{ name: "supervisor", ...stat }], tools: [{ name: "get_weather", ...stat }] };
  const view = truncated => render("OverviewPanel", { data: { ...data, truncated }, from: "2026-12-17", to: "2026-12-23" });
  // 보통 응답 시간·답변 거절 숫자 칸, 에이전트별 비용, 도구별 사용, 질문 종류
  assert.equal(view(true).match(/최근 기록 기준/g).length, 5);
  assert.doesNotMatch(view(false), /최근 기록 기준/);
  // 판정값 없는 질문을 가려낼 수 없어 "허용"이 아니라 "거절 제외"로 적는다.
  assert.match(view(false), /거절 제외/);
  assert.doesNotMatch(view(false), /허용/);
});

test("agent daily chart leaves days without records empty when the sample was cut", () => {
  const render = screen("agents");
  const agent = { name: "supervisor", calls: 1, cost: 0.5, p50_latency_ms: 1, error_rate: 0, cache_ratio: null, tools: [], recent: [],
    days: [{ date: "2026-12-23", calls: 1, cost: 0.5 }] };
  const view = truncated => render("AgentsPanel", { data: { truncated, agents: [agent] }, from: "2026-12-21", to: "2026-12-23", picked: "", onPick: () => {} });
  assert.equal(view(true).match(/<td>—<\/td>/g).length, 2);
  assert.equal(view(false).match(/<td>\$0<\/td>/g).length, 2);
});

test("the wrong-answer table draws only columns that have a value", () => {
  const render = screen("classifier");
  const classifier = { runs: 1, p50_ms: 1, p95_ms: 1, allowed: 1, rejected: 0, capabilities: [], course_requests: [], borderline: [] };
  const scores = { measured_at: "2026-12-22T16:00:00+00:00", count: 1, errors: 0, total: 1, guard: [1, 1], false_allow: [0, 0], false_deny: [0, 1],
    precision: [0, 1], recall: [0, 1], exact: [0, 1], course: [1, 1], wrong: [{ id: "q1", question: "날씨 어때?", capabilities: [["weather"], []] }] };
  const html = render("ClassifierPanel", { data: { truncated: false, classifier, scores, gold_questions: 1 }, from: "2026-12-17", to: "2026-12-23" });
  assert.match(html, /질문 종류\(정답/);
  assert.doesNotMatch(html, /허용·거절\(정답|코스 요청\(정답/);
});

const traceRow = (id, extra) => ({ trace_id: id, start_time: "2026-12-22T05:00:00Z", question: `질문 ${id}`, latency_ms: 100, cost: 0, jev_allowed: true, error: false, feedback: null, ...extra });
const listPage = (rows, next_cursor = null) => ({ results: rows, next_cursor, truncated: false, facets: {} });
const isList = path => path.startsWith("/api/admin/llmops/traces/?");
const detailId = path => /traces\/([^/?]+)\/$/.exec(path)?.[1];
const board = (server, url = "/admin/llmops?tab=traces") => mount("app/admin/llmops/dashboard", { url, server }).dive("LlmopsAdminPage");
const panel = screen => screen.find(node => node.type?.name === "TracePanel");
const openRow = (screen, id) => screen.click(screen.find(node => node.type === "button" && node.props["aria-labelledby"] === `q-${id}`));
const listCalls = screen => screen.calls.filter(call => isList(call.path));
const status = screen => text(screen.find(node => node.props.role === "status"));
const field = (screen, label, tag) => within(screen.find(node => node.type === "label" && text(node).startsWith(label)), node => node.type === tag);

test("a failed next conversation shows the error and retry, never the previous one", async () => {
  let fail = true;
  const screen = await board((method, path) => isList(path) ? listPage([traceRow("t1"), traceRow("t2")])
    : detailId(path) === "t2" && fail ? Promise.reject(new ApiError("해당 trace를 찾지 못했습니다.", 404)) : { trace_id: detailId(path) });
  await openRow(screen, "t1");
  await screen.act(() => panel(screen).props.onNext());
  assert.equal(panel(screen), undefined);
  assert.match(screen.text(), /해당 trace를 찾지 못했습니다\./);
  fail = false;
  await screen.click("다시 시도");
  assert.equal(panel(screen).props.detail.trace_id, "t2");
  assert.doesNotMatch(screen.text(), /찾지 못했습니다/);
});

test("closing while a conversation loads ends the loading state", async () => {
  const slow = deferred();
  const screen = await board((method, path) => isList(path) ? listPage([traceRow("t1")], "20") : slow.promise);
  await openRow(screen, "t1");
  assert.equal(status(screen), "불러오는 중…");
  await screen.press("Escape");
  assert.equal(status(screen), "");
  assert.equal(screen.button("더 보기").props["aria-disabled"], false);
});

test("더 보기 stays focusable and drops a reply that arrives after the filters changed", async () => {
  const late = deferred();
  const screen = await board((method, path) => !isList(path) ? {} : path.includes("cursor=") ? late.promise
    : path.includes("feedback=down") ? listPage([traceRow("down")]) : listPage([traceRow("t1")], "20"));
  await screen.click("더 보기");
  const more = screen.button("더 보기");
  assert.equal(more.props.disabled, undefined);
  assert.equal(more.props["aria-disabled"], true);
  await screen.click("더 보기");
  assert.equal(listCalls(screen).filter(call => call.path.includes("cursor=")).length, 1);
  await screen.change(field(screen, "평가", "select"), "down");
  await screen.act(() => late.resolve(listPage([traceRow("old")], "40")));
  assert.match(screen.text(), /질문 down/);
  assert.doesNotMatch(screen.text(), /질문 old/);
  assert.equal(screen.button("더 보기"), undefined);
});

test("더 보기 of the error log drops a reply for another period", async () => {
  const late = deferred();
  const log = id => ({ id, trace_id: id, name: "model", level: "ERROR", status_message: null, start_time: "2026-12-22T05:00:00Z", langfuse_url: "#" });
  const screen = await board((method, path) => path.includes("cursor=") ? late.promise : { results: [log(path.includes("level=ERROR") ? "new" : "first")], next_cursor: "20", truncated: false }, "/admin/llmops?tab=logs");
  await screen.click("더 보기");
  await screen.change(field(screen, "구분", "select"), "ERROR");
  await screen.act(() => late.resolve({ results: [log("old")], next_cursor: null, truncated: false }));
  const table = text(screen.find(node => node.type?.name === "Table"));
  assert.match(table, /new/);
  assert.doesNotMatch(table, /old/);
});

test("filter fields only reload when the value changes", async () => {
  const screen = await board(() => listPage([traceRow("t1")]));
  const session = () => field(screen, "세션", "input");
  await screen.fire(session(), "onBlur", { target: { value: "" } });
  await screen.fire(session(), "onKeyDown", { key: "Enter", currentTarget: { value: "" } });
  assert.equal(listCalls(screen).length, 1);
  await screen.fire(session(), "onBlur", { target: { value: "s1" } });
  assert.equal(listCalls(screen).length, 2);
  await screen.fire(session(), "onBlur", { target: { value: "s1" } });
  assert.equal(listCalls(screen).length, 2);
});

test("a filter cleared before the address catches up stays cleared", async () => {
  const screen = await board(() => listPage([traceRow("t1")]));
  // 주소가 바뀌기 전 렌더의 입력칸.
  const stale = field(screen, "세션", "input");
  await screen.change(stale, "s1");
  await screen.flushTimers();
  assert.match(screen.url, /session=s1/);
  await screen.change(stale, "");
  await screen.flushTimers();
  assert.doesNotMatch(screen.url, /session=/);
  // 타이머가 돌기 전에 칸을 벗어나도 같다.
  await screen.change(stale, "s2");
  await screen.flushTimers();
  await screen.change(stale, "");
  await screen.fire(stale, "onBlur", { target: { value: "" } });
  await screen.flushTimers();
  assert.doesNotMatch(screen.url, /session=/);
});

test("changing filters or closing the conversation removes open=1 from the address", async () => {
  const screen = await board((method, path) => isList(path) ? listPage([traceRow("t1")]) : { trace_id: "t1" }, "/admin/llmops?tab=traces&trace_ids=t1&open=1");
  assert.equal(panel(screen).props.detail.trace_id, "t1");
  const before = listCalls(screen).length;
  await screen.act(() => panel(screen).props.onClose());
  assert.doesNotMatch(screen.url, /open=/);
  assert.equal(listCalls(screen).length, before);
  assert.equal(panel(screen), undefined);
  for (const change of [board_ => board_.change(field(board_, "평가", "select"), "down"), board_ => board_.click("필터 지우기")]) {
    const again = await board((method, path) => isList(path) ? listPage([traceRow("t1"), traceRow("t2")]) : {}, "/admin/llmops?tab=traces&trace_ids=t1&open=1&error=true");
    await change(again);
    assert.doesNotMatch(again.url, /open=/);
  }
});

test("question search sits with the main filters, waits for Hangul composition, and is cleared and saved like the others", async () => {
  const screen = await board(() => listPage([traceRow("t1")]));
  const box = () => field(screen, "질문 검색", "input");
  const q = url => new URL(url, "http://test").searchParams.get("q");
  assert.equal(box().props.type, "search");
  assert.equal(within(screen.find(node => node.type === "details"), node => node.props.type === "search"), undefined);
  // 한글 조합 중 Enter는 확정하지 않는다.
  await screen.fire(box(), "onKeyDown", { key: "Enter", nativeEvent: { isComposing: true }, currentTarget: { value: "순" } });
  assert.equal(q(screen.url), null);
  await screen.fire(box(), "onKeyDown", { key: "Enter", nativeEvent: { isComposing: false }, currentTarget: { value: "순위" } });
  assert.equal(q(listCalls(screen).at(-1).path), "순위");
  await screen.change(box(), "lg");
  await screen.flushTimers();
  assert.equal(q(screen.url), "lg");
  assert.ok(screen.button("필터 (1)"));
  await screen.change(field(screen, "보기 이름", "input"), "팀");
  await screen.click("보기 저장");
  await screen.click("필터 지우기");
  assert.equal(q(screen.url), null);
  assert.equal(box().props.value, "");
  await screen.change(field(screen, "저장된 보기", "select"), "팀");
  assert.equal(q(screen.url), "lg");
  assert.equal(box().props.value, "lg");
});

test("one user's conversations are filtered by the address only, latency in seconds", async () => {
  const screen = await board(() => listPage([traceRow("t1")]), "/admin/llmops?tab=traces&user=member%3Aa1b2c3d4e5f6&min_latency=1500");
  assert.doesNotMatch(screen.text(), /사용자 해시|a1b2c3d4e5f6/);
  assert.equal(field(screen, "최소 응답 시간(초)", "input").props.value, "1.5");
  await screen.click("사용자 a1b2c3 ×");
  assert.doesNotMatch(screen.url, /user=/);
  await screen.fire(field(screen, "최소 응답 시간(초)", "input"), "onBlur", { target: { value: "2.25" } });
  assert.match(screen.url, /min_latency=2250/);
  assert.match(listCalls(screen).at(-1).path, /min_latency=2250/);
});

test("the conversation detail links to the same user's conversations", () => {
  const render = screen("traces");
  const detail = { trace_id: "t1", question: "q", latency_ms: 1, tokens: 0, cost: 0, cache_tokens: 0, langfuse_url: "#", scores: [], tree: [], user_id: "member:a1b2c3d4e5f6" };
  const html = render("TracePanel", { detail, range: "from=2026-12-17&to=2026-12-23", onQueue: () => {}, onClose: () => {} });
  assert.match(html, /사용자 a1b2c3 <a href="\/admin\/llmops\?tab=traces&amp;user=member%3Aa1b2c3d4e5f6&amp;from=2026-12-17&amp;to=2026-12-23">이 사용자의 대화<\/a>/);
  const own = render("TracePanel", { detail, filteredUser: detail.user_id, onQueue: () => {}, onClose: () => {} });
  assert.match(own, /사용자 a1b2c3/);
  assert.doesNotMatch(own, /이 사용자의 대화/);
});

test("the list tells the detail which user it is filtered by", async () => {
  const screen = await board((method, path) => isList(path) ? listPage([traceRow("t1")]) : { trace_id: "t1" }, "/admin/llmops?tab=traces&user=member%3Aa1b2");
  await openRow(screen, "t1");
  assert.equal(panel(screen).props.filteredUser, "member:a1b2");
});

test("adding an already queued conversation says so", async () => {
  const screen = await board((method, path) => method === "POST" ? { queued: true, added: false } : isList(path) ? listPage([traceRow("t1")]) : { trace_id: "t1" });
  await openRow(screen, "t1");
  await screen.act(() => panel(screen).props.onQueue("t1"));
  assert.equal(status(screen), "이미 검수 목록에 있어요.");
});

test("the list shows only masked or suspect personal data, and error rows open the conversation here", async () => {
  const screen = await board(() => listPage([traceRow("t1", { pii_status: "없음" }), traceRow("t2", { pii_status: "가림" }), traceRow("t3", { pii_status: "확인 필요" })]));
  assert.match(screen.text(), /개인정보 가림.*개인정보 확인 필요/);
  assert.doesNotMatch(screen.text(), /개인정보 없음/);
  const logs = await board(() => ({ results: [{ id: "o1", trace_id: "abc", name: "model", level: "ERROR", status_message: null, start_time: "2026-12-22T05:00:00Z", langfuse_url: "https://langfuse.example" }], next_cursor: null, truncated: false }), "/admin/llmops?tab=logs&from=2026-12-01&to=2026-12-02");
  assert.equal(logs.find(node => node.type === "a").props.href, "/admin/llmops?tab=traces&trace_ids=abc&open=1&from=2026-12-01&to=2026-12-02");
});

test("a linked conversation outside the period opens on its own day", async () => {
  const screen = await board((method, path) => {
    if (!isList(path)) return { trace_id: "old", start_time: "2026-10-01T05:00:00+00:00" };
    return path.includes("from=2026-10-01") ? listPage([traceRow("old")]) : listPage([]);
  }, "/admin/llmops?tab=traces&trace_ids=old&open=1");
  assert.equal(screen.url, "/admin/llmops?tab=traces&trace_ids=old&open=1&from=2026-10-01&to=2026-10-01");
  assert.equal(panel(screen).props.detail.trace_id, "old");
});

test("changing the period drops open=1 instead of jumping back to the linked conversation's day", async () => {
  const screen = await board((method, path) => !isList(path) ? { trace_id: "t1", start_time: "2026-12-22T05:00:00Z" }
    : listPage(path.includes("from=2026-12-01") ? [] : [traceRow("t1")]), "/admin/llmops?tab=traces&trace_ids=t1&open=1");
  await screen.act(() => screen.find(node => node.type?.name === "PeriodControls").props.onChange({ from: "2026-12-01", to: "2026-12-02" }));
  assert.doesNotMatch(screen.url, /open=/);
  assert.match(screen.url, /from=2026-12-01&to=2026-12-02/);
});

test("closing while the linked conversation loads keeps it closed, without reading the list again", async () => {
  const late = deferred();
  const screen = await board((method, path) => isList(path) ? late.promise : { trace_id: "t1" }, "/admin/llmops?tab=traces&trace_ids=t1&open=1");
  await screen.press("Escape");
  await screen.act(() => late.resolve(listPage([traceRow("t1")])));
  assert.equal(panel(screen), undefined);
  assert.doesNotMatch(screen.url, /open=/);
  assert.equal(listCalls(screen).length, 1);
});

test("closing while the linked conversation's day is looked up moves there without opening it", async () => {
  const late = deferred();
  const screen = await board((method, path) => !isList(path) ? late.promise : listPage(path.includes("from=2026-10-01") ? [traceRow("old")] : []),
    "/admin/llmops?tab=traces&trace_ids=old&open=1");
  await screen.press("Escape");
  await screen.act(() => late.resolve({ trace_id: "old", start_time: "2026-10-01T05:00:00+00:00" }));
  assert.equal(screen.url, "/admin/llmops?tab=traces&trace_ids=old&from=2026-10-01&to=2026-10-01");
  assert.equal(panel(screen), undefined);
});

const step = (name, level, children = []) => ({ id: String(name), type: "SPAN", name, level, children, input: `${name} 입력`, output: "out",
  start_time: "2026-12-22T00:00:00Z", end_time: "2026-12-22T00:00:01Z", latency_ms: 1, cost: 0, input_tokens: 0, output_tokens: 0, cache_tokens: 0 });
const traceDetail = tree => ({ trace_id: "t1", question: "q", latency_ms: 1, tokens: 0, cost: 0, cache_tokens: 0, langfuse_url: "#", scores: [], tree });
const openPanel = tree => mount("app/admin/llmops/traces", { component: "TracePanel", props: { detail: traceDetail(tree), onQueue() {}, onClose() {} } }).mount();

test("failed steps are marked in the tree and timeline, and on a folded step that hides one", async () => {
  const view = await openPanel([step("LangGraph", "DEFAULT", [step("get_weather", "ERROR")])]);
  const shown = () => expand(view.tree, ["Tree", "Timeline", "ErrorMark"]);
  const marked = () => every(shown(), node => node.props.className === "pick" || node.props.className === "tlabel")
    .filter(node => every(node, chip => chip.props.className === "chip" && text(chip) === "오류").length)
    .map(node => text(within(node, item => item.props.className === "nodeName")));
  assert.deepEqual(marked(), ["날씨 조회"]);
  await view.act(() => within(shown(), node => node.props.className === "fold").props.onClick());
  assert.deepEqual(marked(), ["전체 흐름"]);
  await view.click("타임라인");
  assert.deepEqual(marked(), ["날씨 조회"]);
});

test("the log view folds each step and builds only the opened one", async () => {
  const view = await openPanel([step("LangGraph", "DEFAULT", [step("get_weather", "DEFAULT")])]);
  await view.click("로그");
  const folds = every(view.tree, node => node.type?.name === "Lazy");
  assert.equal(folds.length, 2);
  // 실제 Lazy 둘을 한 화면에 펼치고, 어느 쪽 내용을 만들었는지 적는다.
  const built = new Set();
  await view.dive({ type: () => ({ type: "div", props: { children: folds.map((fold, index) => fold.type({ ...fold.props, children: () => { built.add(index); return fold.props.children(); } })) } }), props: {} });
  assert.deepEqual([...built], []);
  assert.doesNotMatch(view.text(), /입력/);
  const [, child] = every(view.tree, node => node.type === "details");
  await view.fire(child, "onToggle", { currentTarget: { open: true } });
  assert.deepEqual([...built], [1]);
  assert.match(view.text(), /get_weather 입력/);
  assert.doesNotMatch(view.text(), /LangGraph 입력/);
});

test("steps without a name do not break the detail", () => {
  const render = screen("traces");
  const html = render("TracePanel", { detail: traceDetail([step(null, "DEFAULT", [step(null, "ERROR")])]), onQueue: () => {}, onClose: () => {} });
  assert.match(html, /이름 없음/);
});
