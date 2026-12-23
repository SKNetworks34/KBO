import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import ts from "typescript";
import { ApiError, deferred, expand, screen, text, within, every } from "./fixtures/llmops-screen.mjs";

const read = path => readFileSync(new URL(path, import.meta.url), "utf8");

test("prompt admin sources keep promote warning, traces link, and label-only patch", () => {
  const detail = read("../app/admin/llmops/prompts/detail/page.tsx");
  const list = read("../app/admin/llmops/prompts/page.tsx");
  const play = read("../app/admin/llmops/prompts/playground.tsx");
  assert.match(detail, /적용하면 챗봇 답변이 바뀝니다\. 평가 결과를 먼저 확인하세요\./);
  assert.doesNotMatch(detail, /EVALUATION_CRITERIA/);
  assert.match(detail, /\/admin\/llmops\?tab=traces&prompt=/);
  assert.match(detail, /labels: \[preview\.label\]/);
  assert.match(detail, /version: preview\.target_version/);
  assert.match(detail, /previewSeq/);
  assert.match(detail, /"POST"/);
  assert.match(detail, /이 버전으로 되돌리기/);
  assert.match(list, /trace.*obs|Playground trace/);
  // 꺼짐은 한 줄로만 알리고 서버 변수 이름은 문서에 둔다.
  assert.match(play, /프롬프트 시험이 꺼져 있어요/);
  assert.doesNotMatch(play, /LLMOPS_/);
  assert.match(read("../../docs/LLMOPS.md"), /LLMOPS_PLAYGROUND_ENABLED/);
  assert.match(play, /compare_version/);
  assert.match(play, /canRun/);
  assert.match(play, /prompts\/item\/\?name=/);
});

test("prompt screens drop controls that cannot do anything", () => {
  const detail = read("../app/admin/llmops/prompts/detail/page.tsx");
  const list = read("../app/admin/llmops/prompts/page.tsx");
  const play = read("../app/admin/llmops/prompts/playground.tsx");
  // 사용 중 버전의 '사용 중으로 적용', 버전 1개의 비교, 꺼진 시험의 실행 양식은 그리지 않는다.
  assert.match(detail, /!current\.labels\.includes\("production"\) && <button[\s\S]{0,80}openPromote\("production"\)[^\n]*사용 중으로 적용/);
  assert.match(detail, /data\.versions\.length > 1 && <div[\s\S]*?이전 버전[\s\S]*?새 버전/);
  assert.match(play, /config\?\.enabled && <>\s*<div className=\{styles\.filters\}>[\s\S]*1회 실행/);
  assert.match(play, /list\.length > 1 && <label>비교 버전/);
  // 목록은 에이전트 소제목으로 묶고, 호출이 없으면 0 네 칸 대신 "사용 없음", 통계 기간을 적는다.
  assert.match(list, /<th colSpan=\{8\} scope="rowgroup">/);
  assert.match(list, /version\.calls \? [\s\S]*<td colSpan=\{4\}[^>]*>사용 없음<\/td>/);
  assert.match(list, /통계 기간 최근/);
});

test("lineDiff marks inserted and deleted prompt lines", () => {
  const source = read("../app/admin/llmops/prompts/diff.ts");
  const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
  const mod = { exports: {} };
  const fn = new Function("exports", compiled.replaceAll("export function", "function") + "\nexports.lineDiff = lineDiff; exports.foldLines = foldLines;");
  fn(mod.exports);
  const lines = mod.exports.lineDiff("a\nb", "a\nc");
  assert.equal(lines[0].op, "equal");
  assert.ok(lines.some(line => line.op === "delete" && line.left === "b"));
  assert.ok(lines.some(line => line.op === "insert" && line.right === "c"));
  // 바뀐 줄 앞뒤 두 줄만 남기고 같은 줄 구간은 접는다. 한 줄짜리는 그대로 둔다.
  const long = mod.exports.foldLines(mod.exports.lineDiff("1\n2\n3\n4\n5\n6\n7\n8\nx", "1\n2\n3\n4\n5\n6\n7\n8\ny"));
  assert.deepEqual(long.map(row => Array.isArray(row) ? row.length : row.op), [6, "equal", "equal", "delete", "insert"]);
  const short = mod.exports.foldLines(mod.exports.lineDiff("1\n2\n3\nx", "1\n2\n3\ny"));
  assert.equal(short.some(Array.isArray), false);
});

const version = (n, extra) => ({ version: n, labels: [], updated_at: "2026-12-20T00:00:00Z", commit_message: "", prompt: `v${n} 첫 줄\n둘째 줄`, variables: [], calls: 0, avg_latency_ms: null, cost: 0, thumbs_down: 0, ...extra });
async function openDetail({ versions = [version(3), version(2, { labels: ["production"] }), version(1)], production_version = 2, post = () => ({}) } = {}) {
  const state = { versions, production_version };
  const view = await screen("app/admin/llmops/prompts/detail/page", { url: "/admin/llmops/prompts/detail?name=kbo%2Fclub", server: (method, path, body) =>
    method === "POST" ? post(path, body, state) : path.includes("/preview/") ? { current_version: 2, target_version: Number(/version=(\d+)/.exec(path)[1]), label: "production", current_prompt: "a", target_prompt: "b", warning: "" }
      : { name: "kbo/club", production_version: state.production_version, versions: state.versions } }).dive("DetailPage");
  view.confirm = answer => { window.confirm = () => answer; };
  return view;
}
const area = view => view.find(node => node.type === "textarea");
const picker = (view, n) => view.find(node => node.type === "button" && text(node).trim().startsWith(`v${n} `));

