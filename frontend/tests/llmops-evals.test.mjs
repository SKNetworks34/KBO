import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { ApiError, deferred, screen, within } from "./fixtures/llmops-screen.mjs";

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
  assert.match(page, /disabled=\{busy \|\| !experimentOn \|\| !ready\}/);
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

const row = (id, extra) => ({ id, trace_id: `t-${id}`, locked: false, locked_by_me: false, ...extra });
const queueOf = rows => ({ pending: rows.length, completed: 0, total: rows.length, progress: 0, rules: {}, results: rows });
const itemOf = id => ({ id, trace_id: `t-${id}`, question: `질문 ${id}`, answer: "답", tools: [], latency_ms: 27100, feedback: "down" });
function api({ rows = () => [row("a"), row("b")], review = () => ({ next_id: null }), claim = itemOf, release = () => ({ released: true }), datasets = [], queue = {} } = {}) {
  return (method, path, body) => {
    const match = /\/queue\/([^/]+)\/(review\/)?$/.exec(path);
    if (method === "DELETE" && match) return release(match[1]);
    if (method === "POST" && match) return match[2] ? review(match[1], body) : claim(match[1]);
    if (path.endsWith("/evals/queue/")) return { ...queueOf(rows()), ...queue };
    if (path.endsWith("/evals/datasets/")) return { results: datasets };
    if (path.includes("/evals/experiments/")) return { results: [], enabled: true };
    return { results: [] };
  };
}
const openEvals = options => screen("app/admin/llmops/evals/page", { server: api(options), session: options?.session }).mount();
const posts = view => view.calls.filter(call => call.method === "POST");
const reviews = view => posts(view).filter(call => call.path.endsWith("/review/"));
const memoBox = view => view.find(node => node.type === "textarea");
const lock = () => Promise.reject(new ApiError("검수 잠금이 없거나 만료되었습니다.", 409));
// 검수 영역에 초점이 있을 때 누른 키.
const shortcut = (view, key) => {
  const area = view.find(node => node.props.onKeyDown && node.props.className === "split");
  const nativeEvent = { key, target: { tagName: "SECTION" }, repeat: false, ctrlKey: false, metaKey: false, altKey: false, isComposing: false };
  return view.fire(area, "onKeyDown", { nativeEvent });
};

test("opening the tab and pressing 1·2·3 before 검수 시작 sends no POST", async () => {
  const view = await openEvals();
  for (const key of ["1", "2", "3"]) await view.press(key);
  for (const node of view.all().filter(node => node.props.onKeyDown)) {
    for (const key of ["1", "2", "3"]) await view.fire(node, "onKeyDown", { nativeEvent: { key, target: {} }, key, target: {} });
  }
  assert.deepEqual(posts(view), []);
});

test("1·2·3 work only while the focus is inside the review area", async () => {
  const view = await openEvals();
  await view.click("검수 시작");
  await view.press("1");
  assert.equal(reviews(view).length, 0);
  await shortcut(view, "2");
  assert.deepEqual(reviews(view).map(call => call.body), [{ verdict: "incorrect", memo: "" }]);
});

test("the last verdict can be changed without a lock or moving on", async () => {
  const view = await openEvals({ review: () => ({ next_id: "b" }) });
  await view.click("검수 시작");
  await view.change(memoBox(view), "확인");
  await view.click("2 틀림");
  assert.match(view.text(), /직전: 질문 a → 틀림/);
  await view.click("판정 바꾸기");
  assert.equal(view.button("틀림"), undefined);
  const claims = posts(view).length;
  await view.click("위험");
  assert.deepEqual(posts(view).slice(claims), [{ method: "POST", path: "/api/admin/llmops/evals/queue/a/review/", body: { verdict: "unsafe", memo: "확인", change: true } }]);
  assert.match(view.text(), /직전: 질문 a → 위험/);
  assert.equal(view.button("위험"), undefined);
});

test("an expired lock keeps the memo and offers 다시 잠그기; the memo never reaches another item", async () => {
  let expired = true, first = "a";
  const view = await openEvals({ rows: () => [row(first), row("b")].filter((item, index, list) => list.findIndex(other => other.id === item.id) === index), review: () => expired ? lock() : { next_id: null } });
  await view.click("검수 시작");
  await view.change(memoBox(view), "A 메모");
  await view.click("1 맞음");
  assert.equal(memoBox(view).props.value, "A 메모");
  await view.click("다시 잠그기");
  assert.equal(posts(view).at(-1).path, "/api/admin/llmops/evals/queue/a/");
  assert.equal(memoBox(view).props.value, "A 메모");
  assert.equal(view.button("다시 잠그기"), undefined);
  // 다른 탭에 다녀온 사이 A는 남의 것이 되고 B가 열린다.
  await view.click("데이터셋");
  first = "b"; expired = false;
  await view.click("검수");
  await view.click("검수 시작");
  assert.match(view.text(), /질문 b/);
  assert.equal(memoBox(view).props.value, "");
  await view.click("1 맞음");
  assert.deepEqual(reviews(view).at(-1).body, { verdict: "correct", memo: "" });
});

