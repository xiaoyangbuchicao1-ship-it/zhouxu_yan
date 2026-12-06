import assert from "node:assert/strict";
import test from "node:test";

test("标准错误信封的 code 优先于中文 detail，JSON 与下载接口一致", async () => {
  const { adminRequest, fetchBinaryResponse } = await import("../src/features/admin/api/admin-http.ts");
  globalThis.fetch = async () => Response.json({ detail: "请先测试", error: { code: "model_connectivity_unverified", message: "请先测试" } }, { status: 400 });
  for (const call of [() => adminRequest("/admin/models", "t"), () => fetchBinaryResponse("/admin/backup", "t")]) {
    await assert.rejects(call, err => err.code === "model_connectivity_unverified" && err.message.includes("通过后再启用"));
  }
});

test("论文原文下载沿用标准错误码和统一翻译", async () => {
  const { maritimeApi } = await import("../src/features/maritime/api/maritime-api.ts");
  const previousWindow = globalThis.window;
  globalThis.window = { setTimeout, clearTimeout };
  globalThis.fetch = async () => Response.json({ detail: "旧提示", error: { code: "paper_reference_invalid", message: "旧提示" } }, { status: 409 });
  try {
    await assert.rejects(maritimeApi("t").downloadPaper("s"), error =>
      error.code === "paper_reference_invalid" && error.status === 409 && error.message.includes("论文引用"),
    );
  } finally { globalThis.window = previousWindow; }
});

test("管理台与海事的 JSON、下载、预览、原文接口 401 都清除会话", async () => {
  const { adminRequest, fetchBinaryResponse } = await import("../src/features/admin/api/admin-http.ts");
  const { maritimeApi } = await import("../src/features/maritime/api/maritime-api.ts");
  const { saveSession, getSignedOutNotice } = await import("../src/shared/auth/auth-session.ts");
  const previousWindow = globalThis.window;
  globalThis.window = { setTimeout, clearTimeout };
  globalThis.fetch = async () => Response.json({ error: { code: "authentication_required" } }, { status: 401 });
  const maritime = maritimeApi("expired");
  const file = { id: "a", name: "paper.pdf" };
  try {
    for (const call of [() => adminRequest("/admin/models", "expired"), () => fetchBinaryResponse("/admin/backup", "expired"), () => maritime.skills(), () => maritime.downloadFile("r", "c", file), () => maritime.previewFile("r", "c", file), () => maritime.source("s"), () => maritime.downloadPaper("s")]) {
      saveSession({ account: { id: "u", email: "u@example.test", display_name: "U", role: "user" }, session: { token: "expired" } });
      await assert.rejects(call, err => err.status === 401);
      assert.ok(getSignedOutNotice()?.includes("登录"), "401 后必须清除会话并保留重新登录提示");
    }
  } finally { globalThis.window = previousWindow; }
});

test("首屏任一接口失败就明确失败，不返回虚假的0和空列表", async () => {
  const { loadAdminDashboard, AdminApiError } = await import("../src/features/admin/api/admin-api.ts");
  globalThis.fetch = async url => url.endsWith("/accounts")
    ? Response.json({ detail: "unavailable" }, { status: 503 })
    : Response.json(url.endsWith("/overview") ? { overview: { total_accounts: 225 } } : { events: [] });
  await assert.rejects(loadAdminDashboard("t"), error => error instanceof AdminApiError && error.status === 503);
});

test("权限拒绝保留真实状态和清楚原因，PATCH成功不依赖后续刷新", async () => {
  const { createAdminApi, loadAdminDashboard, AdminApiError } = await import("../src/features/admin/api/admin-api.ts");
  const updated = { id: "a1", email: "one@example.com", status: "disabled", role: "user" };
  globalThis.fetch = async (_url, options) => options.method === "PATCH"
    ? Response.json(updated)
    : Response.json({ detail: "admin_required" }, { status: 403 });
  const api = createAdminApi("t");
  assert.deepEqual(await api.updateAccount("a1", { status: "disabled" }), updated);
  await assert.rejects(loadAdminDashboard("t"), error => error instanceof AdminApiError && error.status === 403 && error.message.includes("管理员"));
});

test("模型目录只接收公开配置，不接受任何密钥字段", async () => {
  const { createAdminApi, AdminApiError } = await import("../src/features/admin/api/admin-api.ts");
  globalThis.fetch = async () => Response.json({
    providers: [{
      id: "relay", name: "模型服务", preset_type: "custom",
      default_protocol: "openai_responses", auth_style: "bearer",
      base_url: "https://models.example.test/v1", credential_mode: "env_ref",
      credential_ref: "MODEL_API_KEY", credential_configured: true, enabled: true,
      revision: 2, updated_at: "2026-11-22T00:00:00Z", api_key: "leak",
    }],
    models: [],
  });
  await assert.rejects(createAdminApi("t").modelDirectory(), error => error instanceof AdminApiError && error.code === "invalid_response");
});

test("未配置服务商可以保留空接口地址，模型管理页仍能加载", async () => {
  const { createAdminApi } = await import("../src/features/admin/api/admin-api.ts");
  globalThis.fetch = async () => Response.json({
    providers: [{
      id: "relay", name: "未配置服务商", preset_type: "custom",
      default_protocol: "openai_responses", auth_style: "bearer",
      base_url: "", credential_mode: "env_ref",
      credential_ref: "MODEL_API_KEY", credential_configured: false, enabled: false,
      revision: 1, updated_at: "2026-11-22T00:00:00Z",
    }],
    models: [],
  });
  const result = await createAdminApi("t").modelDirectory();
  assert.equal(result.providers[0].base_url, "");
});

test("管理员删除任务与强制删除账户使用预期请求参数", async () => {
  const { createAdminApi } = await import("../src/features/admin/api/admin-api.ts");
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, method: options.method || "GET" });
    return Response.json({
      deleted: true,
      run_id: "r1",
      conversation_id: "c1",
      account_id: "a1",
      account_email: "u@example.com",
      previous_status: "running",
      email: "u@example.com",
      conversations_deleted: 1,
      materials_deleted: 0,
      skills_deleted: 0,
      active_runs_terminated: 1,
    });
  };
  const api = createAdminApi("t");
  const taskRes = await api.deleteTask("r1");
  assert.equal(taskRes.deleted, true);
  await api.deleteAccount("a1", { force: true });
  await api.deleteAccount("a1");
  assert.deepEqual(calls, [
    { url: "/api/admin/tasks/r1", method: "DELETE" },
    { url: "/api/admin/accounts/a1?force=true", method: "DELETE" },
    { url: "/api/admin/accounts/a1", method: "DELETE" },
  ]);
});
