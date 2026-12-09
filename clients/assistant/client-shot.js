// 齐天个人助手客户端：实机截图 + 交互断言
const path = require("path");
const FE = "/home/pc/deer-flow/frontend/node_modules";
function loadPlaywright() {
  for (const c of [path.join(FE, ".pnpm/playwright@1.62.1/node_modules/playwright"), "playwright"]) {
    try { return require(c); } catch (e) {}
  }
  throw new Error("no playwright");
}
const { chromium } = loadPlaywright();

const BASE = "http://localhost:2026/assistant/";
const OUT = "/mnt/d/01code/deerflow-client/shots";

const A = [];
const ok = (c, m) => A.push((c ? "PASS " : "FAIL ") + m);

(async () => {
  const browser = await chromium.launch({
    executablePath: "/usr/bin/google-chrome",
    args: ["--no-sandbox", "--disable-dev-shm-usage", "--hide-scrollbars"],
  });

  // ── 桌面 ────────────────────────────────────────────────────────────────
  const ctx = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    deviceScaleFactor: 1,
    storageState: "/tmp/df-state.json", // 只为 AI 视图里的 iframe 能直接进 workspace
  });
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push("pageerror: " + String(e)));
  page.on("console", (m) => {
    if (m.type() === "error" && !/Failed to load resource/.test(m.text()))
      errors.push("console: " + m.text());
  });

  await page.goto(BASE, { waitUntil: "networkidle", timeout: 60000 });
  await page.waitForTimeout(1500);

  // 总览
  await page.screenshot({ path: path.join(OUT, "01-overview.png") });
  const s1 = await page.locator("#s1").innerText();
  const s2 = await page.locator("#s2").innerText();
  const s3 = await page.locator("#s3").innerText();
  ok(/\d/.test(s1), "总览：今日日程有数字 " + s1.replace(/\s/g, ""));
  ok(/\d/.test(s3), "总览：逾期统计有数字 " + s3.replace(/\s/g, ""));

  // 快捷记录 → 事务数应 +1
  const before = await page.evaluate(() => JSON.parse(localStorage.getItem("qt.assistant.v1")).matters.length);
  await page.fill("#quickInput", "Playwright 断言：新建一条测试事务");
  await page.press("#quickInput", "Enter");
  await page.waitForTimeout(700);
  const after = await page.evaluate(() => JSON.parse(localStorage.getItem("qt.assistant.v1")).matters.length);
  ok(after === before + 1, `快捷记录新增事务（${before} → ${after}）`);
  await page.screenshot({ path: path.join(OUT, "02-overview-after-add.png") });

  // 日程
  await page.click('.nav-btn[data-view="agenda"]');
  await page.waitForTimeout(700);
  await page.screenshot({ path: path.join(OUT, "03-agenda.png") });
  const dayCells = await page.locator(".cal-grid .day").count();
  ok(dayCells === 42, "日历 42 格（实际 " + dayCells + "）");
  const todaySel = await page.locator(".cal-grid .day.today, .cal-grid .day.sel").count();
  ok(todaySel >= 1, "日历中今天/选中态存在");

  // 点日历 + 新建日程弹窗
  await page.locator(".cal-grid .day").nth(20).click();
  await page.waitForTimeout(400);
  await page.click("#btnAddEvent");
  await page.waitForTimeout(600);
  await page.screenshot({ path: path.join(OUT, "04-event-modal.png") });
  ok(await page.locator("#evMask.on").count() === 1, "日程弹窗可打开");
  await page.keyboard.press("Escape");
  await page.waitForTimeout(300);

  // 事务看板
  await page.click('.nav-btn[data-view="matters"]');
  await page.waitForTimeout(700);
  await page.screenshot({ path: path.join(OUT, "05-matters.png") });
  const nDone0 = await page.locator("#col-done .matter").count();
  await page.locator("#col-todo .matter .chk").first().click();
  await page.waitForTimeout(600);
  const nDone1 = await page.locator("#col-done .matter").count();
  ok(nDone1 === nDone0 + 1, `勾选完成可移入已完成（${nDone0} → ${nDone1}）`);

  // 打开事务详情
  await page.locator("#col-todo .matter").first().click();
  await page.waitForTimeout(600);
  await page.screenshot({ path: path.join(OUT, "06-matter-modal.png") });
  ok(await page.locator("#mtMask.on").count() === 1, "事务详情弹窗可打开");
  await page.keyboard.press("Escape");
  await page.waitForTimeout(300);

  // 搜索过滤
  await page.fill("#mSearch", "config");
  await page.waitForTimeout(500);
  const filtered = await page.locator(".kanban .matter").count();
  ok(filtered >= 1, "搜索能命中（" + filtered + " 条）");
  await page.screenshot({ path: path.join(OUT, "07-matters-search.png") });
  await page.fill("#mSearch", "");
  await page.waitForTimeout(300);

  // AI 视图（iframe）
  await page.click('.nav-btn[data-view="ai"]');
  await page.waitForTimeout(6000);
  await page.screenshot({ path: path.join(OUT, "08-ai.png") });
  const frameSrc = await page.getAttribute("#aiFrame", "src");
  ok(/\/workspace/.test(frameSrc || ""), "AI iframe 指向 /workspace（" + frameSrc + "）");

  // 一键把内嵌面板切齐天（写同源 localStorage）
  await page.click("#aiThemeQitian");
  await page.waitForTimeout(8000);
  await page.screenshot({ path: path.join(OUT, "08b-ai-qitian.png") });
  const dfSkin = await page.evaluate(() => localStorage.getItem("deerflow.skin"));
  ok(dfSkin === "qitian", "AI 面板皮肤偏好已写入同源 localStorage（" + dfSkin + "）");

  // 沉浸模式
  await page.click("#aiFull");
  await page.waitForTimeout(900);
  await page.screenshot({ path: path.join(OUT, "08c-ai-immersive.png") });
  const imm = await page.locator(".app.immersive").count();
  ok(imm === 1, "沉浸模式生效（导轨与顶栏收起）");
  const label = await page.locator("#aiFull").innerText();
  ok(/退出/.test(label), "沉浸时按钮文案变为「退出沉浸」（" + label.trim() + "）");
  // 关键回归：rail 隐藏后 .stage 不能被挤进 0 宽的第一列（曾整屏空白）。
  ok(await page.locator("#aiOpen").isVisible(), "沉浸时 AI 工具条仍可见");
  const stageW = await page.locator(".stage").evaluate((el) => el.getBoundingClientRect().width);
  ok(stageW > 1000, "沉浸时舞台铺满宽度（" + Math.round(stageW) + "px）");

  // 焦点可能在 iframe 里 → Esc 归 iframe 处理。模拟「焦点在客户端自身控件上」再按 Esc。
  await page.locator("#aiOpen").focus();
  await page.keyboard.press("Escape");
  await page.waitForTimeout(600);
  ok((await page.locator(".app.immersive").count()) === 0, "焦点在客户端时 Esc 可退出沉浸");
  await page.screenshot({ path: path.join(OUT, "08d-ai-exited.png") });

  // 刷新后数据是否留存
  await page.reload({ waitUntil: "networkidle" });
  await page.waitForTimeout(1200);
  const persisted = await page.evaluate(() => JSON.parse(localStorage.getItem("qt.assistant.v1")).matters.length);
  ok(persisted > before, `刷新后数据留存（${persisted} 条）`);

  // PWA：manifest 可解析 + SW 注册
  const pwa = await page.evaluate(async () => {
    const link = document.querySelector('link[rel="manifest"]');
    const href = link ? link.href : "";
    let manifest = null;
    try { manifest = await (await fetch(href)).json(); } catch (e) {}
    const regs = "serviceWorker" in navigator
      ? (await navigator.serviceWorker.getRegistrations()).length
      : -1;
    return { href, name: manifest && manifest.name, icons: manifest && manifest.icons.length, regs };
  });
  ok(!!pwa.name, "manifest 可解析：" + pwa.name);
  ok(pwa.regs >= 1, "service worker 已注册（" + pwa.regs + "）");

  await ctx.close();

  // ── 移动端 ──────────────────────────────────────────────────────────────
  const mctx = await browser.newContext({
    viewport: { width: 390, height: 844 },
    deviceScaleFactor: 2,
    isMobile: true,
    hasTouch: true,
    storageState: "/tmp/df-state.json",
  });
  const mp = await mctx.newPage();
  await mp.goto(BASE, { waitUntil: "networkidle" });
  await mp.waitForTimeout(1500);
  await mp.screenshot({ path: path.join(OUT, "09-mobile-overview.png") });
  await mp.click('.nav-btn[data-view="matters"]');
  await mp.waitForTimeout(600);
  await mp.screenshot({ path: path.join(OUT, "10-mobile-matters.png") });
  const overflow = await mp.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
  ok(!overflow, "移动端无横向溢出");
  await mctx.close();

  await browser.close();

  ok(errors.length === 0, "无 JS 错误" + (errors.length ? "：" + errors.slice(0, 3).join(" | ") : ""));

  console.log("\n=== ASSERTS ===");
  A.forEach((l) => console.log(l));
  const failed = A.filter((l) => l.startsWith("FAIL")).length;
  console.log(`\n${A.length - failed}/${A.length} PASS`);
  if (failed) process.exitCode = 2;
})().catch((e) => {
  console.error("FAILED:", e.message);
  process.exit(1);
});
