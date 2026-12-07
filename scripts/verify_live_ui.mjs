import fs from "node:fs";
import { pathToFileURL } from "node:url";
import { verifyBetaUi } from "./verify_beta_ui.mjs";

const baseUrl = (process.argv[2] || "").replace(/\/+$/, "");
if (!baseUrl) {
  console.error("Usage: node scripts/verify_live_ui.mjs <baseUrl>");
  process.exit(2);
}

async function loadPlaywright() {
  for (const name of ["playwright", "playwright-core"]) {
    try {
      return await import(name);
    } catch {
      // try next loader
    }
  }
  const customPath = (process.env.PLAYWRIGHT_MODULE_PATH || "").trim();
  if (!customPath || !fs.existsSync(customPath)) {
    throw new Error("Playwright not found in node_modules or PLAYWRIGHT_MODULE_PATH");
  }
  return await import(pathToFileURL(customPath).href);
}

async function launchBrowser(chromium) {
  try {
    return await chromium.launch({ headless: true });
  } catch (err) {
    const candidates = [
      process.env.PLAYWRIGHT_EXECUTABLE_PATH,
      "C:/Program Files/Google/Chrome/Application/chrome.exe",
      "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
      "/usr/bin/chromium",
      "/usr/bin/google-chrome",
    ].filter((item) => Boolean(item) && fs.existsSync(item));
    for (const executablePath of candidates) {
      return await chromium.launch({ headless: true, executablePath });
    }
    throw err;
  }
}

const pwMod = await loadPlaywright();
const chromium = pwMod.chromium ?? pwMod.default?.chromium;
if (!chromium) {
  throw new Error("Playwright module does not export chromium");
}
const browser = await launchBrowser(chromium);
const viewports = [
  { name: "desktop", width: 1440, height: 900 },
  { name: "mobile", width: 390, height: 844 },
];

const failures = [];
const screenshotDir = (process.env.ZHOUXU_UI_SCREENSHOT_DIR || "").trim();

function attachErrorListeners(page, label) {
  const pageErrors = [];
  const consoleErrors = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));
  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  return () => {
    if (pageErrors.length) failures.push(`[${label}] pageerror: ${pageErrors.join("; ")}`);
    if (consoleErrors.length) failures.push(`[${label}] console.error: ${consoleErrors.join("; ")}`);
  };
}

