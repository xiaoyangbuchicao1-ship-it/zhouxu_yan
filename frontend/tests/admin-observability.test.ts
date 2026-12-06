import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const FRONTEND_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

test("未记录的宏观与微观指标一律格式化为未记录，绝不伪造 0", async () => {
  const {
    formatObsMs,
    formatObsPercent,
    formatObsTokens,
    protocolLabel,
    stopReasonLabel,
  } = await import("../src/features/admin/observability/observabilityFormat.ts");

  assert.equal(formatObsPercent(null), "未记录");
  assert.equal(formatObsPercent(undefined), "未记录");
  assert.equal(formatObsPercent(0.8425), "84.3%");

  assert.equal(formatObsTokens(null), "未记录");
  assert.equal(formatObsTokens(0), "0");
  assert.equal(formatObsTokens(12500), "12.5K");

  assert.equal(formatObsMs(null), "未记录");
  assert.equal(formatObsMs(320), "320ms");
  assert.equal(formatObsMs(2450), "2.45s");

  assert.equal(protocolLabel("openai_responses"), "OpenAI Responses");
  assert.equal(protocolLabel(null), "未记录");
  assert.equal(stopReasonLabel("round_limit"), "触达轮次上限");
});

test("可观测 API 方法正确传递筛选参数并对 runId 编码", async () => {
  const { createAdminApi } = await import("../src/features/admin/api/admin-api.ts");
  const seenUrls: string[] = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = (async (input: string | URL | Request) => {
    seenUrls.push(typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url);
    return new Response(JSON.stringify({ recorded: false, window_days: 7, runs: { total: 0, succeeded: 0, failed: 0, cancelled: 0, waiting_user: 0, running: 0, success_rate: null, stop_reasons: [] }, cache: { recorded: false, hit_ratio: null, model_call_count: 0, retry_count: 0, compaction_count: 0, prefix_invalidation_count: 0 }, tokens: { recorded: false, input_tokens: null, cached_tokens: null, cache_creation_tokens: null, output_tokens: null }, latency: { recorded: false, wall_p50_ms: null, wall_p95_ms: null, round_p50_ms: null, round_p95_ms: null, ttft_p50_ms: null, ttft_p95_ms: null }, models: [], trends: [], tools: [], filters_available: { models: [], protocols: [], accounts: [] } }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  }) as typeof fetch;

  try {
    const api = createAdminApi("tok-test");
    await api.observabilityMacro({ days: 30, model_profile_id: "deepseek-v4-pro", mode: "work" });
    await api.observabilityRuns({ days: 7, limit: 20 });
    await api.observabilityRunTrace("run/a?1");
  } finally {
    globalThis.fetch = origFetch;
  }

  assert.match(seenUrls[0], /\/admin\/observability\/macro\?days=30&model_profile_id=deepseek-v4-pro&mode=work$/);
  assert.match(seenUrls[1], /\/admin\/observability\/runs\?days=7&limit=20$/);
  assert.match(seenUrls[2], /\/admin\/observability\/runs\/run%2Fa%3F1\/trace$/);
});

test("可观测页面与微观抽屉包含空态未记录、逐轮卡片与会话详情页入口", () => {
  const page = fs.readFileSync(path.join(FRONTEND_DIR, "src/features/admin/observability/AdminObservabilityPage.tsx"), "utf-8");
  const drawer = fs.readFileSync(path.join(FRONTEND_DIR, "src/features/admin/observability/RunTraceDrawer.tsx"), "utf-8");
  const roundCard = fs.readFileSync(path.join(FRONTEND_DIR, "src/features/admin/observability/TraceRoundCard.tsx"), "utf-8");
  const detailPage = fs.readFileSync(path.join(FRONTEND_DIR, "src/features/admin/conversations/AdminConversationDetailPage.tsx"), "utf-8");

  assert.ok(page.includes("未记录"));
  assert.ok(page.includes("加权 Prompt Cache 命中率"));
  assert.ok(page.includes("RunTraceDrawer"));
  assert.ok(drawer.includes("整条链路健康摘要") || drawer.includes("微观全链路 Trace 体检"));
  assert.ok(drawer.includes("delivery_check"));
  assert.ok(roundCard.includes("前缀缓存失效"));
  assert.ok(roundCard.includes("cache_hit_ratio"));
  assert.ok(detailPage.includes("RunTraceDrawer"));
  assert.ok(detailPage.includes("onOpenTrace"));
});

test("交付校验格式与后端 build_delivery_check 契约保持一致", async () => {
  const mod = (await import("../src/features/admin/observability/observabilityFormat.ts")) as Record<string, unknown>;
  const fn = mod.deliveryCheckLabel as ((check: Record<string, unknown> | null | undefined, fallback?: string | null) => string) | undefined;
  assert.equal(typeof fn, "function");
  assert.equal(fn!({ paper_pdf_ok: true, paper_docx_ok: true, three_corpus_checked: true }, "succeeded"), "交付通过（PDF·Word·三库）");
  assert.equal(fn!({ paper_pdf_ok: true, paper_docx_ok: false, three_corpus_checked: false }, "deliverable_missing"), "缺 Word / 三库建证");
  assert.equal(fn!(null, "succeeded"), "正常完成");
});
