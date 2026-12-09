// 「情报」视图真机断言：数据条数 / 分线切换 / 旧数据标记 / 无 JS 报错
const path = require("path");
const FE = "/home/pc/deer-flow/frontend/node_modules";
function loadPlaywright() {
  for (const c of [path.join(FE, ".pnpm/playwright@1.62.1/node_modules/playwright"), "playwright"]) {
    try { return require(c); } catch (e) {}
  }
  throw new Error("no playwright");
}
const { chromium } = loadPlaywright();

const BASE = "http://localhost:2026/assistant/?v=intel";
const OUT = "/mnt/d/01code/deerflow-client/shots";
const A = [];
const ok = (c, m) => { A.push((c ? "PASS " : "FAIL ") + m); };

(async () => {
  const browser = await chromium.launch({
    executablePath: "/usr/bin/google-chrome",
    args: ["--no-sandbox", "--disable-dev-shm-usage", "--hide-scrollbars"],
  });

  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 });
  const page = await ctx.newPage();
  const errs = [];
  page.on("console", (m) => {
    if (m.type() !== "error") return;
    // 未登录时探 /auth/me 必然 401，浏览器会把它记成一条资源错误 ——
    // 本页正是要如实显示「未登录」，所以这是预期内的 4xx 探针，不算页面的错。
    if (/Failed to load resource/.test(m.text())) return;
    errs.push(m.text());
  });
  page.on("pageerror", (e) => errs.push("pageerror: " + e.message));

  // 直接落到情报视图（?v=intel）
  await page.goto(BASE, { waitUntil: "domcontentloaded" });
  await page.waitForSelector("#v-intel.on", { timeout: 15000 });
  await page.waitForSelector("#trendList .tr", { timeout: 15000 });

  const title = await page.textContent("#viewTitle");
  ok(title.trim() === "情报", "视图标题 = " + title.trim());

  // 期望值直接从快照 JSON 读 —— 每跑一次采集条数都会变，硬编码必然漂移
  const expect = await page.evaluate(async () => {
    const r = await fetch("./data/insights.json", { cache: "no-store" });
    const j = await r.json();
    return j.meta.counts;
  });

  const nT = await page.$$eval("#trendList .tr", (n) => n.length);
  const nA = await page.$$eval("#alertList .al", (n) => n.length);
  const nS = await page.$$eval("#signalList .sg", (n) => n.length);
  ok(nT === expect.trends, "趋势条数 " + expect.trends + "（实际 " + nT + "）");
  ok(nA === expect.alerts, "消息条数 " + expect.alerts + "（实际 " + nA + "）");
  ok(nS === expect.signals, "全部信号 " + expect.signals + "（实际 " + nS + "）");

  const asOf = (await page.textContent("#intelAsOf")).trim();
  const stale = await page.$eval("#intelAsOf", (e) => e.classList.contains("stale"));
  ok(/^\d{4}-\d{2}-\d{2}/.test(asOf), "数据截至时间已渲染 = " + asOf);
  // 采集已刷新到当天 ⇒ 必须**不再**标黄（>14 天才标黄）
  ok(!stale, "数据新鲜，未标黄 = " + asOf);

  // 三卡各自的「截至」—— 必须与快照 meta 的陈旧判定一致，否则等于没标
  const meta = await page.evaluate(async () => {    const r = await fetch("./data/insights.json", { cache: "no-store" });
    return (await r.json()).meta;
  });
  const daysOf = (s) =>
    s ? Math.floor((Date.now() - new Date(String(s).replace(" ", "T")).getTime()) / 86400000) : 999;
  const cardAsof = await page.evaluate(() =>
    ["asTrends", "asAlerts", "asSignals"].map((id) => {
      const e = document.getElementById(id);
      return { id, text: (e.textContent || "").trim(), stale: e.classList.contains("stale") };
    }));
  for (const c of cardAsof) {
    ok(/^截至 \d{4}-\d{2}-\d{2}$/.test(c.text), "卡片 " + c.id + " 标注 = " + c.text);
  }
  for (const [id, iso] of [["asTrends", meta.latest_trend_at],
                           ["asAlerts", meta.latest_alert_at],
                           ["asSignals", meta.latest_signal_at]]) {
    const c = cardAsof.find((x) => x.id === id);
    const want = daysOf(iso) > 14;
    ok(c.stale === want,
      id + " 陈旧判定一致：距今 " + daysOf(iso) + " 天，应" +
      (want ? "标黄" : "不标黄") + "，实际" + (c.stale ? "标黄" : "不标黄"));
  }

  const src = (await page.textContent("#intelSources")).trim();
  ok(src.includes("IT之家") && src.includes("国务院文件"), "来源汇总 = " + src.slice(0, 60));

  // ── 新鲜度：页面读的是静态快照，必须把「数据多新」和「文件多新」分开标 ──
  const gen = (await page.textContent("#intelGen")).trim();
  ok(gen === String(meta.generated_at || "").slice(0, 16),
    "快照生成时间 = " + gen + "（meta " + String(meta.generated_at).slice(0, 16) + "）");

  const fresh = await page.evaluate(() => {
    const e = document.getElementById("intelFresh");
    return { text: (e.textContent || "").trim(), cls: e.className, title: e.title || "" };
  });
  ok(fresh.text.length > 0 && fresh.text !== "—", "新鲜度徽标 = " + fresh.text);
  const gSec = meta.generated_at
    ? (Date.now() - new Date(String(meta.generated_at).replace(" ", "T")).getTime()) / 1000 : null;
  // 分级阈值与页面一致：≤2h 绿 / ≤12h 中性 / >12h 黄 / >7d 红
  const wantCls = gSec === null ? "" : gSec > 7 * 86400 ? "bad" : gSec > 12 * 3600 ? "warn" : gSec <= 7200 ? "ok" : "";
  ok(fresh.cls === ("fresh " + wantCls).trim(),
    "新鲜度分级一致：快照 " + (gSec / 3600).toFixed(1) + " 小时前，class=" + fresh.cls);
  ok(/秒自动重读/.test(fresh.title), "徽标说明写明了自动重读周期");

  // 刷新按钮必须**看得见**（上一版「历史」入口做成隐形按钮就是栽在这儿）
  const btnBox = await page.$eval("#btnIntelReload", (e) => {
    const r = e.getBoundingClientRect();
    const cs = getComputedStyle(e);
    return { w: r.width, h: r.height, vis: cs.visibility, op: +cs.opacity };
  });
  ok(btnBox.w > 40 && btnBox.h > 18 && btnBox.vis === "visible" && btnBox.op > 0.5,
    "刷新按钮可见 " + JSON.stringify(btnBox));

  // 文件没变时点刷新 → 必须明确说「文件没变」，不能假装更新成功
  await page.click("#btnIntelReload");
  await page.waitForTimeout(600);
  const toastTxt = await page.$eval("#toasts", (e) => e.textContent);
  ok(/文件没变/.test(toastTxt), "无变化时给出真实提示 = " + toastTxt.trim().slice(0, 30));
  const busy = await page.$eval("#btnIntelReload", (e) => e.classList.contains("busy"));
  ok(!busy, "刷新结束后按钮退出 loading");

  // 轮询生命周期：进视图有定时器，切走要清掉
  const tOn = await page.evaluate(() => typeof intelTimer !== "undefined" && intelTimer !== null);
  ok(tOn, "进入情报视图已启动轮询定时器");
  await page.click('.nav-btn[data-view="overview"]');
  await page.waitForTimeout(150);
  const tOff = await page.evaluate(() => typeof intelTimer !== "undefined" && intelTimer === null);
  ok(tOff, "离开情报视图已清掉定时器");
  await page.click('.nav-btn[data-view="intel"]');
  await page.waitForSelector("#v-intel.on", { timeout: 10000 });

  // 切回标签页会立刻补拉一次（不等 60 秒周期）
  const bump = await page.evaluate(async () => {
    let n = 0;
    const of = window.fetch;
    window.fetch = function () { n++; return of.apply(this, arguments); };
    document.dispatchEvent(new Event("visibilitychange"));
    await new Promise((r) => setTimeout(r, 500));
    window.fetch = of;
    return n;
  });
  ok(bump >= 1, "切回可见时补拉快照，fetch 次数 = " + bump);

  // 分线计数
  const counts = await page.evaluate(() => ({
    all: +document.getElementById("c-all").textContent,
    news: +document.getElementById("c-news").textContent,
    policy: +document.getElementById("c-policy").textContent,
    paper: +document.getElementById("c-paper").textContent,
    notice: +document.getElementById("c-notice").textContent,
  }));
  ok(counts.all === expect.signals && counts.news + counts.policy + counts.paper + counts.notice === counts.all,
    "分线计数自洽 " + JSON.stringify(counts));

  // 切「政策」线
  await page.click('#intelTabs button[data-lane="policy"]');
  await page.waitForTimeout(200);
  const polN = await page.$$eval("#signalList .sg", (n) => n.length);
  const polCnt = await page.textContent("#c-policy");
  ok(polN === +polCnt, "政策线过滤正确 " + polN + " / " + polCnt);

  // 切「公告」线 → 应为空态且给出下一阶段说明
  await page.click('#intelTabs button[data-lane="notice"]');
  await page.waitForTimeout(200);
  const noticeEmpty = await page.$eval("#signalList", (e) => e.textContent);
  ok(noticeEmpty.includes("公告线"), "公告线空态提示存在");

  await page.click('#intelTabs button[data-lane="all"]');
  await page.waitForTimeout(200);

  await page.screenshot({ path: OUT + "/intel-desktop.png", fullPage: false });
  await page.setViewportSize({ width: 900, height: 1000 });
  await page.waitForTimeout(300);
  await page.screenshot({ path: OUT + "/intel-narrow.png" });

  ok(errs.length === 0, "控制台 0 报错" + (errs.length ? " -> " + errs.slice(0, 3).join(" | ") : ""));

  await browser.close();
  console.log(A.join("\n"));
  const fail = A.filter((x) => x.startsWith("FAIL")).length;
  console.log("\n" + (A.length - fail) + "/" + A.length + " PASS");
  process.exit(fail ? 1 : 0);
})().catch((e) => { console.error("FATAL", e.message); process.exit(2); });
