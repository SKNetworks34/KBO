import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import ts from "typescript";

const read = path => readFileSync(new URL(path, import.meta.url), "utf8");

test("prompt admin sources keep promote warning, traces link, and label-only patch", () => {
  const detail = read("../app/admin/llmops/prompts/detail/page.tsx");
  const list = read("../app/admin/llmops/prompts/page.tsx");
  const play = read("../app/admin/llmops/prompts/playground.tsx");
  assert.match(detail, /EVALUATION_CRITERIA\.md/);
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
  const fn = new Function("exports", compiled.replace("export function", "function") + "\nexports.lineDiff = lineDiff;");
  fn(mod.exports);
  const lines = mod.exports.lineDiff("a\nb", "a\nc");
  assert.equal(lines[0].op, "equal");
  assert.ok(lines.some(line => line.op === "delete" && line.left === "b"));
  assert.ok(lines.some(line => line.op === "insert" && line.right === "c"));
});
