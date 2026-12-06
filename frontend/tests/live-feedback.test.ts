import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

test("工具进度的轮次和结果说明从流一直到时间线保留", async () => {
  const { workbenchApi } = await import("../src/features/workspace/api/workbench-api.ts");
  const { mergeProgressActivity, projectTimelineStages } = await import("../src/features/workspace/lib/run-progress.ts");
  const event = { type: "progress", run_id: "r", sequence: 1, stage: "paper_searching", label: "检索论文", round: 3, detail: "命中 2 条" };
  const prevFetch = globalThis.fetch;
  try {
    for (const raw of [event, { type: "stream", event }]) {
      globalThis.fetch = async () => new Response(JSON.stringify(raw) + "\n");
      const events = [];
      await workbenchApi("t").stream("c", "r", e => events.push(e), new AbortController().signal);
      const progress = events[0];
      assert.equal(progress.type, "progress");
      if (progress.type !== "progress") throw new Error("missing progress");
      assert.equal(progress.activity.detail, "命中 2 条");
      assert.equal(progress.activity.round, 3);
      const activities = mergeProgressActivity([], progress.activity, 1);
      assert.ok(projectTimelineStages([], activities, true)[0].details.some(d => d.includes("命中 2 条")));
    }
  } finally { globalThis.fetch = prevFetch; }
});
import { fileURLToPath } from "node:url";
import { progressTotalMs } from "../src/features/workspace/lib/run-progress.ts";
import { visibleQuestionPrompt } from "../src/features/workspace/lib/input-request.ts";
import { probeFailureText } from "../src/features/admin/models/model-presets.ts";

const FRONTEND_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

test("进行中耗时按服务端快照加本地流逝时间实时递增，不依赖阶段耗时", () => {
  assert.equal(progressTotalMs({ live: true, elapsedMs: 0, wallElapsedMs: 0, observedAt: 1_000, now: 4_200 }), 3_200);
  assert.equal(progressTotalMs({ live: true, elapsedMs: 5_000, observedAt: 1_000, now: 2_000 }), 6_000);
  assert.equal(progressTotalMs({ live: true, elapsedMs: null, observedAt: undefined, now: 2_000 }), 0);
  assert.equal(progressTotalMs({ live: false, elapsedMs: 4_200, wallElapsedMs: 9_000, now: 99_000 }), 4_200);
  assert.equal(progressTotalMs({ live: false, elapsedMs: null, wallElapsedMs: 9_000, now: 99_000 }), 9_000);
  assert.equal(progressTotalMs({ live: false, elapsedMs: null, wallElapsedMs: null, now: 99_000 }), null);
});

test("追问卡片只有一个问题且与标题相同，只显示一次", () => {
  const q = "请上传或粘贴第一份案例，并说明希望我做什么？";
  assert.equal(visibleQuestionPrompt(q, q, 1), null);
  assert.equal(visibleQuestionPrompt(q, ` ${q} `, 1), null);
  assert.equal(visibleQuestionPrompt("请补充以下信息", q, 1), q);
  assert.equal(visibleQuestionPrompt(q, q, 2), q);
});

test("全局并发满载时服务器繁忙阶段保留并在时间线渲染为服务器繁忙，请稍后再试", async () => {
  const { mergeProgressActivity, projectTimelineStages } = await import("../src/features/workspace/lib/run-progress.ts");
  const activities = mergeProgressActivity(
    [],
    {
      id: "busy",
      stage: "server_busy",
      label: "服务器繁忙，请稍后再试",
      status: "running",
    },
    1,
  );
  const stages = projectTimelineStages([], activities, true);
  assert.equal(stages[0].label, "服务器繁忙，请稍后再试");
});

test("测通失败显示失败阶段与上游原话", () => {
  assert.equal(probeFailureText("model_rejected", "tool_result", "thinking block missing"), "回填工具结果被拒：thinking block missing");
  assert.equal(probeFailureText("probe_tool_not_called", "tool_call", null), "模型没有调用工具：模型没有按要求调用工具");
  assert.ok(probeFailureText("model_unavailable", "stream", null).startsWith("首轮请求失败："));
  assert.equal(probeFailureText("provider_timeout", null, null), "连接超时，请检查地址与端口是否可达");
});

test("无人引用的 landing/NavLink.tsx 已删除", () => {
  assert.equal(fs.existsSync(path.join(FRONTEND_DIR, "src/features/landing/NavLink.tsx")), false);
});

