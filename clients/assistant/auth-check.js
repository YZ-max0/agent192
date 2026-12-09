// 「账号」真机断言：助手复用智能体平台的登录态，不另建一套账号体系
//
// 全程**不碰真实账号**：/auth/me 用 page.route 伪造，
// 所以既能测「已登录」又能测「未登录 / 会话失效」，且不会在库里留测试用户。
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
const A = { id: "11111111-1111-1111-1111-111111111111", email: "kong@example.com", system_role: "admin", disabled: false, needs_setup: false };
const B = { id: "22222222-2222-2222-2222-222222222222", email: "li@example.com", system_role: "user", disabled: false, needs_setup: false };

const R = [];
const ok = (c, m) => { R.push((c ? "PASS " : "FAIL ") + m); return c; };
const stub = (body) => ({ status: 200, contentType: "text/html; charset=utf-8", body });

(async () => {
  const browser = await chromium.launch({
    executablePath: "/usr/bin/google-chrome",
    args: ["--no-sandbox", "--disable-dev-shm-usage", "--hide-scrollbars"],
  });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });

  // 谁在登录：null = 401 未登录；换对象 = 换账号
  let who = null;
  let logoutCalls = 0;

  await ctx.route("**/api/v1/auth/me", (r) => {
    if (!who) return r.fulfill({ status: 401, contentType: "application/json", body: JSON.stringify({ detail: { code: "not_authenticated" } }) });
    return r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(who) });
  });
  await ctx.route("**/api/v1/auth/logout", (r) => { logoutCalls++; return r.fulfill({ status: 200, contentType: "application/json" }); });
  // 登录页 / 平台首页都只回一个占位，避免整包加载拖慢断言
  await ctx.route(/^http:\/\/localhost:2026\/login(\?.*)?$/, (r) => r.fulfill(stub("<h1>login stub</h1>")));
  await ctx.route(/^http:\/\/localhost:2026\/$/, (r) => r.fulfill(stub("<h1>home stub</h1>")));

  // 预置 3 条「本机匿名数据」，用来验迁移
  await ctx.addInitScript(() => {
    if (localStorage.getItem("__seeded")) return;
    localStorage.setItem("__seeded", "1");
    localStorage.setItem("qt.assistant.v1", JSON.stringify({
      events: [
        { id: "a1", title: "本机旧日程一", date: "2026-11-26", start: "09:00", end: "10:00", tag: "work", note: "", done: false, src: "manual" },
        { id: "a2", title: "本机旧日程二", date: "2026-11-26", start: "14:00", end: "15:00", tag: "meet", note: "", done: false, src: "manual" },
      ],
      matters: [
        { id: "m1", title: "本机旧事务", status: "todo", pri: "mid", due: "2026-11-28", tag: "work", note: "", created: 1, src: "manual" },
      ],
      inputs: [], seeded: true, selected: "2026-11-26", month: null,
    }));
  });

  const page = await ctx.newPage();
  const errs = [];
  page.on("console", (m) => {
    if (m.type() !== "error") return;
    if (/Failed to load resource/.test(m.text())) return;   // /auth/me 的 401 探针属预期
    errs.push(m.text());
  });
  page.on("pageerror", (e) => errs.push("pageerror: " + e.message));

  // ══════════ T1 未登录：不假装是某个人的账号 ══════════
  await page.goto(BASE, { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(600);

  let st = await page.evaluate(() => ({
    bar: document.getElementById("anonBar").classList.contains("on"),
    anonText: document.getElementById("anonText").textContent,
    av: document.getElementById("avBtn").textContent,
    avAnon: document.getElementById("avBtn").classList.contains("anon"),
    avTitle: document.getElementById("avBtn").title,
    scope: document.getElementById("acctScope").textContent,
    name: document.getElementById("acctName").textContent,
    keyv1: !!localStorage.getItem("qt.assistant.v1"),
    v2keys: Object.keys(localStorage).filter((k) => k.indexOf("qt.assistant.v2.") === 0),
  }));
  ok(st.bar, "未登录时出现提示条");
  ok(/未登录/.test(st.anonText), "提示条文案说明「不属于任何账号」");
  ok(st.av === "?" && st.avAnon, "头像不再写死 QT，显示 ? 且为灰色 = " + st.av);
  ok(/未登录/.test(st.avTitle), "头像 title 说明未登录 = " + st.avTitle);
  ok(st.name === "未登录" && st.scope.indexOf("本机匿名") >= 0, "面板：未登录 / 本机匿名");
  ok(st.keyv1 && st.v2keys.length === 0, "未登录仍读写 v1 匿名键，不产生 v2 键");
  ok(!(await page.evaluate(() => document.getElementById("acctLogout").hidden === false)),
    "未登录时「退出登录」隐藏");
  ok(await page.evaluate(() => document.getElementById("acctSwitch").hidden), "未登录时「切换账号」隐藏");
  ok(!(await page.evaluate(() => document.getElementById("acctLogin").hidden)), "未登录时「登录」可见");

  // ══════════ T2 头像点开 / 点外部收起 ══════════
  await page.click("#avBtn");
  await page.waitForTimeout(150);
  ok(await page.evaluate(() => document.getElementById("acctPop").classList.contains("on")), "点头像弹出账号面板");
  ok(await page.evaluate(() => document.getElementById("avBtn").getAttribute("aria-expanded") === "true"),
    "aria-expanded 同步为 true");
  await page.mouse.click(700, 500);
  await page.waitForTimeout(150);
  ok(!(await page.evaluate(() => document.getElementById("acctPop").classList.contains("on"))), "点面板外收起");
  await page.click("#avBtn");
  await page.waitForTimeout(120);
  await page.keyboard.press("Escape");
  await page.waitForTimeout(120);
  ok(!(await page.evaluate(() => document.getElementById("acctPop").classList.contains("on"))), "Esc 收起面板");

  // ══════════ T3 登录入口：跳到平台登录页并带回跳 ══════════
  await page.click("#avBtn");
  await page.waitForTimeout(120);
  await page.click("#acctLogin");
  await page.waitForURL(/\/login/, { timeout: 8000 });
  const lu = new URL(page.url());
  ok(decodeURIComponent(lu.searchParams.get("next") || "") === "/assistant/",
    "登录页 next 指回助手 = " + decodeURIComponent(lu.searchParams.get("next") || ""));

  // ══════════ T4 已登录 A：真实身份显性化 + 数据按账号隔离 ══════════
  who = A;
  await page.goto(BASE, { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(700);
  st = await page.evaluate(() => ({
    av: document.getElementById("avBtn").textContent,
    avAnon: document.getElementById("avBtn").classList.contains("anon"),
    avTitle: document.getElementById("avBtn").title,
    bar: document.getElementById("anonBar").classList.contains("on"),
    name: document.getElementById("acctName").textContent,
    email: document.getElementById("acctEmail").textContent,
    role: document.getElementById("acctRole").textContent,
    scope: document.getElementById("acctScope").textContent,
    letters: (document.getElementById("avBtn").textContent || "").trim(),
    v1n: (JSON.parse(localStorage.getItem("qt.assistant.v1") || "{}").events || []).length,
    v2n: (JSON.parse(localStorage.getItem("qt.assistant.v2." + "11111111-1111-1111-1111-111111111111") || "{}").events || []).length,
    v2m: (JSON.parse(localStorage.getItem("qt.assistant.v2." + "11111111-1111-1111-1111-111111111111") || "{}").matters || []).length,
    ids: Object.keys(localStorage).filter((k) => k.indexOf("qt.assistant.v2.") === 0),
  }));
  ok(!st.bar, "已登录后提示条消失");
  ok(st.av === "K" && !st.avAnon, "头像 = 邮箱首字母 K（实际 " + st.av + "）");
  ok(/kong@example\.com/.test(st.avTitle), "头像 title 是真实账号 = " + st.avTitle);
  ok(st.name === "kong" && st.email === "kong@example.com", "面板显示账号 = " + st.name + " / " + st.email);
  ok(st.role === "管理员", "角色中文化 = " + st.role);
  ok(/按账号隔离/.test(st.scope) && /11111111/.test(st.scope), "面板标明数据按账号隔离 = " + st.scope);
  ok(st.ids.length === 1 && st.ids[0] === "qt.assistant.v2.11111111-1111-1111-1111-111111111111",
    "数据键切到 v2.<uuid> = " + st.ids[0]);
  ok(st.v2n === 2 && st.v2m === 1, "本机 3 条旧数据已复制进 A（日程 " + st.v2n + " / 事务 " + st.v2m + "）");
  ok(st.v1n === 2, "复制不是搬家：v1 原样保留 " + st.v1n + " 条");

  // 在 A 名下加一条，后续验隔离
  await page.fill("#quickInput", "A 账号专属的一条事务");
  await page.press("#quickInput", "Enter");
  await page.waitForTimeout(400);
  const aCount = await page.evaluate(() =>
    JSON.parse(localStorage.getItem("qt.assistant.v2.11111111-1111-1111-1111-111111111111")).matters.length);
  ok(aCount === 2, "A 名下写入成功（事务 " + aCount + " 条）");

  // ══════════ T5 同浏览器换账号 B：看不到 A 的数据 ══════════
  who = B;
  await page.goto(BASE, { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(700);
  st = await page.evaluate(() => ({
    av: document.getElementById("avBtn").textContent,
    name: document.getElementById("acctName").textContent,
    role: document.getElementById("acctRole").textContent,
    bEvents: (JSON.parse(localStorage.getItem("qt.assistant.v2.22222222-2222-2222-2222-222222222222") || "{}").events || []).length,
    aEvents: (JSON.parse(localStorage.getItem("qt.assistant.v2.11111111-1111-1111-1111-111111111111") || "{}").events || []).length,
    aMatters: (JSON.parse(localStorage.getItem("qt.assistant.v2.11111111-1111-1111-1111-111111111111") || "{}").matters || []).length,
    shown: JSON.parse(localStorage.getItem("qt.assistant.v2.22222222-2222-2222-2222-222222222222") || "{}"),
  }));
  ok(st.av === "L" && st.name === "li", "换账号后头像/名称跟着变 = " + st.av + " / " + st.name);
  ok(st.role === "普通用户", "角色跟着账号变 = " + st.role);
  ok(st.bEvents === 0, "B 名下没有 A 的日程（实际 " + st.bEvents + " 条）");
  ok(st.aEvents === 2 && st.aMatters === 2, "A 的数据原封不动（日程 " + st.aEvents + " / 事务 " + st.aMatters + "）");

  // ══════════ T6 会话失效：如实说「失效」，不能悄悄变匿名 ══════════
  who = null;
  await page.evaluate(() => {
    // 绕过 5 分钟节流，模拟真的过了一段时间
    window.dispatchEvent(new Event("visibilitychange"));
  });
  // visibilitychange 只有在 document.hidden=false 时才走；直接改节流变量后触发
  await page.evaluate(() => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await page.waitForTimeout(700);
  st = await page.evaluate(() => ({
    av: document.getElementById("avBtn").textContent,
    bar: document.getElementById("anonBar").classList.contains("on"),
    txt: document.getElementById("anonText").textContent,
  }));
  ok(st.av === "?", "失效后头像回到 ?（实际 " + st.av + "）");
  if (st.bar) {
    ok(/登录已失效/.test(st.txt), "失效提示写明「登录已失效」= " + st.txt.slice(0, 24));
  } else {
    ok(false, "失效后没出提示条（txt=" + st.txt.slice(0, 20) + "）");
  }

  // ══════════ T7 切换账号 / 退出登录：走平台同一个 logout ══════════
  who = A;
  await page.goto(BASE, { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(600);
  logoutCalls = 0;
  await page.click("#avBtn");
  await page.waitForTimeout(120);
  await page.click("#acctSwitch");
  await page.waitForURL(/\/login/, { timeout: 8000 });
  ok(logoutCalls === 1, "切换账号先调 /api/v1/auth/logout（调用 " + logoutCalls + " 次）");
  ok(/\/login\?next=/.test(page.url()), "切换后落到登录页并带回跳 = " + page.url());

  who = A;
  await page.goto(BASE, { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(600);
  logoutCalls = 0;
  await page.click("#avBtn");
  await page.waitForTimeout(120);
  await page.click("#acctLogout");
  await page.waitForTimeout(1200);
  ok(logoutCalls === 1, "退出登录也走平台的 logout（调用 " + logoutCalls + " 次）");
  ok(new URL(page.url()).pathname === "/", "退出后回平台首页 = " + page.url());

  // ══════════ 收尾 ══════════
  who = A;
  await page.goto(BASE, { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(600);
  await page.click("#avBtn");
  await page.waitForTimeout(250);
  await page.screenshot({ path: OUT + "/acct-panel.png", clip: { x: 0, y: 520, width: 460, height: 380 } });
  await page.click("#avBtn");
  who = null;
  await page.goto(BASE, { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(600);
  await page.screenshot({ path: OUT + "/acct-anon.png", clip: { x: 0, y: 0, width: 1440, height: 260 } });

  ok(errs.length === 0, "控制台 0 报错" + (errs.length ? " -> " + errs.slice(0, 3).join(" | ") : ""));

  await browser.close();
  console.log(R.join("\n"));
  const fail = R.filter((x) => x.startsWith("FAIL")).length;
  console.log("\n" + (R.length - fail) + "/" + R.length + " PASS");
  process.exit(fail ? 1 : 0);
})().catch((e) => { console.error("EXCEPTION: " + e.message); process.exit(2); });
