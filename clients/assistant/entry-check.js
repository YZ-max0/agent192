// 录入能力断言：清假数据 / 一句话解析 / 语音（未登录 + 已登录两段）
const path = require("path");
const fs = require("fs");
const FE = "/home/pc/deer-flow/frontend/node_modules";
function loadPlaywright() {
  for (const c of [path.join(FE, ".pnpm/playwright@1.62.1/node_modules/playwright"), "playwright"]) {
    try { return require(c); } catch (e) {}
  }
  throw new Error("no playwright");
}
const { chromium } = loadPlaywright();
const BASE = "http://localhost:2026/assistant/";
const A = [];
const ok = (c, m) => A.push((c ? "PASS " : "FAIL ") + m);

// 未登录时那次 403 是预期行为（探针被网关拒绝），不算前端缺陷；
// 这里只统计真正的 JS 异常与其它控制台错误。
function cookiesFromJar(p) {
  if (!fs.existsSync(p)) return [];
  return fs.readFileSync(p, "utf8").split("\n")
    .filter((l) => l && !l.startsWith("#"))
    .map((l) => l.split("\t"))
    .filter((c) => c.length >= 7 && c[5])
    .map((c) => ({ name: c[5], value: c[6], domain: "localhost", path: "/" }));
}

const CHROME_ARGS = [
  "--no-sandbox", "--disable-dev-shm-usage", "--hide-scrollbars",
  "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
];