test("edits survive the compare view and are not dropped without asking", async () => {
  const view = await openDetail();
  await view.click("편집");
  assert.equal(view.button("편집"), undefined);
  await view.change(area(view), "고친 글");
  await view.click("저장 전 변경 비교");
  await view.click("계속 편집");
  assert.equal(area(view).props.value, "고친 글");
  view.confirm(false);
  await view.click("취소");
  await view.click(picker(view, 1));
  assert.equal(area(view).props.value, "고친 글");
  view.confirm(true);
  await view.click(picker(view, 1));
  assert.equal(area(view), undefined);
  assert.equal(picker(view, 1).props["aria-current"], true);
});

test("saving a new version selects it", async () => {
  const view = await openDetail({ post: (path, body, state) => { state.versions = [version(4, { prompt: body.prompt }), ...state.versions]; return { version: 4 }; } });
  await view.click("편집");
  await view.change(area(view), "새 글");
  await view.click("저장 전 변경 비교");
  await view.change(within(view.find(node => node.type === "label" && text(node).startsWith("변경 메모")), node => node.type === "input"), "메모");
  await view.click("새 버전 저장");
  assert.equal(picker(view, 4).props["aria-current"], true);
});

test("the test box moves to the saved version and keeps what was typed", async () => {
  const view = await openDetail({ post: (path, body, state) => { state.versions = [version(4, { prompt: body.prompt }), ...state.versions]; return { version: 4 }; } });
  const playground = () => view.find(node => node.type?.name === "Playground").props;
  const box = await screen("app/admin/llmops/prompts/playground", { component: "Playground", props: playground(),
    server: () => ({ enabled: true, daily_cap_usd: 0, spent_usd: 0, models: ["m"], configured: true }) }).mount();
  const control = (label, type) => within(box.find(node => node.type === "label" && text(node).startsWith(label)), node => node.type === type);
  await box.change(control("입력", "input"), "오늘 경기?");
  await box.change(control("변수", "textarea"), "team=KIA");
  await view.click("편집");
  await view.change(area(view), "새 글");
  await view.click("저장 전 변경 비교");
  await view.change(within(view.find(node => node.type === "label" && text(node).startsWith("변경 메모")), node => node.type === "input"), "메모");
  await view.click("새 버전 저장");
  await box.setProps(playground());
  assert.equal(control("버전", "select").props.value, 4);
  assert.equal(control("입력", "input").props.value, "오늘 경기?");
  assert.equal(control("변수", "textarea").props.value, "team=KIA");
  // 그 뒤 직접 고른 버전은 그대로 둔다.
  await box.change(control("버전", "select"), "1");
  await box.setProps(playground());
  assert.equal(control("버전", "select").props.value, 1);
});

test("계속 편집 and 취소 wait while the new version is being saved", async () => {
  const late = deferred();
  const view = await openDetail({ post: () => late.promise });
  await view.click("편집");
  await view.change(area(view), "새 글");
  await view.click("저장 전 변경 비교");
  await view.change(within(view.find(node => node.type === "label" && text(node).startsWith("변경 메모")), node => node.type === "input"), "메모");
  await view.click("새 버전 저장");
  for (const label of ["계속 편집", "취소"]) {
    assert.equal(view.button(label).props["aria-disabled"], true, label);
    await view.click(label);
  }
  assert.equal(area(view), undefined);
  assert.equal(view.button("편집"), undefined);
  await view.act(() => late.resolve({ version: 4 }));
});

test("one apply button: 되돌리기 below the production version, 적용 otherwise", async () => {
  const view = await openDetail();
  assert.ok(view.button("사용 중으로 적용"));
  assert.equal(view.button("이 버전으로 되돌리기"), undefined);
  await view.click(picker(view, 1));
  assert.ok(view.button("이 버전으로 되돌리기"));
  assert.equal(view.button("사용 중으로 적용"), undefined);
  await view.click(picker(view, 2));
  assert.equal(view.button("사용 중으로 적용") ?? view.button("이 버전으로 되돌리기"), undefined);
});

test("a failed apply says why inside the dialog", async () => {
  const view = await openDetail({ post: () => Promise.reject(new ApiError("적용하지 못했어요.", 500)) });
  await view.click("사용 중으로 적용");
  const dialog = () => view.find(node => node.type === "dialog");
  assert.match(text(dialog()), /적용하면 챗봇 답변이 바뀝니다/);
  assert.match(text(expand(dialog(), ["Diff"])), /- a.*\+ b/);
  await view.click("확정");
  assert.match(text(dialog()), /적용하지 못했어요\./);
  assert.equal(every(view.tree, node => node.props.role === "alert").length, 1);
});
