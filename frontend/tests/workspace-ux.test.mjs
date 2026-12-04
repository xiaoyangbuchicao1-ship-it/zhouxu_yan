import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { inferModelSpecLocal, inferVisionSupportLocal } from "../src/features/admin/models/model-inference.ts";
import { conversationTitle, isUntitledConversation } from "../src/features/workspace/lib/conversation-title.ts";
import { mergeProgressActivity, projectTimelineStages } from "../src/features/workspace/lib/run-progress.ts";

const FRONTEND_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const readSrc = (rel) => fs.readFileSync(path.join(FRONTEND_DIR, "src", rel), "utf-8");

test("样式目录已按领域语义拆分，不存在 ws-part 机械切片或已废弃的 /workspace/resources 死链", () => {
  const styleFiles = fs.readdirSync(path.join(FRONTEND_DIR, "src/features/workspace/styles"));
  assert.equal(styleFiles.some((name) => name.startsWith("ws-part-")), false);
  assert.ok(styleFiles.includes("workspace-shell.css"));
  assert.ok(styleFiles.includes("workspace-conversation.css"));

  const palette = readSrc("features/workspace/CommandPalette.tsx");
  assert.ok(!palette.includes("/workspace/resources"));
  assert.ok(palette.includes("/workspace/library"));
});

test("对话标题与默认模型选择遵循核心业务契约", () => {
  assert.equal(isUntitledConversation(""), true);
  assert.equal(isUntitledConversation("新建对话"), true);
  assert.equal(isUntitledConversation("海商法条文核对"), false);
  assert.equal(conversationTitle("#  请检索《海商法》第二条的适用范围 \n 并举出案例 "), "请检索《海商法》第二条的适用范围 并举出案例");

  const useWs = readSrc("features/workspace/hooks/use-workspace.ts");
  assert.ok(useWs.includes("modelCatalog.data?.default_profile_id"));
  assert.ok(useWs.includes("mergeProgressActivity(c.activities"));
});

test("mergeProgressActivity 保留多步流水线并用完成回执原地替换进行中步骤", () => {
  const step1Run = { id: "call-1", stage: "legal_research", status: "running", label: "海商法规检索" };
  const step1Done = { id: "call-1", stage: "legal_research", status: "succeeded", label: "海商法规检索", detail: "命中 10 条" };
  const step2Run = { id: "call-2", stage: "writing", status: "running", label: "整理并输出回答" };

  let list = mergeProgressActivity([], step1Run, 1);
  assert.equal(list.length, 1);
  assert.equal(list[0].status, "running");

  list = mergeProgressActivity(list, step1Done, 2);
  assert.equal(list.length, 1);
  assert.equal(list[0].detail, "命中 10 条");

  list = mergeProgressActivity(list, step2Run, 3);
  assert.equal(list.length, 2);

  const stages = projectTimelineStages([], list, true);
  assert.ok(stages.length >= 2);
  assert.equal(stages.at(-1)?.active, true);
});

test("模型能力推断正确区分推理与识图模型，且不依赖硬编码中转前缀", () => {
  const ds = inferModelSpecLocal("deepseek-chat");
  assert.equal(ds.supports_vision, false);

  const gpt = inferModelSpecLocal("gpt-5.4");
  assert.equal(gpt.supports_vision, true);
  assert.equal(inferVisionSupportLocal("claude-sonnet-4-5"), true);
  assert.equal(inferVisionSupportLocal("deepseek-reasoner"), false);
});

test("ResearchPanel 维持固定依据排序与引用区分，AdminModelsPage 清晰区分未测试与已测通", () => {
  const panel = readSrc("features/workspace/ResearchPanel.tsx");
  assert.ok(panel.includes('["all", "web", "law", "case", "paper"]'));
  assert.ok(panel.includes("used_in_answer"));

  const adminModels = readSrc("features/admin/models/AdminModelsPage.tsx");
  assert.ok(adminModels.includes("未测试"));
  assert.ok(adminModels.includes("已测通"));
  assert.ok(!readSrc("features/auth/AuthPage.tsx").includes("auth-mode-nav"));
});