(async () => {
  const browser = await chromium.launch({ executablePath: "/usr/bin/google-chrome", args: CHROME_ARGS });

  // ══════════ 匿名上下文 ══════════
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, permissions: ["microphone"] });
  const page = await ctx.newPage();
  const errs = [];
  page.on("console", (m) => {
    if (m.type() !== "error") return;
    if (/Failed to load resource/.test(m.text())) return;   // 预期内的 4xx 探针
    errs.push(m.text());
  });
  page.on("pageerror", (e) => errs.push("pageerror: " + e.message));

  // ── T1 旧版示例数据必须被清掉，用户自己的记录必须留下
  await page.goto(BASE, { waitUntil: "domcontentloaded" });
  await page.evaluate(() => {
    const demo = {
      events: [
        { id: "d1", title: "晨会 · 全线进度过一遍", date: "2026-11-25", start: "09:30", end: "10:00", tag: "meet", note: "", done: true },
        { id: "d2", title: "对齐 S1 里程碑与验收口径", date: "2026-11-25", start: "14:00", end: "15:00", tag: "work", note: "", done: false },
      ],
      matters: [
        { id: "d3", title: "拆 config.yaml 的 133 行改动，按 hunk 提交", status: "doing", pri: "high", due: "2026-11-26", tag: "work", note: "", created: 1 },
        { id: "d4", title: "我自己真加的一条", status: "todo", pri: "mid", due: "2026-11-28", tag: "work", note: "", created: 2 },
      ],
      seeded: true, selected: "2026-11-25", month: null,
    };
    localStorage.setItem("qt.assistant.v1", JSON.stringify(demo));
  });
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForTimeout(700);
  const st = await page.evaluate(() => JSON.parse(localStorage.getItem("qt.assistant.v1")));
  ok(st.events.every((e) => !/晨会|S1 里程碑/.test(e.title)), "示例日程已清除（剩 " + st.events.length + " 条）");
  ok(st.matters.length === 1 && st.matters[0].title === "我自己真加的一条", "用户自己的记录被保留（剩 " + st.matters.length + " 条）");
  ok(st.matters.every((m) => !!m.src), "保留记录已补来源标记 = " + (st.matters[0] || {}).src);

  // ── T2 手动录入：无时刻 → 事务
  await page.fill("#quickInput", "评审 docs/74 双卡实现，紧急");
  await page.press("#quickInput", "Enter");
  await page.waitForTimeout(400);
  const t2 = await page.evaluate(() => JSON.parse(localStorage.getItem("qt.assistant.v1")).matters[0]);
  ok(t2.pri === "high", "「紧急」→ 优先级 high（实际 " + t2.pri + "）");
  ok(t2.tag === "meet", "「评审」→ 标签 meet（实际 " + t2.tag + "）");
  ok(t2.src === "manual", "来源 = manual（实际 " + t2.src + "）");

  // ── T3 带时刻 → 走日程并预填
  await page.fill("#quickInput", "明天下午3点和张总开周会");
  await page.press("#quickInput", "Enter");
  await page.waitForTimeout(500);
  const t3 = await page.evaluate(() => {
    const g = (id) => document.getElementById(id).value;
    return { open: document.getElementById("evMask").classList.contains("on"),
      name: g("evName"), date: g("evDate"), start: g("evStart"), end: g("evEnd"), tag: g("evTag") };
  });
  ok(t3.open, "带时刻的句子 → 打开日程弹窗");
  ok(t3.start === "15:00", "「下午3点」→ 开始 15:00（实际 " + t3.start + "）");
  ok(t3.end === "16:00", "默认时长 1 小时（实际 " + t3.end + "）");
  ok(!/明天|下午|3点/.test(t3.name), "标题已剥掉时间词 = " + t3.name);
  const tomorrow = await page.evaluate(() => {
    const d = new Date(); d.setDate(d.getDate() + 1);
    const p = (n) => (n < 10 ? "0" : "") + n;
    return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate());
  });
  ok(t3.date === tomorrow, "「明天」→ " + tomorrow + "（实际 " + t3.date + "）");
  await page.click('#evMask [data-close="evMask"]');
  await page.waitForTimeout(200);

  // ── T4 两个录入框都有麦克风
  const mics = await page.$$eval("[data-mic]", (els) => els.map((e) => e.dataset.mic));
  ok(mics.includes("quickInput") && mics.includes("mQuick"), "麦克风按钮存在 = " + JSON.stringify(mics));

  // ── T5 未登录：必须给出可读原因，不能静默失败
  let postedAnon = false;
  page.on("request", (r) => { if (r.url().includes("/api/voice-input/transcribe")) postedAnon = true; });
  await page.click('[data-mic="quickInput"]');
  await page.waitForFunction(
    () => document.querySelector('[data-mic="quickInput"]').classList.contains("on"),
    null, { timeout: 5000 }).catch(() => {});
  ok(await page.$eval('[data-mic="quickInput"]', (e) => e.classList.contains("on")), "点麦克风进入录音态");
  await page.waitForTimeout(900);
  await page.click('[data-mic="quickInput"]');
  await page.waitForFunction(
    () => /登录|转写|听清|未启用/.test(document.getElementById("toasts").textContent),
    null, { timeout: 15000 }).catch(() => {});
  const t5 = (await page.textContent("#toasts")).trim().replace(/\s+/g, " ");
  ok(postedAnon, "录音结束确实发起了转写请求");
  ok(/登录/.test(t5), "未登录时提示去登录 = " + t5.slice(0, 44));
  ok(errs.length === 0, "无 JS 异常（网络 4xx 不计）" + (errs.length ? " -> " + errs.slice(0, 2).join(" | ") : ""));

  // ── T6 一段话多个时刻 → 按时间锚点拆条 + 批量确认
  await page.evaluate(() => {
    localStorage.setItem("qt.assistant.v1", JSON.stringify({
      events: [], matters: [], seeded: false, selected: "2026-11-25", month: null,
    }));
  });
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForTimeout(500);
  await page.fill("#quickInput", "早上10点客户到公司交流，11点会议室交流，12点午餐，14点看产线，17点送客户到宾馆");
  await page.press("#quickInput", "Enter");
  await page.waitForTimeout(500);
  const t6 = await page.evaluate(() => {
    const rows = Array.from(document.querySelectorAll("#bdList .bd-row"));
    return {
      open: document.getElementById("bdMask").classList.contains("on"),
      evOpen: document.getElementById("evMask").classList.contains("on"),
      n: rows.length,
      times: rows.map((r) => r.querySelector(".bd-time").textContent.replace(/[\u2013\u2014-]/g, "-")),
      names: rows.map((r) => r.querySelector(".bd-name").textContent),
    };
  });
  ok(t6.open && t6.n === 5, "5 个时刻 → 5 行待确认（实际 " + t6.n + " 行）");
  ok(!t6.evOpen, "多事件走批量面板，不打开单条日程弹窗");
  ok(JSON.stringify(t6.times) === JSON.stringify(
    ["10:00-11:00", "11:00-12:00", "12:00-13:00", "14:00-15:00", "17:00-18:00"]),
    "结束时间自动接到下一条开始 = " + t6.times.join(" / "));
  ok(t6.names.every((x) => !/[点時时]|早上|下午/.test(x)), "每条标题都没残留时间词 = " + JSON.stringify(t6.names));

  await page.click('#bdList .bd-row:nth-child(3) input');   // 取消「午餐」
  await page.click("#bdSave");
  await page.waitForTimeout(500);
  const t6b = await page.evaluate(() => {
    const s = JSON.parse(localStorage.getItem("qt.assistant.v1"));
    return { n: s.events.length, first: s.events[0].start + "-" + s.events[0].end + " " + s.events[0].title,
             srcs: s.events.map((e) => e.src), leftovers: s.matters.length };
  });
  ok(t6b.n === 4, "取消勾选一条后只落 4 条（实际 " + t6b.n + " 条）");
  ok(t6b.first === "10:00-11:00 客户到公司交流", "落库时间/标题正确 = " + t6b.first);
  ok(t6b.srcs.every((x) => x === "manual"), "来源标记 = " + t6b.srcs[0]);
  ok(t6b.leftovers === 0, "没有把日程误落成事务");

  // ── T7 与已有日程时间重叠要给提示（面板打标 + 落地 toast 报数）
  await page.evaluate(() => {
    localStorage.setItem("qt.assistant.v1", JSON.stringify({
      events: [{ id: "seed1", title: "已有会议", date: "2026-11-25", tag: "meet",
                 start: "10:00", end: "11:00", note: "", done: false, src: "manual" }],
      matters: [], seeded: false, selected: "2026-11-25", month: null,
    }));
  });
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForTimeout(500);
  await page.fill("#quickInput", "10点开会，11点评审");
  await page.press("#quickInput", "Enter");
  await page.waitForTimeout(500);
  const t7 = await page.evaluate(() => {
    const rows = Array.from(document.querySelectorAll("#bdList .bd-row"));
    return {
      n: rows.length,
      clash: rows.map((r) => !!r.querySelector(".bd-clash")),
      times: rows.map((r) => r.querySelector(".bd-time").textContent.replace(/[\u2013\u2014-]/g, "-")),
    };
  });
  ok(t7.n === 2, "重叠用例先要能拆成 2 条（实际 " + t7.n + " 条）");
  ok(t7.clash[0] === true, "与已有 10:00-11:00 重叠的那条打「冲突」标 = " + JSON.stringify(t7.clash));
  ok(t7.clash[1] === false, "11:00 起、首尾相接不算冲突（边界不误报） = " + JSON.stringify(t7.times));
  await page.click("#bdSave");
  await page.waitForTimeout(600);
  const t7b = await page.evaluate(() => ({
    toast: (document.querySelector("#toasts .toast") || {}).textContent || "",
    n: JSON.parse(localStorage.getItem("qt.assistant.v1")).events.length,
  }));
  ok(/重叠/.test(t7b.toast), "落地后 toast 报出重叠条数 = " + JSON.stringify(t7b.toast));
  ok(t7b.n === 3, "重叠不阻断写入，仍然落库（1+2=3，实际 " + t7b.n + "）");

  // ── T8 同一批内部撞车也要提示（只查已落库日程会漏掉这种）
  await page.evaluate(() => {
    localStorage.setItem("qt.assistant.v1", JSON.stringify({
      events: [], matters: [], seeded: false, selected: "2026-11-25", month: null,
    }));
  });
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForTimeout(500);
  await page.fill("#quickInput", "10点开会，10点再开会");
  await page.press("#quickInput", "Enter");
  await page.waitForTimeout(500);
  const t8 = await page.evaluate(() => {
    const rows = Array.from(document.querySelectorAll("#bdList .bd-row"));
    return {
      n: rows.length,
      clash: rows.map((r) => !!r.querySelector(".bd-clash")),
      times: rows.map((r) => r.querySelector(".bd-time").textContent.replace(/[\u2013\u2014-]/g, "-")),
    };
  });
  ok(t8.n === 2, "同时间两条都能拆出来（实际 " + t8.n + " 条）");
  ok(t8.times[0] === t8.times[1], "两条时间完全相同 = " + t8.times.join(" / "));
  ok(t8.clash[1] === true, "同批次里撞车的那条有「冲突」标 = " + JSON.stringify(t8.clash));
  await page.click("#bdSave");
  await page.waitForTimeout(600);
  const t8b = await page.evaluate(() => ({
    toast: (document.querySelector("#toasts .toast") || {}).textContent || "",
    n: JSON.parse(localStorage.getItem("qt.assistant.v1")).events.length,
  }));
  ok(/重叠/.test(t8b.toast), "同批次撞车也在 toast 里报出来 = " + JSON.stringify(t8b.toast));
  ok(t8b.n === 2, "两条都照写（提示不阻断） = " + t8b.n);
  // ── T8b 同名多条要消歧：面板与落库的标题都不能一模一样
  await page.evaluate(() => {
    localStorage.setItem("qt.assistant.v1", JSON.stringify({
      events: [], matters: [], inputs: [], seeded: false, selected: "2026-11-25", month: null,
    }));
  });
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForTimeout(500);
  await page.fill("#quickInput", "9点开会，10点开会");
  await page.press("#quickInput", "Enter");
  await page.waitForTimeout(500);
  const t8c = await page.evaluate(() => ({
    names: Array.from(document.querySelectorAll("#bdList .bd-name")).map((x) => x.textContent),
    n: document.querySelectorAll("#bdList .bd-row").length,
  }));
  ok(t8c.n === 2, "同名两条照样拆成 2 行（实际 " + t8c.n + "）");
  ok(JSON.stringify(t8c.names) === JSON.stringify(["开会（09:00）", "开会（10:00）"]),
    "面板里就补足时刻，能分清哪条是哪条 = " + JSON.stringify(t8c.names));
  await page.click("#bdSave");
  await page.waitForTimeout(500);
  const t8d = await page.evaluate(() => {
    const s = JSON.parse(localStorage.getItem("qt.assistant.v1"));
    return { titles: s.events.map((e) => e.title), hist: (s.inputs[0] || {}).items || [] };
  });
  ok(JSON.stringify(t8d.titles) === JSON.stringify(["开会（09:00）", "开会（10:00）"]),
    "落库标题同样带区分 = " + JSON.stringify(t8d.titles));
  ok(JSON.stringify(t8d.hist.map((x) => x.title)) === JSON.stringify(t8d.titles),
    "历史里记的也是消歧后的标题（三处一致）");

  // ── T9 录入历史：原文留底 + 点开看拆成了几条
  await page.evaluate(() => {
    localStorage.setItem("qt.assistant.v1", JSON.stringify({
      events: [], matters: [], inputs: [], seeded: false, selected: "2026-11-25", month: null,
    }));
  });
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForTimeout(500);
  ok((await page.textContent("#histCnt")).trim() === "0", "清空后历史计数归零");

  await page.fill("#quickInput", "15点看产线，17点送客户到宾馆");
  await page.press("#quickInput", "Enter");
  await page.waitForTimeout(400);
  await page.click("#bdSave");                       // 两条都勾着，直接落
  await page.waitForTimeout(400);
  await page.fill("#quickInput", "跟张总确认报价");
  await page.press("#quickInput", "Enter");
  await page.waitForTimeout(400);

  ok((await page.textContent("#histCnt")).trim() === "2", "两次录入 → 计数 2");
  await page.click("#btnHist");
  await page.waitForTimeout(300);
  const h9 = await page.evaluate(() => {
    const items = Array.from(document.querySelectorAll("#hqList .hq-item"));
    return {
      open: document.getElementById("hqMask").classList.contains("on"),
      n: items.length,
      texts: items.map((x) => x.querySelector(".hq-text").textContent),
      badges: items.map((x) => x.querySelector(".hq-n").textContent),
      bodiesHidden: items.map((x) => getComputedStyle(x.querySelector(".hq-body")).display === "none"),
    };
  });
  ok(h9.open, "点「录入历史」打开面板");
  ok(h9.n === 2, "两条记录都在（实际 " + h9.n + " 条）");
  ok(h9.texts[0] === "跟张总确认报价", "最新的排最前 = " + JSON.stringify(h9.texts));
  ok(h9.badges[0] === "1 条安排" && h9.badges[1] === "2 条安排",
    "每条标注拆成了几条 = " + JSON.stringify(h9.badges));
  ok(h9.bodiesHidden.every(Boolean), "默认收起，点开才看细节");

  await page.click("#hqList .hq-item:nth-child(2)");   // 展开多事件那条
  await page.waitForTimeout(250);
  const h9b = await page.evaluate(() => {
    const it = document.querySelectorAll("#hqList .hq-item")[1];
    const rows = Array.from(it.querySelectorAll(".hq-row"));
    return {
      on: it.classList.contains("on"),
      times: rows.map((r) => r.querySelector(".hq-t").textContent.replace(/[\u2013\u2014-]/g, "-")),
      names: rows.map((r) => r.querySelector(".hq-ti").textContent),
      kinds: rows.map((r) => r.querySelector(".hq-k").textContent),
    };
  });
  ok(h9b.on, "点一下展开");
  ok(JSON.stringify(h9b.times) === JSON.stringify(["15:00-16:00 · 11-25", "17:00-18:00 · 11-25"]),
    "拆出的时间逐条列清楚 = " + h9b.times.join(" / "));
  ok(JSON.stringify(h9b.names) === JSON.stringify(["看产线", "送客户到宾馆"]),
    "标题对应得上 = " + JSON.stringify(h9b.names));
  ok(h9b.kinds.every((x) => x === "日程"), "类型标成日程 = " + JSON.stringify(h9b.kinds));

  // 删掉其中一条日程，历史里那一条要变灰划掉（核验「当时记了、后来删了」）
  await page.click('[data-close="hqMask"]');
  await page.waitForTimeout(200);
  await page.evaluate(() => {
    S.events = S.events.filter((e) => e.title !== "看产线");
    save(); renderAll();
  });
  await page.click("#btnHist");
  await page.waitForTimeout(300);
  const h9c = await page.evaluate(() => {
    const it = document.querySelectorAll("#hqList .hq-item")[1];
    const rows = Array.from(it.querySelectorAll(".hq-row"));
    return rows.map((r) => ({ gone: r.classList.contains("hq-gone"),
                              k: r.querySelector(".hq-k").textContent }));
  });
  ok(h9c[0].gone && !h9c[1].gone, "删掉的那条变灰、还在的不变 = " + JSON.stringify(h9c));
  ok(/已删/.test(h9c[0].k), "并标出「已删」 = " + h9c[0].k);

  // 一条都不勾也算一次录入 —— 这是核验价值最高的情形（说了话但什么都没落）
  await page.click('[data-close="hqMask"]');
  await page.waitForTimeout(200);
  await page.fill("#quickInput", "9点晨会，10点复盘");
  await page.press("#quickInput", "Enter");
  await page.waitForTimeout(400);
  await page.click('#bdList .bd-row:nth-child(1) input');
  await page.click('#bdList .bd-row:nth-child(2) input');   // 两条都取消
  await page.click("#bdSave");
  await page.waitForTimeout(400);
  await page.click("#btnHist");
  await page.waitForTimeout(300);
  const h9d = await page.evaluate(() => {
    const it = document.querySelectorAll("#hqList .hq-item")[0];
    return { badge: it.querySelector(".hq-n").textContent,
             warn: (it.querySelector(".hq-warn") || {}).textContent || "" };
  });
  ok(h9d.badge === "0 条安排", "全不勾也留底，标 0 条 = " + h9d.badge);
  ok(/没有产生任何安排/.test(h9d.warn), "并说明「这条没产生任何安排」");

  // 清空是二次确认，不能一点就没
  await page.click("#hqClear");
  await page.waitForTimeout(200);
  const h9e = await page.evaluate(() => ({
    label: document.getElementById("hqClear").textContent,
    n: document.querySelectorAll("#hqList .hq-item").length,
  }));
  ok(h9e.n > 0 && /再点一次/.test(h9e.label), "清空需二次确认（第一次只改按钮文案）");
  await page.click("#hqClear");
  await page.waitForTimeout(300);
  const h9f = await page.evaluate(() => ({
    n: document.querySelectorAll("#hqList .hq-item").length,
    cnt: document.getElementById("histCnt").textContent,
    events: JSON.parse(localStorage.getItem("qt.assistant.v1")).events.length,
  }));
  ok(h9f.n === 0 && h9f.cnt === "0", "确认后清空（列表 0 / 计数 0）");
  ok(h9f.events === 1, "清历史不动日程本身（删剩 1 条仍在，实际 " + h9f.events + "）");
  // ── T11 日程的两种终结：取消计划（留痕作废）vs 删除计划（物理删）
  const today11 = await page.evaluate(() => {
    const d = new Date(), p = (n) => (n < 10 ? "0" : "") + n;
    const t = d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate());
    localStorage.setItem("qt.assistant.v1", JSON.stringify({
      events: [{ id: "ev11", title: "客户来访", date: t, tag: "meet",
                 start: "10:00", end: "11:00", note: "", done: false, src: "manual" }],
      matters: [], inputs: [], seeded: false, selected: t, month: null,
    }));
    return t;
  });
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForTimeout(500);

  ok((await page.textContent("#s1")).replace(/\s/g, "") === "1项", "有效日程计 1 项");
  await page.hover("#timeline .tl-item");
  const acts11 = await page.$$eval("#timeline .tl-item .tl-act", (els) => els.map((e) => e.textContent.trim()));
  ok(JSON.stringify(acts11) === JSON.stringify(["取消", "删除"]),
    "悬停给出两个选项：取消 / 删除 = " + JSON.stringify(acts11));
  ok(await page.evaluate((t) => clashesWithEvents(t, "10:00", "11:00", ""), today11) === true,
    "取消前：同时间算冲突");

  await page.click("#timeline .tl-item [data-cancelev]");
  await page.waitForTimeout(400);
  const c11 = await page.evaluate(() => {
    const s = JSON.parse(localStorage.getItem("qt.assistant.v1"));
    return { status: s.events[0].status, n: s.events.length,
             off: !!document.querySelector("#timeline .tag.off"),
             struck: document.querySelector("#timeline .tl-item").classList.contains("done") };
  });
  ok(c11.status === "canceled", "点「取消」→ status = canceled（记录还在）");
  ok(c11.n === 1, "取消不删记录（仍 1 条）");
  ok(c11.off && c11.struck, "标「已取消」并划掉");
  ok((await page.textContent("#s1")).replace(/\s/g, "") === "0项", "有效日程数降到 0 项");
  ok(/1 项已取消/.test(await page.textContent("#subLine")), "概览写明有几项已取消");
  ok(await page.evaluate((t) => clashesWithEvents(t, "10:00", "11:00", ""), today11) === false,
    "取消后不再占时间（同段不再算冲突）");

  await page.click("#timeline .tl-item [data-cancelev]");
  await page.waitForTimeout(400);
  ok(await page.evaluate(() => JSON.parse(localStorage.getItem("qt.assistant.v1")).events[0].status) === "on",
    "再点一次 → 恢复为有效");
  ok((await page.textContent("#s1")).replace(/\s/g, "") === "1项", "恢复后计数回来");

  // 弹窗里也要有入口，且新建时不该出现（没什么可取消的）
  await page.evaluate(() => openEvent("ev11"));
  await page.waitForTimeout(300);
  const m11 = await page.evaluate(() => {
    const b = document.getElementById("evCancel");
    return { shown: getComputedStyle(b).display !== "none", label: b.textContent };
  });
  ok(m11.shown && /取消这次安排/.test(m11.label), "编辑弹窗里也能取消这次安排 = " + m11.label);
  await page.click('[data-close="evMask"]');
  await page.waitForTimeout(250);
  await page.evaluate(() => openEvent());
  await page.waitForTimeout(300);
  ok(await page.evaluate(() => getComputedStyle(document.getElementById("evCancel")).display === "none"),
    "新建日程时不显示「取消这次安排」");
  await page.click('[data-close="evMask"]');
  await page.waitForTimeout(250);

  await page.click("#timeline .tl-item [data-delev]");
  await page.waitForTimeout(400);
  ok(await page.evaluate(() => JSON.parse(localStorage.getItem("qt.assistant.v1")).events.length) === 0,
    "点「删除」→ 记录彻底没了");
  // ── T12 事务的「已取消」：与删除分开，不逾期、单独一列收着
  await page.evaluate(() => {
    const d = new Date(); d.setDate(d.getDate() - 3);
    const q = (n) => (n < 10 ? "0" : "") + n;
    const past = d.getFullYear() + "-" + q(d.getMonth() + 1) + "-" + q(d.getDate());
    localStorage.setItem("qt.assistant.v1", JSON.stringify({
      events: [], matters: [{ id: "mt12", title: "整理报价单", status: "todo", pri: "high",
        due: past, tag: "work", note: "", created: Date.now(), src: "manual" }],
      inputs: [], seeded: false, selected: past, month: null,
    }));
  });
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForTimeout(500);
  ok((await page.textContent("#s3")).replace(/\s/g, "") === "1项", "取消前：逾期 1 项");

  await page.evaluate(() => openMatter("mt12"));
  await page.waitForTimeout(300);
  ok(/取消这个计划/.test(await page.textContent("#mtCancel")), "事务弹窗里有「取消这个计划」");
  ok(await page.evaluate(() => !!document.querySelector('#mtStatus option[value="canceled"]')),
    "状态下拉也有「已取消」可选");
  await page.click("#mtCancel");
  await page.waitForTimeout(400);
  const m12 = await page.evaluate(() => {
    const s = JSON.parse(localStorage.getItem("qt.assistant.v1"));
    const card = document.querySelector("#col-canceled .matter");
    return { status: s.matters[0].status, n: s.matters.length,
             nCanceled: document.getElementById("n-canceled").textContent,
             nTodo: document.getElementById("n-todo").textContent,
             cls: !!card && card.classList.contains("canceled"),
             offTag: !!card && !!card.querySelector(".tag.off") };
  });
  ok(m12.status === "canceled", "状态改为 canceled（记录还在，" + m12.n + " 条）");
  ok(m12.nCanceled === "1" && m12.nTodo === "0", "落到「已取消」列，待办列清空");
  ok(m12.cls && m12.offTag, "卡片带已取消样式与标签");
  ok((await page.textContent("#s3")).replace(/\s/g, "") === "0项", "已取消不再算逾期");

  // 「逾期」过滤不该把它捞出来
  const f12 = await page.evaluate(() => {
    document.querySelector('#mFilter [data-f="overdue"]').click();
    return document.querySelectorAll("#col-canceled .matter").length;
  });
  ok(f12 === 0, "逾期过滤里看不到已取消的计划（实际 " + f12 + " 条）");
  await page.evaluate(() => { document.querySelector('#mFilter [data-f="all"]').click(); });
  await page.waitForTimeout(200);

  await page.evaluate(() => openMatter("mt12"));
  await page.waitForTimeout(300);
  ok(/恢复这个计划/.test(await page.textContent("#mtCancel")), "已取消时按钮变「恢复这个计划」");
  await page.click("#mtCancel");
  await page.waitForTimeout(400);
  const r12 = await page.evaluate(() => {
    const s = JSON.parse(localStorage.getItem("qt.assistant.v1"));
    return { status: s.matters[0].status, nTodo: document.getElementById("n-todo").textContent };
  });
  ok(r12.status === "todo" && r12.nTodo === "1", "恢复回「待办」列");
  ok((await page.textContent("#s3")).replace(/\s/g, "") === "1项", "恢复后逾期重新计入");

  // 删除仍是物理删除，与取消区分
  await page.evaluate(() => openMatter("mt12"));
  await page.waitForTimeout(300);
  await page.click("#mtDelete");
  await page.waitForTimeout(400);
  ok(await page.evaluate(() => JSON.parse(localStorage.getItem("qt.assistant.v1")).matters.length) === 0,
    "「删除」仍然彻底删掉");
  // ── T13 真实口述长句：「下午带他看现场」这种只给时段不给钟点的要独立成条
  await page.evaluate(() => {
    localStorage.setItem("qt.assistant.v1", JSON.stringify({
      events: [], matters: [], inputs: [], seeded: false, selected: "2026-11-25", month: null,
    }));
  });
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForTimeout(500);
  await page.fill("#quickInput", "今天早上10点客户王东升来公司参观交流，商谈郑州新龙湖的项目，" +
    "12点在小别墅餐厅接待他，下午带他到项目现场参考一下，晚上8点送他到机场");
  await page.press("#quickInput", "Enter");
  await page.waitForTimeout(500);
  const t13 = await page.evaluate(() => {
    const rows = Array.from(document.querySelectorAll("#bdList .bd-row"));
    return {
      n: rows.length,
      times: rows.map((r) => r.querySelector(".bd-time").textContent.replace(/[\u2013\u2014-]/g, "-")),
      names: rows.map((r) => r.querySelector(".bd-name").textContent),
      kinds: rows.map((r) => r.querySelector(".bd-kind").textContent),
    };
  });
  ok(t13.n === 4, "一整天四件事拆成四行（实际 " + t13.n + " 行）");
  ok(JSON.stringify(t13.times) === JSON.stringify(
    ["10:00-11:00", "12:00-13:00", "未定时间", "20:00-21:00"]),
    "时间依次正确 = " + t13.times.join(" / "));
  ok(JSON.stringify(t13.kinds) === JSON.stringify(["日程", "日程", "事务", "日程"]),
    "「下午」那段落成事务而不是硬塞进 12 点 = " + t13.kinds.join("/"));
  ok(t13.names[1] === "在小别墅餐厅接待王东升", "「他」被换成人名 = " + t13.names[1]);
  ok(t13.names[2] === "下午带王东升到项目现场参考一下", "只给时段那条也带上了人名 = " + t13.names[2]);
  ok(t13.names[3] === "送王东升到机场", "送机独立成条且带人名 = " + t13.names[3]);
  ok(t13.names.every((x) => !/接待他|送他|带他/.test(x)), "四条标题里没有一个光秃秃的「他」");

  await page.click("#bdSave");
  await page.waitForTimeout(500);
  const t13b = await page.evaluate(() => {
    const s = JSON.parse(localStorage.getItem("qt.assistant.v1"));
    return { ev: s.events.length, mt: s.matters.length,
             evs: s.events.map((e) => e.start + " " + e.title) };
  });
  ok(t13b.ev === 3 && t13b.mt === 1, "落库：3 条日程 + 1 条事务（实际 " + t13b.ev + "+" + t13b.mt + "）");
  ok(t13b.evs.join(" | ") === "10:00 客户王东升来公司参观交流，商谈郑州新龙湖的项目 | " +
    "12:00 在小别墅餐厅接待王东升 | 20:00 送王东升到机场", "三条日程时间与标题都对得上");
  await ctx.close();

  // ══════════ 已登录上下文（临时自测账号，走真实登录拿会话） ══════════
  const EMAIL = "wb.selftest.2026@qq.com", PASS = "WbSelfTest#2026aa";
  {
    const ctx2 = await browser.newContext({ viewport: { width: 1440, height: 900 }, permissions: ["microphone"] });
    // 登录接口吃 OAuth2 form（username/password），cookie 落在同一 context 里
    const lr = await ctx2.request.post("http://localhost:2026/api/v1/auth/login/local", {
      form: { username: EMAIL, password: PASS, remember_me: "false" },
    });
    if (!lr.ok()) {
      // 自测账号用完即删，所以这一段落平时会跳过；留 SKIP 而不是 FAIL
      A.push("SKIP 自测账号不存在（HTTP " + lr.status() + "），已登录段跳过");
      await ctx2.close();
    } else {
      A.push("PASS 自测账号登录成功（HTTP " + lr.status() + "）");
      const p2 = await ctx2.newPage();
      let r6 = null, csrf6 = null;
      p2.on("request", (r) => {
        if (r.url().includes("/api/voice-input/transcribe")) csrf6 = r.headers()["x-csrf-token"];
      });
      p2.on("response", (r) => { if (r.url().includes("/api/voice-input/transcribe")) r6 = r.status(); });
      await p2.goto(BASE, { waitUntil: "domcontentloaded" });
      await p2.waitForTimeout(500);

      const me = await p2.evaluate(async () => (await fetch("/api/v1/auth/me")).status);
      ok(me === 200, "页面内会话有效 /auth/me = " + me);

      await p2.click('[data-mic="quickInput"]');
      await p2.waitForTimeout(1400);
      await p2.click('[data-mic="quickInput"]');
      await p2.waitForTimeout(9000);
      ok(!!csrf6 && csrf6.length > 20, "已登录时自动带上 CSRF 头（len=" + (csrf6 || "").length + "）");
      ok(r6 !== null && r6 !== 403 && r6 !== 401, "登录后请求不再被拦（状态 " + r6 + "）");
      ok(r6 === 200 || r6 === 422, "走到转写环节：200=出文 422=没听清（实际 " + r6 + "）");
      await ctx2.close();
    }
  }

  await browser.close();
  console.log(A.join("\n"));
  const fail = A.filter((x) => x.startsWith("FAIL")).length;
  console.log("\n" + (A.length - fail) + "/" + A.length + " PASS");
  process.exit(fail ? 1 : 0);
})().catch((e) => { console.error("FATAL", e.message); process.exit(2); });