async function loginAccount(base, email, password) {
  const response = await fetch(`${base}/api/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password }),
  });
  if (!response.ok) {
    throw new Error(`Login failed (${response.status}) for ${email}: ${await response.text()}`);
  }
  return await response.json();
}

async function createAuthedContext(authSession, width = 1440, height = 900) {
  const context = await browser.newContext({ viewport: { width, height } });
  await context.addInitScript((sessionData) => {
    window.sessionStorage.setItem("zhouxu.auth.session.v1", JSON.stringify(sessionData));
  }, authSession);
  return context;
}

try {
  await verifyBetaUi(browser, baseUrl);
  // 1. Unauthenticated frozen zones & zero-overflow across desktop + mobile
  for (const vp of viewports) {
    for (const route of ["/", "/login", "/admin/login"]) {
      const context = await browser.newContext({ viewport: { width: vp.width, height: vp.height } });
      const page = await context.newPage();
      const flushErrors = attachErrorListeners(page, `${vp.name} ${route}`);

      await page.goto(`${baseUrl}${route}`, { waitUntil: "domcontentloaded", timeout: 30_000 });
      await page.waitForTimeout(route === "/" ? 3500 : 1600);

      const metrics = await page.evaluate(() => ({
        scrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
        hasWorkspaceCta: Boolean(document.querySelector('a[href="/workspace"]')),
        hasCanvasOrDoor: Boolean(document.querySelector("canvas, .auth-door-stage, .auth-panel")),
      }));

      flushErrors();
      if (metrics.scrollWidth > metrics.innerWidth + 1) {
        failures.push(`[${vp.name} ${route}] horizontal overflow: scrollWidth=${metrics.scrollWidth} > innerWidth=${metrics.innerWidth}`);
      }
      if (route === "/" && !metrics.hasWorkspaceCta) {
        failures.push(`[${vp.name} ${route}] missing frozen Hero CTA link to /workspace`);
      }
      if ((route === "/login" || route === "/admin/login") && !metrics.hasCanvasOrDoor) {
        failures.push(`[${vp.name} ${route}] missing frozen Auth Vault canvas / door elements`);
      }

      await context.close();
    }
  }

  // 2. Authenticated desktop checks for /workspace/* and /admin/*
  const email = (process.env.ZHOUXU_TEST_EMAIL || "").trim();
  const password = (process.env.ZHOUXU_TEST_PASSWORD || "").trim();
  if (!email || !password) throw new Error("缺少 ZHOUXU_TEST_EMAIL / ZHOUXU_TEST_PASSWORD 环境变量（测试账号凭据不写入仓库）");
  const authSession = await loginAccount(baseUrl, email, password);

  const wsContext = await createAuthedContext(authSession, 1440, 900);
  try {
    for (const route of ["/workspace", "/workspace/library", "/workspace/skills", "/workspace/research"]) {
      const page = await wsContext.newPage();
      const flushErrors = attachErrorListeners(page, `desktop ${route}`);
      await page.goto(`${baseUrl}${route}`, { waitUntil: "domcontentloaded", timeout: 30_000 });
      await page.waitForSelector(".workspace .ws-sidebar", { timeout: 15_000 });
      await page.waitForTimeout(800);

      const layout = await page.evaluate(() => {
        const root = document.querySelector(".workspace");
        const skip = document.querySelector(".ws-skip-link");
        const sidebar = document.querySelector(".ws-sidebar");
        const mainShell = document.querySelector(".ws-main-shell");
        const mobileBtn = document.querySelector(".ws-mobile-menu");
        const composer = document.querySelector(".ws-composer");
        const rect = (el) => (el ? el.getBoundingClientRect().toJSON() : null);
        return {
          hasRoot: Boolean(root),
          scrollWidth: document.documentElement.scrollWidth,
          innerWidth: window.innerWidth,
          innerHeight: window.innerHeight,
          skipRect: rect(skip),
          sidebarRect: rect(sidebar),
          mainRect: rect(mainShell),
          mobileBtnDisplay: mobileBtn ? window.getComputedStyle(mobileBtn).display : null,
          composerRect: rect(composer),
        };
      });

      if (!layout.hasRoot) failures.push(`[desktop ${route}] missing .workspace root container`);
      if (layout.scrollWidth > layout.innerWidth + 1) {
        failures.push(`[desktop ${route}] horizontal overflow: ${layout.scrollWidth} > ${layout.innerWidth}`);
      }
      if (!layout.skipRect || layout.skipRect.y + layout.skipRect.height > 0) {
        failures.push(`[desktop ${route}] .ws-skip-link must stay off-screen above viewport, got ${JSON.stringify(layout.skipRect)}`);
      }
      if (!layout.sidebarRect || !layout.mainRect) {
        failures.push(`[desktop ${route}] missing .ws-sidebar or .ws-main-shell`);
      } else {
        if (layout.sidebarRect.x > 2 || layout.sidebarRect.width < 200) {
          failures.push(`[desktop ${route}] invalid .ws-sidebar geometry: ${JSON.stringify(layout.sidebarRect)}`);
        }
        if (layout.mainRect.x < layout.sidebarRect.width - 2 || Math.abs(layout.sidebarRect.y - layout.mainRect.y) > 2) {
          failures.push(`[desktop ${route}] sidebar & main-shell must sit side-by-side: sidebar=${JSON.stringify(layout.sidebarRect)}, main=${JSON.stringify(layout.mainRect)}`);
        }
      }
      if (layout.mobileBtnDisplay !== "none") {
        failures.push(`[desktop ${route}] .ws-mobile-menu must be hidden on desktop, got display=${layout.mobileBtnDisplay}`);
      }
      if (route === "/workspace") {
        if (!layout.composerRect || layout.composerRect.width < 400 || layout.composerRect.y + layout.composerRect.height > layout.innerHeight + 2) {
          failures.push(`[desktop /workspace] .ws-composer not visible inside viewport: ${JSON.stringify(layout.composerRect)}`);
        }
        if (screenshotDir) {
          await page.screenshot({ path: `${screenshotDir}/workspace-desktop.png` });
        }
      }
      if (route === "/workspace/research") {
        for (const [tabLabel, queryText] of [
          ["法规与公约", "承运人责任"],
          ["海事案例", "无单放货"],
        ]) {
          await page.getByRole("button", { name: tabLabel }).click();
          const input = page.getByLabel("海事检索关键词");
          await input.fill(queryText);
          await page.locator("form.md-search button.ws-primary-button").click();
          await page.waitForSelector(".md-result, .md-error", { timeout: 20_000 });
          const searchDiag = await page.evaluate(() => ({
            results: document.querySelectorAll(".md-result").length,
            errorText: document.querySelector(".md-error")?.textContent?.trim() || "",
          }));
          if (searchDiag.errorText || searchDiag.results < 1) {
            failures.push(`[desktop /workspace/research ${tabLabel}] results=${searchDiag.results}, error=${searchDiag.errorText}`);
          }
        }
        if (screenshotDir) {
          await page.screenshot({ path: `${screenshotDir}/workspace-research.png` });
        }
      }
      flushErrors();
      await page.close();
    }
  } finally {
    await wsContext.close();
  }

  if (authSession.account?.role === "admin") {
    const adminContext = await createAuthedContext(authSession, 1440, 900);
    try {
      for (const route of [
        "/admin/overview",
        "/admin/accounts",
        "/admin/models",
        "/admin/skills",
        "/admin/tools",
        "/admin/data",
        "/admin/audit",
      ]) {
        const page = await adminContext.newPage();
        const flushErrors = attachErrorListeners(page, `desktop ${route}`);
        await page.goto(`${baseUrl}${route}`, { waitUntil: "domcontentloaded", timeout: 30_000 });
        await page.waitForSelector(".admin-rail", { timeout: 15_000 });
        await page.waitForFunction(() => !document.querySelector(".admin-loading"), { timeout: 20_000 });
        await page.waitForTimeout(400);

        const adminState = await page.evaluate(() => {
          const rail = document.querySelector(".admin-rail");
          const main = document.querySelector(".admin-shell-main");
          const rect = (el) => (el ? el.getBoundingClientRect().toJSON() : null);
          const loadErr = document.querySelector(".admin-state")?.textContent?.trim() || "";
          const sectionTitles = Array.from(document.querySelectorAll(".admin-panel-head h2")).map((el) => el.textContent?.trim() || "");
          const searchRect = rect(document.querySelector(".admin-toolbar .admin-search"));
          const filterTriggerRects = Array.from(document.querySelectorAll(".admin-toolbar .admin-toolbar-filters .admin-filter-trigger")).map((el) => rect(el));
          const viewTabsRect = rect(document.querySelector(".admin-view-tabs"));
          return {
            scrollWidth: document.documentElement.scrollWidth,
            innerWidth: window.innerWidth,
            railRect: rect(rail),
            mainRect: rect(main),
            loadErr,
            sectionTitles,
            searchRect,
            filterTriggerRects,
            viewTabsRect,
          };
        });

        if (adminState.scrollWidth > adminState.innerWidth + 1) {
          failures.push(`[desktop ${route}] horizontal overflow: ${adminState.scrollWidth} > ${adminState.innerWidth}`);
        }
        if (!adminState.railRect || !adminState.mainRect || adminState.mainRect.x < adminState.railRect.width - 2) {
          failures.push(`[desktop ${route}] admin rail & main not side-by-side: rail=${JSON.stringify(adminState.railRect)}, main=${JSON.stringify(adminState.mainRect)}`);
        }
        if (adminState.loadErr) {
          failures.push(`[desktop ${route}] rendered LoadError state: ${adminState.loadErr}`);
        }
        if (route === "/admin/accounts" || route === "/admin/models") {
          if (!adminState.searchRect || adminState.filterTriggerRects.length === 0) {
            failures.push(`[desktop ${route}] missing .admin-search or .admin-filter-trigger inside .admin-toolbar`);
          } else {
            for (const trig of adminState.filterTriggerRects) {
              if (!trig || Math.abs(adminState.searchRect.y - trig.y) > 8) {
                failures.push(`[desktop ${route}] .admin-search and .admin-filter-trigger must align horizontally: search=${JSON.stringify(adminState.searchRect)}, trigger=${JSON.stringify(trig)}`);
              }
              if (!trig || trig.width <= 0 || trig.width >= 260) {
                failures.push(`[desktop ${route}] .admin-filter-trigger width must be < 260px, got ${JSON.stringify(trig)}`);
              }
            }
          }
          if (route === "/admin/accounts" && (!adminState.viewTabsRect || adminState.viewTabsRect.height > 60)) {
            failures.push(`[desktop /admin/accounts] missing or broken .admin-view-tabs geometry: ${JSON.stringify(adminState.viewTabsRect)}`);
          }
          if (screenshotDir) {
            await page.screenshot({ path: `${screenshotDir}/${route.replace("/admin/", "admin-")}.png` });
          }
        }
        if (route === "/admin/data") {
          for (const title of ["检索资料", "数据库文件", "磁盘占用", "数据库热备份"]) {
            if (!adminState.sectionTitles.includes(title)) {
              failures.push(`[desktop /admin/data] missing section heading: ${title} (found: ${adminState.sectionTitles.join(", ")})`);
            }
          }
          if (screenshotDir) {
            await page.screenshot({ path: `${screenshotDir}/admin-data.png` });
          }
        }
        flushErrors();
        await page.close();
      }
    } finally {
      await adminContext.close();
    }
  }
} finally {
  await browser.close();
}

if (failures.length > 0) {
  console.error("Live UI verification failed:\n" + failures.join("\n"));
  process.exit(1);
}

console.log(`Live UI verification passed for ${baseUrl} (public frozen zones + authed /workspace/* & /admin/*).`);