test("全部测试汇总通过/失败，并列出失败模型", async () => {
  const { testAllSummary } = await import("../src/features/admin/models/model-presets.ts");
  assert.equal(testAllSummary([{ label: "A", ok: true }, { label: "B", ok: true }]), "全部测试完成：通过 2 个，失败 0 个");
  assert.equal(testAllSummary([{ label: "A", ok: true }, { label: "Gemini", ok: false }, { label: "GLM", ok: false }]), "全部测试完成：通过 1 个，失败 2 个（Gemini、GLM）");
});

test("模型测活放宽等待且失败后也刷新目录；模型页提供全部测试", () => {
  const api = fs.readFileSync(path.join(FRONTEND_DIR, "src/features/admin/api/admin-models-api.ts"), "utf-8");
  assert.match(api, /testModel[\s\S]{0,200}MODEL_TEST_TIMEOUT_MS/);
  const page = fs.readFileSync(path.join(FRONTEND_DIR, "src/features/admin/models/AdminModelsPage.tsx"), "utf-8");
  assert.ok(page.includes("全部测试"));
  assert.match(page, /finally\s*\{\s*await directoryQuery\.refetch\(\)/);
});

test("交付文件只在任务结束后显示，进行中和等待确认时不显示", async () => {
  const { shouldShowDeliveryFiles } = await import("../src/features/workspace/lib/delivery-visibility.ts");
  for (const status of ["succeeded", "paused", "failed", undefined]) assert.equal(shouldShowDeliveryFiles(status), true, String(status));
  for (const status of ["queued", "running", "pausing", "waiting_user", "resuming", "retrying"]) assert.equal(shouldShowDeliveryFiles(status), false, status);
});

test("没有有效地址的链接渲染为纯文本，不能成为新标签页打开当前页的空链接", async () => {
  const { isNavigableHref } = await import("../src/shared/lib/safe-href.ts");
  for (const href of ["https://example.com/a", "http://example.com", "/workspace/sources/paper-1", "/api/workspace/sources/paper-1", "mailto:a@b.c"]) assert.equal(isNavigableHref(href), true, href);
  for (const href of [undefined, "", "   ", "sandbox:/工作区文件", "file:///tmp/a.pdf", "javascript:alert(1)", "#"]) assert.equal(isNavigableHref(href), false, String(href));
  const md = fs.readFileSync(path.join(FRONTEND_DIR, "src/shared/workspace/PublicMarkdown.tsx"), "utf-8");
  assert.ok(md.includes("isNavigableHref"));
});

test("输入框与资料面板去掉多余说明文案", () => {
  const read = (rel: string) => fs.readFileSync(path.join(FRONTEND_DIR, "src", rel), "utf-8");
  assert.ok(!read("features/workspace/ConversationComposer.tsx").includes("份已选资料"));
  const panel = read("features/workspace/MaterialsPanel.tsx");
  for (const text of ["仅属于这段对话", "尚未发送的附件可在输入区移除", "供整段对话持续依据", "可随时取消关联"]) assert.ok(!panel.includes(text), text);
});

test("取消继续处理与会话内排队调度，发送按钮运行中原地变停止，取消态只保留顶部状态行", () => {
  const read = (rel: string) => fs.readFileSync(path.join(FRONTEND_DIR, "src", rel), "utf-8");
  const actions = read("features/workspace/hooks/use-workspace-actions.ts");
  assert.ok(!actions.includes("canContinueWithGuidance"));
  assert.ok(actions.includes('turn?.state === "receiving"'));
  const answer = read("features/workspace/ConversationAnswer.tsx");
  assert.ok(!answer.includes("onContinue"));
  assert.ok(!answer.includes(">继续处理<"));
  assert.ok(!answer.includes(">重新做<"));
  assert.ok(!answer.includes("ws-run-status-cancelled"));
  assert.ok(answer.includes("ws-continue-banner"));
  assert.ok(answer.includes("isLatest"));
  assert.ok(answer.includes("onQuickContinue"));
  const composer = read("features/workspace/ConversationComposer.tsx");
  assert.ok(!composer.includes("补充继续要求"));
  assert.ok(!composer.includes("steerQueued"));
  assert.ok(!composer.includes("ws-queued-message"));
  assert.ok(!composer.includes("排队中"));
  assert.match(composer, /receiving\s*\?\s*\([\s\S]*ws-stop[\s\S]*\)\s*:\s*\([\s\S]*ws-send/);
  const palette = read("features/workspace/CommandPalette.tsx");
  assert.ok(!palette.includes("继续处理当前任务"));
  const workspaceHook = read("features/workspace/hooks/use-workspace.ts");
  assert.ok(workspaceHook.includes("previousId !== profile.profile_id || !profile.thinking_modes.includes(thinkingMode)"));
});