test("a saved item leaves the screen even when the next one cannot be claimed", async () => {
  const view = await openEvals({ review: () => ({ next_id: "b" }), claim: id => id === "b" ? lock() : itemOf(id) });
  await view.click("검수 시작");
  await view.click("1 맞음");
  assert.doesNotMatch(view.text(), /질문 a[^→]*답/);
  assert.equal(view.button("1 맞음"), undefined);
  assert.equal(view.button("다시 잠그기"), undefined);
});

test("leaving the review tab while saving claims no next item", async () => {
  const late = deferred();
  const view = await openEvals({ review: () => late.promise });
  await view.click("검수 시작");
  await view.click("1 맞음");
  await view.click("데이터셋");
  await view.act(() => late.resolve({ next_id: "b" }));
  assert.equal(posts(view).filter(call => call.path.endsWith("/queue/b/")).length, 0);
});

test("검수 시작 does nothing while a verdict is still saving", async () => {
  const late = deferred();
  const view = await openEvals({ review: () => late.promise });
  await view.click("검수 시작");
  await view.click("1 맞음");
  await view.click("데이터셋");
  await view.click("검수");
  await view.click("검수 시작");
  assert.deepEqual(posts(view).map(call => call.path), ["/api/admin/llmops/evals/queue/a/", "/api/admin/llmops/evals/queue/a/review/"]);
});

test("leaving the review tab right after 검수 시작 claims nothing", async () => {
  const late = deferred(), serve = api();
  let loads = 0;
  const view = await screen("app/admin/llmops/evals/page", { server: (method, path, body) => path.endsWith("/evals/queue/") && ++loads === 2 ? late.promise : serve(method, path, body) }).mount();
  await view.click("검수 시작");
  await view.click("데이터셋");
  await view.act(() => late.resolve(queueOf([row("a")])));
  assert.deepEqual(posts(view), []);
});

test("다시 잠그기 refused with 409 drops the item, reloads the queue and keeps the memo", async () => {
  let taken = false;
  const view = await openEvals({ review: lock, claim: id => taken ? lock() : itemOf(id) });
  const loads = () => view.calls.filter(call => call.path.endsWith("/evals/queue/")).length;
  await view.click("검수 시작");
  await view.change(memoBox(view), "A 메모");
  await view.click("1 맞음");
  taken = true;
  const before = loads();
  await view.click("다시 잠그기");
  assert.equal(view.button("1 맞음"), undefined);
  assert.equal(view.button("다시 잠그기"), undefined);
  assert.equal(loads(), before + 1);
  assert.match(view.text(), /만료되었습니다/);
  taken = false;
  await view.click("검수 시작");
  assert.equal(memoBox(view).props.value, "A 메모");
});

test("items locked by others are not called empty", async () => {
  const view = await openEvals({ rows: () => [row("a", { locked: true })] });
  assert.match(view.text(), /다른 관리자가 검수 중이에요\./);
  assert.doesNotMatch(view.text(), /대기 중인 검수 항목이 없어요/);
});

test("the item shows why it came in and links to the conversation", async () => {
  const view = await openEvals();
  await view.click("검수 시작");
  assert.match(view.text(), /아쉬워요 · 27\.1초/);
  assert.equal(within(view.tree, node => node.type === "a").props.href, "/admin/llmops?tab=traces&trace_ids=t-a&open=1");
});

test("a memo waits in the tab for its own item until that item is saved", async () => {
  const session = new Map();
  // 화면을 새로 만들고 검수를 시작한다(대화를 보러 나갔다 돌아온 것과 같다).
  const start = async rows => { const view = await openEvals({ session, rows }); await view.click("검수 시작"); return view; };
  const first = await start();
  await first.change(memoBox(first), "A 메모");
  assert.equal(memoBox(await start()).props.value, "A 메모");
  // 다른 항목에는 보이지도 저장되지도 않고, 그 항목을 저장해도 A의 메모는 남는다.
  const other = await start(() => [row("b")]);
  assert.equal(memoBox(other).props.value, "");
  await other.click("1 맞음");
  assert.deepEqual(reviews(other).at(-1).body, { verdict: "correct", memo: "" });
  const back = await start();
  assert.equal(memoBox(back).props.value, "A 메모");
  await back.click("1 맞음");
  assert.deepEqual(reviews(back).at(-1).body, { verdict: "correct", memo: "A 메모" });
  assert.equal(memoBox(await start()).props.value, "");
  assert.equal(session.size, 0);
});

