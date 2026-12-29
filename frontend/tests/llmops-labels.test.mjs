import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { test } from "node:test";
import ts from "typescript";

const source = readFileSync(new URL("../lib/tool-labels.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
const labels = {};
new Function("exports", compiled)(labels);

test("admin labels translate code names and keep unknown names as they are", () => {
  assert.equal(labels.toolLabel("get_games"), "경기 일정 조회");
  assert.equal(labels.toolLabel("new_tool"), "new_tool");
  assert.equal(labels.toolLabel("supervisor"), "총괄 에이전트");
  // 에이전트는 어느 화면에서나 프롬프트 목록과 같은 이름이다.
  assert.equal(labels.toolLabel("ask_baseball"), "야구 정보 에이전트");
  // 상위 실행을 찾지 못한 모델 호출은 서버가 unknown 으로 준다.
  assert.equal(labels.toolLabel("unknown"), "알 수 없음");
  assert.equal(labels.nodeLabel(null), "이름 없음");
  assert.equal(labels.nodeLabel(undefined, "GENERATION"), "모델 호출");
  assert.equal(labels.TOOL_LABELS.present_planning_questions, "확인 질문");
  assert.equal(labels.toolLabel("ask_travel_research"), "여행 정보 에이전트");
  assert.equal(labels.nodeLabel("ask_course", "TOOL"), "코스 에이전트");
  assert.equal(labels.capabilityLabel("carry_in"), "반입 물품");
  assert.equal(labels.capabilityLabel("(없음)"), "분류 없음");
  assert.equal(labels.typeLabel("generation"), "모델 호출");
  assert.equal(labels.levelLabel("ERROR"), "오류");
  assert.equal(labels.ruleLabel("jev_reject"), "답변 거절");
  assert.equal(labels.nodeLabel("ModelCallLimitMiddleware.before_model", "CHAIN"), "내부 단계");
  assert.equal(labels.nodeLabel("ChatOpenAI", "GENERATION"), "모델 호출");
  assert.equal(labels.nodeLabel("jev_decision", "EVENT"), "답변 여부 판정");
  assert.equal(labels.nodeLabel("some_step", "CHAIN"), "some_step");
  // 채팅이 쓰던 기존 문구는 그대로다.
  assert.equal(labels.TOOL_LABELS.ask_baseball, "야구 정보 확인");
  assert.equal(labels.TOOL_LABELS.search_documents_tool, "규칙·안내 문서 검색");
});

test("every JEV pick reason the backend stores has a Korean label", () => {
  const python = readFileSync(new URL("../../backend/llm/service/llmops_jev_pick.py", import.meta.url), "utf8");
  const names = [...python.matchAll(/^    "([a-z_]+)":/gm)].map(match => match[1]);
  assert.deepEqual(names, ["missing_info", "missing_capability", "unanswered"]);
  for (const name of names) assert.notEqual(labels.jevReasonLabel(name), name, name);
  assert.equal(labels.ruleLabel("jev_pick"), "JEV 선별");
});

test("every kbo/* prompt name the backend uses has a Korean agent and title", () => {
  const backend = new URL("../../backend/llm/", import.meta.url);
  const names = new Set(readdirSync(backend, { recursive: true })
    .filter(path => path.endsWith(".py") && !/(^|\/)tests\//.test(path))
    .flatMap(path => [...readFileSync(new URL(path, backend), "utf8").matchAll(/["'](kbo\/[A-Za-z0-9._\/-]+)["']/g)].map(match => match[1]))
    .filter(name => !/^kbo\/(team\/|schedule|athlete\/)/.test(name)));
  assert.ok(names.size > 20);
  assert.deepEqual([...names].filter(name => !labels.PROMPT_LABELS[name]), []);
  assert.equal(labels.promptLabel("kbo/main"), "총괄 에이전트 · 기본 역할");
  assert.equal(labels.promptLabel("kbo/new"), "kbo/new");
  assert.equal(labels.releaseLabel("production"), "사용 중");
  assert.equal(labels.releaseLabel("custom"), "custom");
});
