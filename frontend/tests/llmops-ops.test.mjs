import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const page = readFileSync(new URL("../app/admin/llmops/ops/page.tsx", import.meta.url), "utf8");

test("ops page covers alert CRUD, history, anomaly chart, and topic links", () => {
  assert.match(page, /\/api\/admin\/llmops\/ops\/rules\//);
  assert.match(page, /action: "delete"/);
  assert.match(page, /\/api\/admin\/llmops\/ops\/alerts\//);
  assert.match(page, /\/api\/admin\/llmops\/ops\/anomalies\//);
  assert.match(page, /\/api\/admin\/llmops\/ops\/topics\//);
  assert.match(page, /cluster\.href/);
  assert.match(page, /\/admin\/llmops\?tab=traces&trace_ids=/);
  assert.match(page, /<BarChart /);
  assert.match(readFileSync(new URL("../app/admin/llmops/ui.tsx", import.meta.url), "utf8"), /role="img"/);
  assert.equal(page.includes("LANGFUSE_SECRET"), false);
});