test("a broken or unreadable stored memo counts as empty", async () => {
  for (const stored of ["{", "null", '{"id":"a","text":1}', new Error("denied")]) {
    const view = await openEvals({ session: { get: () => { if (stored instanceof Error) throw stored; return stored; } } });
    await view.click("검수 시작");
    assert.equal(memoBox(view).props.value, "");
  }
});

test("experiments cannot run without an answer dataset", async () => {
  const view = await openEvals({ datasets: [{ name: "kbo-user-classifier" }] });
  await view.click("실험");
  assert.match(view.text(), /답변용 데이터셋이 없어요\./);
  assert.equal(view.button("실행").props.disabled, true);
});

const claimed = view => posts(view).filter(call => !call.path.endsWith("/review/")).map(call => call.path.split("/").at(-2));

test("건너뛰기 releases only my lock, saves no verdict and opens the next item without the memo", async () => {
  const view = await openEvals();
  await view.click("검수 시작");
  await view.change(memoBox(view), "A 메모");
  await view.click("건너뛰기");
  assert.deepEqual(view.calls.filter(call => call.method === "DELETE").map(call => call.path), ["/api/admin/llmops/evals/queue/a/"]);
  assert.deepEqual(reviews(view), []);
  assert.deepEqual(claimed(view), ["a", "b"]);
  assert.match(view.text(), /질문 b/);
  assert.equal(memoBox(view).props.value, "");
  await view.click("1 맞음");
  assert.deepEqual(reviews(view).at(-1).body, { verdict: "correct", memo: "" });
});

test("skipped items are not reopened after a verdict; 검수 시작 starts over once only they are left", async () => {
  let ids = ["a", "b", "c"];
  const view = await openEvals({
    rows: () => ids.map(id => row(id)),
    // 서버는 잠금이 풀린 건너뛴 항목을 다음으로 고른다.
    review: id => { ids = ids.filter(other => other !== id); return { next_id: ids[0] ?? null }; },
  });
  await view.click("검수 시작");
  await view.click("건너뛰기");
  await view.click("1 맞음");
  assert.deepEqual(claimed(view), ["a", "b", "c"]);
  await view.click("건너뛰기");
  assert.equal(view.button("1 맞음"), undefined);
  assert.match(view.text(), /열 수 있는 항목은 모두 건너뛰었어요\./);
  assert.deepEqual(claimed(view), ["a", "b", "c"]);
  await view.click("검수 시작");
  assert.deepEqual(claimed(view), ["a", "b", "c", "a"]);
  assert.doesNotMatch(view.text(), /모두 건너뛰었어요/);
});

test("a skip whose lock release fails keeps the item and the memo", async () => {
  const view = await openEvals({ release: () => Promise.reject(new ApiError("서버 오류예요.", 500)) });
  await view.click("검수 시작");
  await view.change(memoBox(view), "A 메모");
  await view.click("건너뛰기");
  assert.match(view.text(), /서버 오류예요\./);
  assert.match(view.text(), /질문 a/);
  assert.equal(memoBox(view).props.value, "A 메모");
  assert.deepEqual(claimed(view), ["a"]);
});

test("skipping blocks a second action, and leaving the review tab meanwhile claims nothing", async () => {
  const late = deferred();
  const view = await openEvals({ release: () => late.promise });
  await view.click("검수 시작");
  await view.click("건너뛰기");
  assert.equal(view.button("건너뛰기").props.disabled, true);
  await shortcut(view, "1");
  assert.deepEqual(reviews(view), []);
  await view.click("데이터셋");
  await view.act(() => late.resolve({ released: true }));
  assert.deepEqual(claimed(view), ["a"]);
});

test("skipping an item whose lock expired clears the relock offer", async () => {
  const view = await openEvals({ review: lock });
  await view.click("검수 시작");
  await view.click("1 맞음");
  assert.ok(view.button("다시 잠그기"));
  await view.click("건너뛰기");
  assert.equal(view.button("다시 잠그기"), undefined);
  assert.match(view.text(), /질문 b/);
  assert.doesNotMatch(view.text(), /만료되었습니다/);
});

