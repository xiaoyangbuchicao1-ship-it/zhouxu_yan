import test from "node:test";
import assert from "node:assert/strict";
import { validateToolUsage } from "../src/features/admin/api/admin-tool-usage-types.ts";
import { formatToolMs, formatErrorCodes, toolUsagePath } from "../src/features/admin/lib/tool-usage-format.ts";

const totals = { calls: 3, ok: 1, partial: 0, empty: 1, error: 1, avg_ms: 120, max_ms: 300 };
const sample = {
  conversation_id: "c1",
  totals,
  runs: [
    {
      run_id: "r1", status: "succeeded", mode: "work", recorded: true, totals,
      tools: [{ tool: "web_search", source: "web", ...totals, error_codes: { upstream_timeout: 1 } }],
      skills: [{ skill_id: "csl-law-paper-generator", reads: 2, activated: true }],
    },
    {
      run_id: "r2", status: "failed", mode: "chat", recorded: false,
      totals: { calls: 0, ok: 0, partial: 0, empty: 0, error: 0, avg_ms: null, max_ms: null },
      tools: [], skills: [],
    },
  ],
};

test("validateToolUsage accepts the endpoint shape", () => {
  assert.equal(validateToolUsage(sample).runs.length, 2);
});

test("validateToolUsage rejects malformed payloads instead of defaulting", () => {
  assert.throws(() => validateToolUsage({ ...sample, runs: "x" }));
  assert.throws(() => validateToolUsage({ ...sample, runs: [{ run_id: "r1" }] }));
  assert.throws(() => validateToolUsage(null));
});

test("missing timings read as 未记录, never 0", () => {
  assert.equal(formatToolMs(null), "未记录");
  assert.equal(formatToolMs(120), "120 ms");
  assert.equal(formatToolMs(2500), "2.5 s");
  assert.equal(formatErrorCodes({}), "-");
  assert.equal(formatErrorCodes({ a: 2, b: 1 }), "a ×2、b ×1");
});

test("toolUsagePath encodes ids", () => {
  assert.equal(toolUsagePath("a/b", "c d"), "/admin/accounts/a%2Fb/conversations/c%20d/tool-usage");
});
