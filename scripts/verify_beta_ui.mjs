import assert from "node:assert/strict";

// Real React forms, with isolated HTTP fixtures; never edits a real account or model.
export async function verifyBetaUi(browser, baseUrl) {
  const failures = [];
  const account = { id: "beta-ui", email: "beta@example.test", display_name: "Beta", role: "admin" };
  const prefs = { default_mode: "chat", default_thinking_mode: "none", concise_process: false, compact_density: false, reduced_motion: true, completion_sound_enabled: false, memory_enabled: true, memory_text: "已保存的研究方向" };
  const provider = { id: "beta-provider", name: "Beta Provider", notes: "旧备注", default_protocol: "deepseek_chat_completions", auth_style: "bearer", credential_mode: "encrypted_db", credential_configured: true, enabled: true, base_url: "https://example.com/v1", revision: 1 };
  const model = { profile_id: "beta-model", provider_id: provider.id, upstream_model_id: "old-model", label: "Beta Model", family: "deepseek", protocol_override: "deepseek_chat_completions", protocol: "deepseek_chat_completions", context_tokens: 131072, max_output_tokens: 16384, thinking_modes: ["none"], default_thinking: "none", capabilities: { vision: "confirmed" }, enabled: true, is_default: true, connectivity_status: "verified", access_scope: "all", revision: 1 };
  const run = { run_id: "r", conversation_id: "c", status: "running", revision: 1, payload: { text: "测试", mode: "chat", material_ids: [], facts: {} }, pending_request_ids: [], answers: {}, recovery: { mode: "none", can_continue: false, can_retry: false }, stages: [], artifacts: [], sources: [] };

  async function scenario(name, exercise) {
    const context = await browser.newContext();
    await context.addInitScript(session => sessionStorage.setItem("zhouxu.auth.session.v1", JSON.stringify(session)), { account, session: { token: "fixture-only" } });
    const page = await context.newPage();
    page.setDefaultTimeout(4000);
    const calls = [];
    const state = { prefs, preferenceRoute: null, deferPreferences: false, failSwitch: false, streamStatus: 422, streams: 0 };
    await page.route("**/api/**", async route => {
      const req = route.request();
      const path = new URL(req.url()).pathname.replace(/^\/api/, "");
      const body = req.postData() ? JSON.parse(req.postData()) : null;
      calls.push({ path, method: req.method(), body });
      const json = (value, status = 200) => route.fulfill({ status, json: value });
      if (path === "/account/preferences") {
        if (req.method() === "PATCH") return state.failSwitch ? json({ error: { code: "unavailable" } }, 503) : json({ ...state.prefs, ...body });
        if (state.deferPreferences) { state.preferenceRoute = route; return; }
        return json(state.prefs);
      }
      if (path === "/account/summary") return json({ account, capabilities: { allowed_model_labels: [], can_upload_skill: true }, usage: {} });
      if (path === "/admin/model-directory") return json({ providers: [provider], models: [model], credential_encryption_ready: true });
      if (path.endsWith("/discover")) return json({ supported: true, models: [{ id: "discovered", label: "Discovered", family: "deepseek", thinking_modes: ["none"], default_thinking: "none" }] });
      if (path === "/admin/models") return json({ ...model, ...body });
      if (path.startsWith("/admin/model-providers")) return json({ ...provider, ...body });
      if (path.startsWith("/admin/models/")) return json({ ...model, ...body });
      if (path.endsWith("/events")) { state.streams++; return json({ detail: "request_failed" }, state.streamStatus); }
      if (path.endsWith("/snapshot")) return json({ conversation_id: "c", status: "open", runs: [run], queued_run_ids: [], waiting_run_ids: [] });
      if (path === "/workspace/runs/r") return json({ run });
      if (path === "/workspace/conversations/c") return json({ conversation: { conversation_id: "c", title: "测试", mode: "chat" }, messages: [], materials: [] });
      return json({ projects: [], conversations: [], materials: [], commands: [], skills: [], groups: [] });
    });
    try { await exercise(page, state, calls); console.log(`PASS beta UI: ${name}`); }
    catch (error) { failures.push(`${name}: ${error.message}`); }
    finally { await context.close(); }
  }

  for (const edited of [false, true]) await scenario(`偏好延迟加载（手动编辑=${edited}）`, async (page, state) => {
    state.deferPreferences = true;
    await page.goto(`${baseUrl}/workspace?settings=1`);
    await page.getByRole("button", { name: "记忆", exact: true }).click();
    const field = page.getByLabel("个人记忆正文");
    await field.waitFor();
    if (edited) await field.fill("尚未保存的新输入");
    assert.ok(state.preferenceRoute, "已发起偏好请求");
    await state.preferenceRoute.fulfill({ json: prefs });
    await page.waitForFunction(() => !document.querySelector("#uc-memory-enabled")?.disabled);
    assert.equal(await field.inputValue(), edited ? "尚未保存的新输入" : prefs.memory_text);
    assert.equal(await page.getByRole("switch", { name: "启用长期记忆" }).isChecked(), true);
  });

  await scenario("记忆开关失败回滚", async (page, state) => {
    state.failSwitch = true;
    await page.goto(`${baseUrl}/workspace?settings=1`);
    await page.getByRole("button", { name: "记忆", exact: true }).click();
    const toggle = page.getByRole("switch", { name: "启用长期记忆" });
    await page.waitForFunction(() => !document.querySelector("#uc-memory-enabled")?.disabled);
    // Reloading the open dialog makes this test independent of the async-fill regression.
    if (!(await toggle.isChecked())) await page.reload();
    await page.getByRole("button", { name: "记忆", exact: true }).click();
    await page.waitForFunction(() => !document.querySelector("#uc-memory-enabled")?.disabled);
    const before = await toggle.isChecked();
    await toggle.click();
    await page.locator('.ws-uc-status.is-error').filter({ hasText: /服务|保存|连接/ }).first().waitFor();
    assert.equal(await toggle.isChecked(), before);
  });

  await scenario("新建模型停用且使用合法识图值", async (page, _state, calls) => {
    await page.goto(`${baseUrl}/admin/models`);
    await page.getByRole("button", { name: "添加模型", exact: true }).click();
    await page.getByPlaceholder("如 deepseek-chat / gpt-5.4").fill("new-model");
    await page.getByPlaceholder("工作台下拉显示名").fill("New Model");
    await page.locator(".admin-drawer-row").filter({ hasText: "支持图片输入" }).getByRole("checkbox").check();
    await page.getByRole("button", { name: "保存", exact: true }).click();
    await page.waitForFunction(() => !document.querySelector(".admin-drawer"));
    const payload = calls.find(c => c.path === "/admin/models" && c.method === "POST")?.body;
    assert.equal(payload?.enabled, false);
    assert.equal(payload?.capabilities.vision, "confirmed");
  });

  await scenario("默认模型编辑保留识图和 DeepSeek 协议", async page => {
    await page.goto(`${baseUrl}/admin/models`);
    await page.getByRole("button", { name: "编辑", exact: true }).click();
    assert.equal(await page.locator(".admin-drawer-row").filter({ hasText: "支持图片输入" }).getByRole("checkbox").isChecked(), true);
    await page.getByLabel("协议覆盖").click();
    assert.ok(await page.getByRole("option", { name: /DeepSeek/ }).count());
  });

  await scenario("拉取模型添加默认停用", async (page, _state, calls) => {
    await page.goto(`${baseUrl}/admin/models`);
    await page.getByRole("button", { name: "拉取模型", exact: true }).click();
    await page.getByRole("button", { name: "添加", exact: true }).click();
    await page.getByText("已添加", { exact: true }).waitFor();
    assert.equal(calls.find(c => c.path === "/admin/models" && c.method === "POST")?.body.enabled, false);
  });

  await scenario("新增服务商空 Key 校验与后端生成 ID", async (page, _state, calls) => {
    await page.goto(`${baseUrl}/admin/models`);
    await page.getByRole("button", { name: "新增服务商", exact: true }).click();
    await page.getByRole("button", { name: "保存", exact: true }).click();
    await page.waitForTimeout(100);
    assert.equal(calls.filter(c => c.path === "/admin/model-providers" && c.method === "POST").length, 0);
    await page.getByPlaceholder("sk-...").fill("fixture-key");
    await page.getByRole("button", { name: "保存", exact: true }).click();
    await page.waitForFunction(() => !document.querySelector(".admin-drawer"));
    const payload = calls.find(c => c.path === "/admin/model-providers" && c.method === "POST")?.body;
    assert.ok(payload);
    assert.equal(payload.id, undefined);
    assert.equal(payload.credential_mode, "encrypted_db");
  });

  await scenario("服务商空 Key 保留且可以清空备注", async (page, _state, calls) => {
    await page.goto(`${baseUrl}/admin/models`);
    await page.getByRole("button", { name: "配置", exact: true }).click();
    await page.getByPlaceholder("用途说明").fill("");
    await page.getByRole("button", { name: "保存", exact: true }).click();
    await page.waitForFunction(() => !document.querySelector(".admin-drawer"));
    const payload = calls.find(c => c.path.endsWith("/beta-provider") && c.method === "PATCH")?.body;
    assert.equal(payload?.notes, "");
    assert.equal(payload?.api_key, undefined);
    assert.equal(payload?.credential_mode, undefined);
  });

  for (const status of [422, 503]) await scenario(`长连接 ${status} 有限重试`, async (page, state) => {
    state.streamStatus = status;
    await page.addInitScript(() => {
      const original = window.setTimeout.bind(window);
      window.setTimeout = (fn, ms, ...args) => original(fn, ms > 0 && ms <= 3000 ? ms / 30 : ms, ...args);
    });
    await page.goto(`${baseUrl}/workspace/chat/c`);
    await page.waitForTimeout(900);
    const count = state.streams;
    assert.ok(count > 0, "必须真正连接过流接口");
    assert.ok(count <= (status === 422 ? 1 : 5), `已请求 ${count} 次`);
    await page.waitForTimeout(400);
    assert.equal(state.streams, count, "停止后不能继续自动重连");
  });
  assert.deepEqual(failures, [], failures.join("\n"));
}