const opened = async jev => {
  const view = await openEvals({ claim: id => ({ ...itemOf(id), jev }) });
  await view.click("검수 시작");
  return view;
};

test("a JEV-picked item says why, and a random check is told apart from it", async () => {
  const picked = await opened({ reasons: ["missing_info", "missing_capability", "unanswered"], check: false });
  assert.match(picked.text(), /JEV 선별: 답에서 빠진 내용 · 필요한 기능 미선택 · 답하지 못함/);
  assert.doesNotMatch(picked.text(), /무작위 확인/);
  const check = await opened({ reasons: [], check: true });
  assert.match(check.text(), /무작위 확인 \(JEV 미선택\)/);
  assert.doesNotMatch(check.text(), /JEV 선별/);
  assert.doesNotMatch((await opened(null)).text(), /JEV/);
});

test("the JEV rule is shown with its check share and saved with the other rules", async () => {
  const rules = { error: { enabled: true, sample_rate: 1 }, jev_pick: { enabled: false, sample_rate: 0.1 } };
  const view = await openEvals({ queue: { rules } });
  assert.match(view.text(), /JEV 선별 \(미선택 10% 확인\)/);
  assert.match(view.text(), /오류 100%/);
  const box = view.find(node => node.type === "input" && node.props.type === "checkbox" && !node.props.checked);
  await view.change(box, true);
  assert.deepEqual(posts(view).at(-1), { method: "POST", path: "/api/admin/llmops/evals/rules/", body: { rules: { ...rules, jev_pick: { enabled: true, sample_rate: 0.1 } } } });
});

test("the review tab counts how many random checks found a miss", async () => {
  const view = await openEvals({ queue: { jev_check: { reviewed: 5, missed: 1, truncated: false } } });
  assert.match(view.text(), /무작위 확인 \(최근 30일\): 검수 5건 중 놓침 1건 \(20%\)/);
  assert.match((await openEvals({ queue: { jev_check: { reviewed: 0, missed: 0, truncated: false } } })).text(), /검수 0건 중 놓침 0건(?! \()/);
  assert.doesNotMatch(view.text(), /일부만/);
  const cut = await openEvals({ queue: { jev_check: { reviewed: 5, missed: 1, truncated: true } } });
  assert.match(cut.text(), /일부만 셌어요/);
  assert.doesNotMatch((await openEvals({ queue: { jev_check: null } })).text(), /놓침/);
});

test("다시 잠그기 waits while 건너뛰기 is in flight, so the skipped item is not reopened", async () => {
  const late = deferred();
  const view = await openEvals({ review: lock, release: () => late.promise });
  await view.click("검수 시작");
  await view.click("1 맞음");
  const stale = view.button("다시 잠그기"); // 다시 그리기 전에 들어온 클릭
  await view.click("건너뛰기");
  assert.equal(view.button("다시 잠그기").props.disabled, true);
  await view.fire(stale, "onClick", {});
  await view.act(() => late.resolve({ released: true }));
  assert.deepEqual(claimed(view), ["a", "b"]);
  assert.match(view.text(), /질문 b/);
});

test("다시 잠그기 runs once and holds 건너뛰기 until it answers", async () => {
  const late = deferred();
  let hold = false;
  const view = await openEvals({ review: lock, claim: id => hold ? late.promise : itemOf(id) });
  await view.click("검수 시작");
  await view.click("1 맞음");
  hold = true;
  const relock = view.button("다시 잠그기"), skip = view.button("건너뛰기");
  await view.click(relock);
  assert.equal(view.button("건너뛰기").props.disabled, true);
  await view.fire(relock, "onClick", {});
  await view.fire(skip, "onClick", {});
  assert.deepEqual(claimed(view), ["a", "a"]);
  assert.deepEqual(view.calls.filter(call => call.method === "DELETE"), []);
  await view.act(() => late.resolve(itemOf("a")));
  assert.equal(view.button("건너뛰기").props.disabled, false);
});

test("검수 시작 after a failed next claim does not reopen the skipped item", async () => {
  let down = true;
  const view = await openEvals({ claim: id => id === "b" && down ? Promise.reject(new ApiError("서버 오류예요.", 500)) : itemOf(id) });
  await view.click("검수 시작");
  await view.click("건너뛰기");
  assert.equal(view.button("1 맞음"), undefined);
  down = false;
  await view.click("검수 시작");
  assert.deepEqual(claimed(view), ["a", "b", "b"]);
  assert.match(view.text(), /질문 b/);
});
